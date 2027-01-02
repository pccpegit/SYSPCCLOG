"""
SYSPCC-053 (QA): the list additions combined and at their edges, the worker search by document
and the whole path from loading personnel to the daily report, over HTTP. Invented data.
"""
import datetime
import io
import json
import uuid

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import Workbook

from apps.core.models import Personal
from apps.warehouse.models import InventoryStock
from apps.warehouse.services import tool_loans

from .conftest import client_for
from .tool_loan_world import assert_invariants, give_back, lend, loan_world
from .transfer_world import BASE

pytestmark = pytest.mark.django_db

LOANS = f'{BASE}tool-loans/'
RETURN = f'{LOANS}return/'
WORKERS = f'{LOANS}workers/'
LOOKUP = f'{BASE}personal-lookup/'
UTC = datetime.timezone.utc
NOBODY = {'count': 0, 'next': None, 'previous': None, 'results': []}


@pytest.fixture
def world():
    return loan_world()


def get(user, url, **params):
    response = client_for(user).get(url, params)
    assert response.status_code == 200, response.content
    return response.json()


def ids(user, **params):
    return [row['id'] for row in get(user, LOANS, **params)['results']]


# ---------------------------------------------------------------------------
# Dates and states
# ---------------------------------------------------------------------------

def test_the_range_uses_the_lima_day_around_midnight(world, monkeypatch):
    now = {'at': datetime.datetime(2027, 3, 10, 4, 59, tzinfo=UTC)}        # Lima: 9th, 23:59
    monkeypatch.setattr(timezone, 'now', lambda: now['at'])
    late = lend(world, (world.grinder, 1)).loans[0]
    now['at'] += datetime.timedelta(minutes=2)                              # Lima: 10th, 00:01
    early = lend(world, (world.grinder, 1)).loans[0]
    user = world.central_keeper

    assert ids(user, date_from='2027-03-09', date_to='2027-03-09') == [late.pk]
    assert ids(user, date_from='2027-03-10') == [early.pk]
    assert ids(user, date_to='2027-03-08') == []
    assert ids(user, date='2027-03-10') == [early.pk]


@pytest.mark.parametrize('value', [
    ' 2027-01-01', '2027-1-1', '20270101', '2027-01-01T00:00', '2027-02-29', '01/01/2027',
    '２０２７-01-01',
])
@pytest.mark.parametrize('name', ['date_from', 'date_to'])
def test_only_a_strict_iso_day_is_a_date(world, name, value):
    response = client_for(world.chief).get(LOANS, {name: value})
    assert response.status_code == 400 and list(response.json()['detail']) == [name]


class TestCombined:
    @pytest.fixture
    def data(self, world):
        today = tool_loans.today()
        ago = lambda days: today - datetime.timedelta(days=days)        # noqa: E731
        cancelled = lend(world, (world.grinder, 1), loan_date=ago(3), kind='FIELD').loans[0]
        tool_loans.cancel_loan(user=world.central_keeper, loan_id=cancelled.pk, reason='error')
        other = lend(
            world, (world.grinder, 1), loan_date=ago(1), user=world.keeper_a, warehouse=world.a,
        ).loans[0]
        tool_loans.cancel_loan(user=world.keeper_a, loan_id=other.pk, reason='error')
        returned = lend(world, (world.grinder, 2), loan_date=ago(3)).loans[0]
        give_back(world, (returned, 2))
        open_ = lend(world, (world.drill, 1), loan_date=ago(2)).loans[0]
        return {'cancelled': cancelled, 'other': other, 'returned': returned, 'open': open_,
                'ago': lambda days: ago(days).isoformat(), 'today': today.isoformat()}

    def test_cancelled_with_everything_else(self, world, data):
        pk, other, ago = data['cancelled'].pk, data['other'].pk, data['ago']
        user = world.chief
        assert ids(user, status='cancelled') == [other, pk]
        assert ids(user, status='cancelled', warehouse=world.central.pk) == [pk]
        assert ids(user, status='cancelled', kind='FIELD') == [pk]
        assert ids(user, status='cancelled', kind='DAILY') == []
        assert ids(user, status='cancelled', search='amolad', date_to=ago(3)) == [pk]
        assert ids(user, status='cancelled', worker_key=data['cancelled'].worker_key,
                   date_from=ago(2)) == [other]
        assert ids(user, status='cancelled', date=ago(3)) == []
        (row,) = get(user, LOANS, status='cancelled', kind='FIELD', with_returns='true')['results']
        assert (row['returns'], row['status'], row['pending_quantity']) == ([], 'cancelled', '0.000')
        assert ids(world.central_keeper, status='cancelled') == [pk]

    def test_date_and_range_and_state_are_all_required(self, world, data):
        user, ago = world.central_keeper, data['ago']
        # ``date`` = lent or returned that day; the range looks only at the loan date.
        assert ids(user, date=data['today']) == [data['returned'].pk]
        assert ids(user, date=data['today'], date_to=ago(3)) == [data['returned'].pk]
        assert ids(user, date=data['today'], date_from=ago(2)) == []
        assert ids(user, date=data['today'], status='open') == []
        assert ids(user, date=data['today'], status='closed', search='zutano',
                   date_from=ago(3), date_to=ago(3)) == [data['returned'].pk]
        assert ids(user, status='open', date_from=ago(2), date_to=ago(2),
                   search='zz-991') == [data['open'].pk]


def test_pages_with_returns_are_complete_stable_and_cost_the_same(world):
    InventoryStock.objects.filter(inventory=world.grinder).update(quantity=500)
    expected = {}
    for number in range(50):
        loan = lend(world, (world.grinder, 3), worker_name=f'Obrero Prueba {number}').loans[0]
        for _ in range(number % 3):
            give_back(world, (loan, 1))
        expected[loan.pk] = number % 3
    client = client_for(world.central_keeper)

    def page(number, size):
        with CaptureQueriesContext(connection) as captured:
            response = client.get(LOANS, {'with_returns': 'true', 'page': number, 'page_size': size})
        assert response.status_code == 200, response.content
        return response.json(), len(captured)

    rows, costs = [], set()
    for number in range(1, 9):
        data, cost = page(number, 7)
        assert data['count'] == 50
        rows += data['results']
        costs.add(cost)
    assert {row['id']: len(row['returns']) for row in rows} == expected and len(rows) == 50
    assert len(costs) == 1
    assert page(1, 100)[1] == costs.pop()


# ---------------------------------------------------------------------------
# Worker search by document
# ---------------------------------------------------------------------------

class TestWorkersByDocument:
    @pytest.fixture
    def held(self, world):
        return lend(world, (world.grinder, 2)).loans[0]

    @pytest.mark.parametrize('text', ['90000001', '  90000001  ', 'FK-7001', 'fk-7001'])
    def test_the_whole_document_finds_him_and_is_never_echoed(self, world, held, app_logs, text):
        data = get(world.central_keeper, WORKERS, search=text)
        assert [r['worker']['key'] for r in data['results']] == [held.worker_key]
        dump = json.dumps(data) + app_logs.dump()
        assert '90000001' not in dump and 'fk-7001' not in dump.lower()

    @pytest.mark.parametrize('text', [
        '9000000', '900000011', 'FK-700', 'K-7001', 'FK 7001', '9000 0001', '99999999', 'ZZ-0000',
    ])
    def test_parts_and_unknown_documents_answer_the_same(self, world, held, text):
        assert get(world.central_keeper, WORKERS, search=text) == NOBODY

    @pytest.mark.parametrize('user', ['keeper_a', 'keeper_b'])
    def test_out_of_scope_looks_like_nobody(self, world, held, user):
        assert get(getattr(world, user), WORKERS, search='90000001') == NOBODY
        assert get(getattr(world, user), WORKERS, search='FK-7001') == NOBODY

    def test_without_open_loans_looks_like_nobody(self, world, held):
        give_back(world, (held, 2))
        assert get(world.chief, WORKERS, search='90000001') == NOBODY

    def test_a_ceased_worker_with_loans_is_still_found(self, world, held):
        Personal.objects.filter(pk=world.worker.pk).update(estado='CESADO')
        (row,) = get(world.central_keeper, WORKERS, search='90000001')['results']
        assert (row['worker']['is_active'], row['open_loans']) == (False, 1)

    def test_the_list_search_does_not_take_documents(self, world, held):
        assert get(world.central_keeper, LOANS, search='90000001')['count'] == 0


# ---------------------------------------------------------------------------
# From the personnel list to the daily report
# ---------------------------------------------------------------------------

def test_from_loading_personnel_to_the_daily_report(world, tmp_path, app_logs):
    book = Workbook()
    book.active.append(['DNI', 'FOTOCHECK', 'APELLIDOS Y NOMBRES', 'CARGO'])
    book.active.append(['92000001', 'OB-9001', 'Ficticia Obrera Lucia', 'Soldadora'])
    path = tmp_path / 'lista.xlsx'
    book.save(path)
    call_command('load_site_personnel', '--file', str(path), '--project', 'tr-a', stdout=io.StringIO())
    client = client_for(world.central_keeper)
    today = tool_loans.today().isoformat()
    answers = []

    def call(method, url, data=None, status=200):
        response = (client.get(url, data) if method == 'get'
                    else client.post(url, data, format='json'))
        assert response.status_code == status, response.content
        answers.append(response.content.decode())
        return response.json()

    (person,) = call('get', LOOKUP, {'search': 'ob-9001'})
    loans = call('post', LOANS, {
        'personal': person['id'], 'kind': 'DAILY', 'request_key': str(uuid.uuid4()),
        'items': [{'inventory_id': world.grinder.pk, 'quantity': '3'},
                  {'inventory_id': world.cable.pk, 'quantity': '2'}],
    }, status=201)['loans']
    grinder, cable = loans
    (worker,) = call('get', WORKERS, {'search': '92000001'})['results']
    assert (worker['worker']['name'], worker['open_loans']) == ('Ficticia Obrera Lucia', 2)

    call('post', RETURN, {'items': [{
        'loan_id': grinder['id'], 'quantity': '1', 'condition': 'DAMAGED', 'note': 'Disco roto',
    }]})
    report = call('get', LOANS, {'date': today, 'with_returns': 'true', 'status': 'all'})
    rows = {row['id']: row for row in report['results']}
    assert (rows[grinder['id']]['loan_date'], rows[grinder['id']]['quantity'],
            rows[grinder['id']]['pending_quantity']) == (today, '3.000', '2.000')
    assert [(r['returned_on'], r['quantity'], r['condition']) for r in rows[grinder['id']]['returns']] == [
        (today, '1.000', 'DAMAGED')]
    assert rows[cable['id']]['returns'] == []

    call('post', f'{LOANS}{cable["id"]}/cancel/', {'reason': 'Registrado por error'})
    assert [r['id'] for r in call('get', LOANS, {'status': 'cancelled'})['results']] == [cable['id']]
    after = call('get', LOANS, {'date': today, 'with_returns': 'true', 'status': 'all'})
    assert [r['id'] for r in after['results']] == [grinder['id']]
    assert call('get', WORKERS, {'search': '92000001'})['results'][0]['open_loans'] == 1
    assert_invariants()
    dump = ''.join(answers) + app_logs.dump()
    assert '92000001' not in dump and 'ob-9001' not in dump.lower()
