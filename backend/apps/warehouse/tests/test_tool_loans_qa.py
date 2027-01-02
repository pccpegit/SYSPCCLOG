"""
SYSPCC-052 (QA): what the other loan tests leave out. Dates around midnight in Lima (controlled
clock), the life of the worker record, equipment with serial while it is out, atomic batches over
HTTP, idempotency windows, the list under load, privacy and the admin by direct URL. Invented data.
"""
import datetime
import json
import uuid
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.core.models import Personal
from apps.rq.tests.catalog_fixtures import make_item as make_line, make_request
from apps.warehouse.models import (
    InventoryStock,
    ToolLoan,
    ToolOutOfService,
    ToolReturn,
    Warehouse,
)
from apps.warehouse.services import movements, tool_loans
from apps.warehouse.services.legacy_assignment import assign_legacy_site_warehouse

from .conftest import client_for, make_user
from .tool_loan_world import D, assert_invariants, figures, give_back, lend, loan_world, snapshot
from .transfer_world import BASE, URL, load, payload

pytestmark = pytest.mark.django_db

LOANS = f'{BASE}tool-loans/'
RETURN = f'{LOANS}return/'
WORKERS = f'{LOANS}workers/'
SUMMARY = f'{LOANS}summary/'
LOOKUP = f'{BASE}personal-lookup/'
UTC = datetime.timezone.utc


@pytest.fixture
def world():
    return loan_world()


@pytest.fixture
def clock(monkeypatch):
    """``clock.set(y, m, d, h, mi, s)`` in UTC; ``clock.advance(seconds=...)``. No sleeping."""
    class Clock:
        now = datetime.datetime(2027, 3, 10, 4, 59, 0, tzinfo=UTC)    # Lima: 9 March 23:59

        def set(self, *args):
            self.now = datetime.datetime(*args, tzinfo=UTC)

        def advance(self, **kwargs):
            self.now += datetime.timedelta(**kwargs)

    state = Clock()
    monkeypatch.setattr(timezone, 'now', lambda: state.now)
    return state


def keeper(world):
    return client_for(world.central_keeper)


def create(world, *lines, user=None, warehouse=None, **extra):
    data = {
        'warehouse': (warehouse or world.central).pk, 'request_key': str(uuid.uuid4()),
        'items': [{'inventory_id': item.pk, 'quantity': str(q)} for item, q in lines], **extra,
    }
    if 'worker_name' not in data:
        data.setdefault('personal', world.worker.pk)
    return client_for(user or world.central_keeper).post(LOANS, data, format='json')


def send_back(world, *lines, user=None, warehouse=None, **extra):
    """``lines``: ``(loan_id, quantity[, condition, note])``."""
    items = []
    for loan_id, quantity, *rest in lines:
        condition, note = rest if rest else ('OK', '')
        items.append({'loan_id': loan_id, 'quantity': str(quantity), 'condition': condition, 'note': note})
    return client_for(user or world.central_keeper).post(
        RETURN, {'warehouse': (warehouse or world.central).pk, 'items': items, **extra},
        format='json',
    )


def code_of(response):
    return response.json().get('code')


# ---------------------------------------------------------------------------
# Dates: «today» is the day in America/Lima
# ---------------------------------------------------------------------------

class TestLimaDay:
    def summary(self, world):
        return keeper(world).get(SUMMARY).json()

    def test_a_daily_loan_at_2359_in_lima_is_overdue_one_minute_later(self, world, clock):
        first = create(world, (world.grinder, 1), kind='DAILY').json()['loans'][0]
        assert (first['loan_date'], first['due_date'], first['is_overdue']) == (
            '2027-03-09', '2027-03-09', False)
        assert (self.summary(world)['lent_today'], self.summary(world)['overdue']) == (1, 0)

        clock.advance(minutes=2)                                      # Lima: 10 March 00:01
        assert self.summary(world) == {
            'open': 1, 'overdue': 1, 'lent_today': 0, 'returned_today': 0, 'out_of_service_open': 0}
        assert keeper(world).get(f'{LOANS}{first["id"]}/').json()['is_overdue'] is True
        rows = keeper(world).get(LOANS, {'status': 'overdue'}).json()['results']
        assert [r['id'] for r in rows] == [first['id']]
        assert keeper(world).get(WORKERS).json()['results'][0]['overdue_loans'] == 1

    def test_returned_today_follows_lima_not_utc(self, world, clock):
        loan = create(world, (world.grinder, 2)).json()['loans'][0]
        response = send_back(world, (loan['id'], 1))                  # UTC is already the 10th
        assert response.json()['returns'][0]['returned_on'] == '2027-03-09'
        assert self.summary(world)['returned_today'] == 1
        clock.advance(minutes=2)
        assert self.summary(world)['returned_today'] == 0

    @pytest.mark.parametrize('field', ['loan_date', 'returned_on'])
    def test_the_utc_date_is_still_the_future_in_lima(self, world, clock, field):
        loan = create(world, (world.grinder, 2)).json()['loans'][0]
        before = snapshot()
        if field == 'loan_date':
            response = create(world, (world.grinder, 1), loan_date='2027-03-10')
        else:
            response = send_back(world, (loan['id'], 1), returned_on='2027-03-10')
        assert response.status_code == 400 and field in response.json()['detail'], response.content
        assert snapshot() == before

    @pytest.mark.parametrize('days, overdue', [(0, False), (1, False), (2, True)])
    def test_overdue_starts_the_day_after_the_due_date(self, world, clock, days, overdue):
        loan = create(world, (world.grinder, 1), due_date='2027-03-10').json()['loans'][0]
        clock.advance(days=days)
        assert keeper(world).get(f'{LOANS}{loan["id"]}/').json()['is_overdue'] is overdue

    def test_a_field_loan_without_date_never_expires(self, world, clock):
        loan = create(world, (world.grinder, 1), kind='FIELD').json()['loans'][0]
        assert loan['due_date'] is None
        clock.advance(days=900)
        data = keeper(world).get(f'{LOANS}{loan["id"]}/').json()
        assert data['is_overdue'] is False and self.summary(world)['overdue'] == 0

    def test_due_date_equal_to_loan_date_and_return_that_same_day_are_valid(self, world, clock):
        loan = create(
            world, (world.grinder, 1), loan_date='2027-03-01', due_date='2027-03-01').json()['loans'][0]
        response = send_back(world, (loan['id'], 1), returned_on='2027-02-28')
        assert response.status_code == 400 and 'returned_on' in response.json()['detail']
        assert send_back(world, (loan['id'], 1), returned_on='2027-03-01').status_code == 200

    def test_a_closed_loan_is_never_overdue(self, world, clock):
        loan = create(world, (world.grinder, 1), kind='DAILY').json()['loans'][0]
        send_back(world, (loan['id'], 1))
        clock.advance(days=5)
        assert keeper(world).get(f'{LOANS}{loan["id"]}/').json()['is_overdue'] is False


# ---------------------------------------------------------------------------
# The identical-return window, on a controlled clock
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('seconds, status', [(0, 409), (14, 409), (16, 200)])
def test_the_identical_return_window_is_15_seconds(world, clock, real_exit_guards, seconds, status):
    loan = create(world, (world.grinder, 5)).json()['loans'][0]
    assert send_back(world, (loan['id'], 1)).status_code == 200
    clock.advance(seconds=seconds)
    response = send_back(world, (loan['id'], 1))
    assert response.status_code == status, response.content
    assert ToolReturn.objects.count() == (1 if status == 409 else 2)
    assert_invariants()


def test_one_repeated_event_rejects_the_whole_batch(world, real_exit_guards):
    first, second = create(world, (world.grinder, 3), (world.cable, 3)).json()['loans']
    assert send_back(world, (first['id'], 1)).status_code == 200
    before = snapshot()
    response = send_back(world, (second['id'], 1), (first['id'], 1))
    assert (response.status_code, code_of(response)) == (409, 'DUPLICATE_RETURN')
    assert snapshot() == before


# ---------------------------------------------------------------------------
# request_key
# ---------------------------------------------------------------------------

def test_the_replay_answers_after_everything_was_returned(world):
    key = str(uuid.uuid4())
    loan = create(world, (world.grinder, 2), request_key=key).json()['loans'][0]
    send_back(world, (loan['id'], 2))
    again = create(world, (world.grinder, 2), request_key=key)
    assert again.status_code == 200 and again.json()['loans'][0]['status'] == 'closed'
    assert ToolLoan.objects.count() == 1
    assert figures(world.central, world.grinder) == (D(10), D(0), D(0))


def test_another_keeper_cannot_read_a_batch_by_reusing_its_key(world):
    key = str(uuid.uuid4())
    create(world, (world.grinder, 2), request_key=key)
    other = make_user('q_central_2', RoleChoices.CENTRAL_WAREHOUSE)
    response = create(world, (world.grinder, 2), request_key=key, user=other)
    assert (response.status_code, code_of(response)) == (409, 'REQUEST_KEY_REUSED')
    assert 'loans' not in response.json() and 'ZUTANO' not in response.content.decode()
    # Somebody who cannot lend there gets nothing at all.
    response = create(world, (world.grinder, 2), request_key=key, user=world.keeper_a)
    assert response.status_code == 403 and 'ZUTANO' not in response.content.decode()


# ---------------------------------------------------------------------------
# All or nothing, over HTTP
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('bad, status, code', [
    (('helmet', 1), 400, 'INSUFFICIENT_AVAILABLE_STOCK'),
    (('drill', 2), 409, 'SERIALIZED_ITEM_SINGLE_UNIT'),
    (('drill', '0.5'), 409, 'SERIALIZED_ITEM_SINGLE_UNIT'),
    (('grinder', '1.5'), 400, 'QUANTITY_MUST_BE_INTEGER'),
    (('cable', 0), 400, 'TOOL_LOAN_EMPTY'),
])
def test_one_bad_line_of_a_loan_writes_none(world, bad, status, code):
    before = snapshot()
    response = create(world, (world.cable, 1), (getattr(world, bad[0]), bad[1]))
    assert (response.status_code, code_of(response)) == (status, code), response.content
    assert snapshot() == before


@pytest.mark.parametrize('bad, status, code', [
    (('second', 9), 400, 'RETURN_EXCEEDS_PENDING'),
    (('second', 1, 'LOST', ''), 400, 'RETURN_NOTE_REQUIRED'),
    (('second', '0.5'), 400, 'QUANTITY_MUST_BE_INTEGER'),
    (('second', 0), 400, 'TOOL_LOAN_EMPTY'),
    (('foreign', 1), 404, 'LOAN_NOT_FOUND'),
    (('closed', 1), 409, 'LOAN_CLOSED'),
    (('cancelled', 1), 409, 'LOAN_CLOSED'),
])
def test_one_bad_line_of_a_return_writes_none(world, bad, status, code):
    loans = {
        'first': lend(world, (world.cable, 2)).loans[0],
        'second': lend(world, (world.grinder, 2)).loans[0],
        'foreign': lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0],
        'closed': lend(world, (world.grinder, 1)).loans[0],
        'cancelled': lend(world, (world.grinder, 1)).loans[0],
    }
    give_back(world, (loans['closed'], 1))
    tool_loans.cancel_loan(
        user=world.central_keeper, loan_id=loans['cancelled'].pk, reason='x')
    before = snapshot()
    name, *rest = bad
    response = send_back(world, (loans['first'].pk, 1, 'DAMAGED', 'roto'), (loans[name].pk, *rest))
    assert (response.status_code, code_of(response)) == (status, code), response.content
    assert snapshot() == before


def test_a_keeper_of_two_warehouses_cannot_mix_them_in_one_return(world):
    from apps.core.models import UserRole

    UserRole.objects.create(user=world.keeper_a, role=RoleChoices.SITE_WAREHOUSE, project=world.project_b)
    load(world, world.b, world.grinder, 3)
    in_a = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0]
    in_b = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.b).loans[0]
    before = snapshot()
    response = send_back(world, (in_a.pk, 1), (in_b.pk, 1), user=world.keeper_a, warehouse=world.a)
    assert (response.status_code, code_of(response)) == (404, 'LOAN_NOT_FOUND')
    assert snapshot() == before
    # Without saying which warehouse, somebody with two must choose.
    response = client_for(world.keeper_a).post(
        RETURN, {'items': [{'loan_id': in_a.pk, 'quantity': '1'}]}, format='json')
    assert (response.status_code, code_of(response)) == (400, 'WAREHOUSE_REQUIRED')


@pytest.mark.parametrize('action', ['return', 'cancel'])
def test_a_deactivated_warehouse_takes_no_writes(world, action):
    loan = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0]
    Warehouse.objects.filter(pk=world.a.pk).update(is_active=False)
    before = snapshot()
    if action == 'return':
        response = send_back(world, (loan.pk, 1), user=world.keeper_a, warehouse=world.a)
    else:
        response = client_for(world.keeper_a).post(
            f'{LOANS}{loan.pk}/cancel/', {'reason': 'x'}, format='json')
    assert (response.status_code, code_of(response)) == (400, 'WAREHOUSE_INACTIVE')
    assert snapshot() == before


def test_a_stock_mismatch_on_return_leaves_no_event(world):
    loan = lend(world, (world.grinder, 3)).loans[0]
    InventoryStock.objects.filter(inventory=world.grinder).update(loaned_quantity=1)
    before = snapshot()
    response = send_back(world, (loan.pk, 2, 'LOST', 'x'))
    assert (response.status_code, code_of(response)) == (409, 'LOAN_STOCK_MISMATCH')
    assert snapshot() == before


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------

class TestWorker:
    @pytest.mark.parametrize('state', ['VACACIONES', 'LICENCIA'])
    def test_on_leave_cannot_receive_but_is_not_flagged(self, world, state):
        """As built (decision to confirm): only ACTIVO receives; leave is not «ceased»."""
        loan = lend(world, (world.grinder, 2)).loans[0]
        Personal.objects.filter(pk=world.worker.pk).update(estado=state)
        response = create(world, (world.grinder, 1))
        assert (response.status_code, code_of(response)) == (400, 'WORKER_INACTIVE')
        assert keeper(world).get(f'{LOANS}{loan.pk}/').json()['worker']['is_active'] is True
        assert send_back(world, (loan.pk, 2)).status_code == 200

    def test_ceased_is_flagged_in_list_and_workers_and_can_return(self, world):
        loan = lend(world, (world.grinder, 2)).loans[0]
        Personal.objects.filter(pk=world.worker.pk).update(estado='CESADO')
        assert keeper(world).get(LOANS).json()['results'][0]['worker']['is_active'] is False
        assert keeper(world).get(WORKERS).json()['results'][0]['worker']['is_active'] is False
        assert send_back(world, (loan.pk, 2)).status_code == 200

    def test_spellings_of_a_typed_name_are_one_worker(self, world):
        names = ['José  Pruébas Ñandú', 'jose pruebas nandu', '  PRUÉBAS ÑANDÚ, José ']
        for name in names:
            assert create(world, (world.grinder, 1), worker_name=name).status_code == 201
        data = keeper(world).get(WORKERS).json()
        assert data['count'] == 1
        row = data['results'][0]
        assert row['open_loans'] == 3 and row['worker']['personal_id'] is None
        listed = keeper(world).get(LOANS, {'worker_key': row['worker']['key']}).json()
        assert listed['count'] == 3

    def test_a_typed_name_is_not_merged_with_the_registered_worker(self, world):
        lend(world, (world.grinder, 1))
        lend(world, (world.grinder, 1), worker_name=world.worker.apellidos_nombres)
        assert keeper(world).get(WORKERS).json()['count'] == 2

    def test_a_removed_record_keeps_the_snapshot_and_can_return(self, world):
        loan = lend(world, (world.grinder, 2)).loans[0]
        key = f'p:{world.worker.pk}'
        world.worker.delete()
        data = keeper(world).get(f'{LOANS}{loan.pk}/').json()
        assert data['worker'] == {
            'personal_id': None, 'name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador',
            'key': key, 'is_active': False,
        }
        row = keeper(world).get(WORKERS).json()['results'][0]
        assert (row['worker']['key'], row['worker']['is_active'], row['open_loans']) == (key, False, 1)
        assert keeper(world).get(LOANS, {'worker_key': key}).json()['count'] == 1
        assert send_back(world, (loan.pk, 2, 'DAMAGED', 'roto')).status_code == 200
        assert_invariants()

    def test_searching_a_worker_counts_everything_he_holds(self, world):
        create(world, (world.grinder, 1), worker_name='José Ficticio')
        create(world, (world.grinder, 1), worker_name='jose ficticio')
        rows = keeper(world).get(WORKERS, {'search': 'josé'}).json()['results']
        assert [row['open_loans'] for row in rows] == [2]


# ---------------------------------------------------------------------------
# Equipment with serial while it is out
# ---------------------------------------------------------------------------

class TestLentEquipment:
    @pytest.fixture
    def out(self, world):
        return lend(world, (world.drill, 1)).loans[0]

    @pytest.mark.parametrize('call', ['exit', 'batch', 'epp', 'transfer', 'entry'])
    def test_it_cannot_leave_nor_enter_again(self, world, out, call):
        before = snapshot()
        client = client_for(world.central_keeper)
        exit_data = {
            'warehouse': world.central.pk, 'destination_type': 'PROJECT', 'destination_detail': 'F',
        }
        if call == 'exit':
            response = client.post(
                f'{BASE}movements/exit/', {**exit_data, 'inventory': world.drill.pk, 'quantity': '1'},
                format='json')
        elif call == 'batch':
            response = client.post(
                f'{BASE}movements/batch-exit/',
                {**exit_data, 'items': [{'inventory': world.drill.pk, 'quantity': '1'}]},
                format='json')
        elif call == 'epp':
            response = client.post(f'{BASE}movements/epp-delivery/', {
                'warehouse': world.central.pk, 'movement_date': '2026-10-16',
                'recipient': {'name': 'Persona de Prueba'},
                'items': [{'inventory': world.drill.pk, 'quantity': '1'}],
            }, format='json')
        elif call == 'transfer':
            response = client.post(
                URL, payload(world.central, world.a, (world.drill, 1)), format='json')
        else:
            response = client_for(world.chief).post(f'{BASE}movements/entry/', {
                'inventory': world.drill.pk, 'quantity': '1', 'warehouse': world.a.pk,
                'source_type': 'PURCHASE',
            }, format='json')
        assert response.status_code in (400, 409), response.content
        assert snapshot() == before

    def test_a_negative_adjustment_cannot_write_it_off(self, world, out):
        with pytest.raises(ValueError, match='prestado: 1'):
            movements.register_adjustment(
                world.drill, D(-1), world.central, None, 'x', world.central_keeper)

    @pytest.mark.parametrize('how', ['deliver', 'dispatch'])
    def test_it_cannot_go_to_a_request(self, world, out, requester, how):
        rq = make_request(number='RQ-2027-0009', requester=requester, project=world.project_a)
        rq.status = RQStatusChoices.IN_STOCK
        rq.save(update_fields=['status'])
        line = make_line(rq, 1, quantity=1, inventory_item=world.drill, confirmed=True)
        before = snapshot()
        client = client_for(world.central_keeper)
        if how == 'deliver':
            response = client.post(
                f'{BASE}pending-requests/{rq.pk}/deliver/',
                {'lines': [{'request_item_id': line.pk, 'quantity': '1'}]}, format='json')
            assert response.status_code == 409, response.content
        else:
            response = client.post(
                f'/api/v1/requests/{rq.pk}/action/',
                {'action': 'DISPATCHED', 'acting_role': 'CENTRAL_WAREHOUSE'}, format='json')
            assert response.status_code == 200, response.content      # the flow never blocks
        assert snapshot() == before

    @pytest.mark.parametrize('condition', ['OK', 'DAMAGED', 'LOST'])
    def test_returning_it(self, world, out, condition):
        assert send_back(world, (out.pk, 1, condition, 'nota')).status_code == 200
        broken = 0 if condition == 'OK' else 1
        assert figures(world.central, world.drill) == (D(1), D(0), D(broken))
        again = create(world, (world.drill, 1))
        assert again.status_code == (201 if condition == 'OK' else 400)
        assert_invariants()

    def test_it_comes_back_whole(self, world):
        cable = world.cable                  # unit M: only the serial makes it indivisible
        cable.serial_number = 'C-QA'
        cable.save(update_fields=['serial_number'])
        InventoryStock.objects.filter(inventory=cable).update(quantity=1)
        loan = lend(world, (cable, 1)).loans[0]
        response = send_back(world, (loan.pk, '0.5', 'LOST', 'nota'))
        assert response.status_code in (400, 409), response.content


# ---------------------------------------------------------------------------
# Historical pool
# ---------------------------------------------------------------------------

def test_assigning_the_pool_keeps_closed_and_cancelled_history_readable(world):
    closed = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0]
    give_back(world, (closed, 1), user=world.keeper_a, warehouse=world.a)
    ToolLoan.objects.update(warehouse=world.legacy)
    result = assign_legacy_site_warehouse('TR-A')
    assert result['tool_loans'] == 1
    assert client_for(world.keeper_a).get(f'{LOANS}{closed.pk}/').status_code == 200


# ---------------------------------------------------------------------------
# The list under load
# ---------------------------------------------------------------------------

def many_loans(world, count):
    InventoryStock.objects.filter(inventory=world.grinder).update(quantity=500)
    ids = []
    for number in range(count):
        batch = lend(
            world, (world.grinder, 1), worker_name=f'Obrero Prueba {number % 25:02d}',
            loan_date=tool_loans.today() - datetime.timedelta(days=number % 3),
        )
        ids.append(batch.loans[0].pk)
    return ids


def queries(client, url, **params):
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url, params)
    assert response.status_code == 200, response.content
    return len(captured), response.json()


def test_the_queries_do_not_grow_with_the_rows(world):
    client = client_for(world.chief)
    first = lend(world, (world.cable, 5)).loans[0]
    give_back(world, (first, 1))

    def measure():
        return {
            'list': queries(client, LOANS, page_size=100)[0],
            'detail': queries(client, f'{LOANS}{first.pk}/')[0],
            'workers': queries(client, WORKERS, page_size=100)[0],
            'summary': queries(client, SUMMARY)[0],
        }

    small = measure()
    many_loans(world, 50)
    for _ in range(3):
        give_back(world, (first, 1))
    assert measure() == small
    assert max(small.values()) <= 10, small


def test_pages_are_stable_and_do_not_overlap(world):
    created = many_loans(world, 50)
    client = keeper(world)

    def walk():
        seen, page = [], 1
        while True:
            data = client.get(LOANS, {'page_size': 7, 'page': page}).json()
            seen += [row['id'] for row in data['results']]
            if not data['next']:
                return seen, data['count']
            page += 1

    seen, count = walk()
    assert count == 50 and len(seen) == 50 and set(seen) == set(created)
    assert walk()[0] == seen
    workers = []
    for page in (1, 2, 3):
        workers += [r['worker']['key'] for r in
                    client.get(WORKERS, {'page_size': 10, 'page': page}).json()['results']]
    assert len(workers) == len(set(workers)) == 25


def test_filters_combine(world):
    wanted = lend(
        world, (world.drill, 1), kind='DAILY', loan_date=tool_loans.today() - datetime.timedelta(1),
    ).loans[0]
    lend(world, (world.grinder, 1), kind='DAILY')
    lend(world, (world.grinder, 1), kind='FIELD', user=world.keeper_a, warehouse=world.a)
    client = client_for(world.chief)
    params = {
        'warehouse': world.central.pk, 'status': 'overdue', 'kind': 'DAILY',
        'personal': world.worker.pk, 'worker_key': wanted.worker_key, 'inventory': world.drill.pk,
        'date': wanted.loan_date.isoformat(), 'search': 'zz-9',
    }
    assert [r['id'] for r in client.get(LOANS, params).json()['results']] == [wanted.pk]
    for name, other in (('warehouse', world.a.pk), ('kind', 'FIELD'), ('search', 'nada')):
        assert client.get(LOANS, {**params, name: other}).json()['count'] == 0, name
    for text in ('TL-001', 'amoladora', 'zutano'):
        assert client.get(LOANS, {'search': text}).json()['count'] >= 2, text


def test_a_cancelled_loan_is_only_in_all(world):
    loan = lend(world, (world.grinder, 1)).loans[0]
    tool_loans.cancel_loan(user=world.central_keeper, loan_id=loan.pk, reason='x')
    client = keeper(world)
    counts = {s: client.get(LOANS, {'status': s}).json()['count']
              for s in ('all', 'open', 'closed', 'overdue')}
    assert counts == {'all': 1, 'open': 0, 'closed': 0, 'overdue': 0}
    assert client.get(WORKERS).json()['count'] == 0


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------

def test_no_answer_nor_log_carries_dni_or_badge(world, app_logs):
    loan = create(world, (world.grinder, 2)).json()
    pk = loan['loans'][0]['id']
    client = keeper(world)
    responses = [
        client.get(LOANS, {'search': '90000001'}), client.get(LOANS, {'search': 'FK-7001'}),
        client.get(LOANS), client.get(f'{LOANS}{pk}/'), client.get(WORKERS), client.get(SUMMARY),
        create(world, (world.grinder, 99)), create(world, (world.grinder, 1), personal=world.ceased.pk),
        send_back(world, (pk, 1, 'LOST', 'nota')),
        client.post(f'{LOANS}{pk}/cancel/', {'reason': 'x'}, format='json'),
        client.options(LOANS),
    ]
    assert responses[0].json()['count'] == 0 == responses[1].json()['count']
    text = ''.join(json.dumps(r.json()) for r in responses) + app_logs.dump()
    for secret in ('90000001', '90000002', 'FK-7001'):
        # The list echoes nothing of the search either.
        assert secret not in text, secret


@pytest.mark.parametrize('partial', ['9000000', '90000', 'FK-70', '7001', '900000019'])
def test_a_partial_document_answers_like_a_nonexistent_one(world, partial):
    client = keeper(world)
    answer = client.get(LOOKUP, {'search': partial})
    nonexistent = client.get(LOOKUP, {'search': '55555555'})
    assert (answer.status_code, answer.json()) == (nonexistent.status_code, nonexistent.json())
    assert answer.json() == []


# ---------------------------------------------------------------------------
# Admin by direct URL
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('name, model', [
    ('toolloan', ToolLoan), ('toolreturn', ToolReturn), ('tooloutofservice', ToolOutOfService),
])
def test_the_admin_offers_no_way_to_write_loans(world, client, superuser, name, model):
    loan = lend(world, (world.grinder, 2)).loans[0]
    give_back(world, (loan, 1, 'DAMAGED', 'roto'))
    client.force_login(superuser)
    base = f'/mgmt-panel/warehouse/{name}/'
    pk = model.objects.get().pk
    before = snapshot()
    assert client.get(f'{base}add/').status_code == 403
    assert client.post(f'{base}add/', {'quantity': '1'}).status_code == 403
    assert client.get(f'{base}{pk}/delete/').status_code == 403
    assert client.post(f'{base}{pk}/delete/', {'post': 'yes'}).status_code == 403
    assert client.post(f'{base}{pk}/change/', {'quantity': '9'}).status_code == 403
    client.post(base, {'action': 'delete_selected', '_selected_action': [pk], 'post': 'yes'})
    assert model.objects.filter(pk=pk).exists() and snapshot() == before


def test_the_admin_item_page_cannot_lower_the_stock_below_what_is_held(world, client, superuser):
    from apps.warehouse.admin import InventoryStockAdminForm

    lend(world, (world.grinder, 4))
    row = InventoryStock.objects.get(warehouse=world.central, inventory=world.grinder)
    form = InventoryStockAdminForm(
        {'inventory': world.grinder.pk, 'warehouse_type': 'CENTRAL', 'quantity': '3',
         'site_location': ''}, instance=row)
    assert not form.is_valid() and 'prestado: 4' in str(form.errors)
