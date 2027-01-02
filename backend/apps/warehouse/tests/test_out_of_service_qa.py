"""
SYSPCC-054 (QA): gaps of the unserviceable items over HTTP: separation of duties of the write-off,
every refusal leaving everything as it was, splits, double submit with a controlled clock, the
kardex, dates around midnight in Lima and scope. All data is synthetic.
"""
import datetime
from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import UserRole
from apps.warehouse.models import InventoryMovement, ToolOutOfService
from apps.warehouse.services import movements, tool_loans

from .conftest import client_for, make_user
from .test_out_of_service_api import (
    OOS,
    assert_error,
    assert_field_error,
    body,
    get,
    get_plain,
    mark,
    post,
    resolve,
)
from .tool_loan_world import D, assert_invariants, figures, lend, loan_world, snapshot
from .transfer_world import BASE, load

pytestmark = pytest.mark.django_db

LOANS = f'{BASE}tool-loans/'


@pytest.fixture
def world():
    return loan_world()


def state():
    return snapshot(), list(ToolOutOfService.objects.order_by('pk').values_list(
        'pk', 'quantity', 'resolution', 'resolved_by', 'resolved_on', 'resolution_note',
        'adjustment', 'note', 'reported_by', 'reported_on', 'reason',
    ))


def lend_over_http(keeper, world, quantity, warehouse=None):
    response = post(keeper, LOANS, {
        'warehouse': (warehouse or world.central).pk, 'personal': world.worker.pk,
        'kind': 'REGULAR', 'request_key': '00000000-0000-4000-8000-0000000000%02d' % quantity,
        'items': [{'inventory_id': world.grinder.pk, 'quantity': str(quantity)}],
    })
    assert response.status_code == 201, response.content
    return response.json()['loans'][0]


def return_over_http(keeper, loan, quantity, condition='DAMAGED'):
    response = post(keeper, f'{LOANS}return/', {'warehouse': loan['warehouse']['id'], 'items': [
        {'loan_id': loan['id'], 'quantity': str(quantity), 'condition': condition,
         'note': 'Llegó roto'},
    ]})
    assert response.status_code == 200, response.content
    return response.json()['out_of_service'][0]


# ---------------------------------------------------------------------------
# Separation of duties
# ---------------------------------------------------------------------------

class TestWhoReportedNeverWritesOff:
    @pytest.fixture
    def dual(self, world):
        """The same person keeps the Central and is Logistics chief."""
        UserRole.objects.create(user=world.central_keeper, role=RoleChoices.LOGISTICS_CHIEF)
        return world.central_keeper

    def test_a_record_born_from_a_return_the_chief_received(self, world, dual):
        loan = lend_over_http(dual, world, 3)
        record = return_over_http(dual, loan, 3)
        assert record['reported_by']['id'] == dual.pk
        assert (record['can_repair'], record['can_write_off']) == (True, False)
        before = state()
        assert_error(resolve(dual, record, 'write-off', 3), 403, 'WRITE_OFF_REQUIRES_OTHER_PERSON')
        assert state() == before
        response = resolve(world.supervisor, record, 'write-off', 3)
        assert response.status_code == 200, response.content
        assert response.json()['resolved']['resolved_by']['id'] == world.supervisor.pk
        assert figures(world.central, world.grinder) == (D(7), 0, 0)

    def test_both_halves_of_a_split_keep_who_reported(self, world, dual):
        record = mark(world, 4, user=dual)
        first = resolve(world.supervisor, record, 'write-off', 1).json()
        assert first['resolved']['reported_by']['id'] == dual.pk
        assert first['remaining']['can_write_off'] is True        # the supervisor is not him
        assert get(dual, f'{OOS}{record["id"]}/')['can_write_off'] is False
        before = state()
        assert_error(resolve(dual, record, 'write-off', 1), 403, 'WRITE_OFF_REQUIRES_OTHER_PERSON')
        assert_error(resolve(dual, record, 'write-off'), 403, 'WRITE_OFF_REQUIRES_OTHER_PERSON')
        assert state() == before
        # He may repair his own report; the repaired part still names him as reporter.
        part = resolve(dual, record, 'repair', 1).json()['resolved']
        assert part['reported_by']['id'] == dual.pk
        assert resolve(world.chief, record, 'write-off', 2).status_code == 200
        assert figures(world.central, world.grinder) == (D(7), 0, 0)
        assert_invariants()

    def test_the_serializer_never_takes_the_reporter_or_the_approver_from_the_body(self, world):
        response = post(world.chief, OOS, {
            **body(world, 1), 'reported_by': world.supervisor.pk,
        })
        assert response.status_code == 201, response.content
        record = response.json()
        assert record['reported_by']['id'] == world.chief.pk
        before = state()
        forged = post(world.chief, f'{OOS}{record["id"]}/write-off/', {
            'note': 'x', 'reported_by': world.supervisor.pk, 'resolved_by': world.supervisor.pk,
        })
        assert_error(forged, 403, 'WRITE_OFF_REQUIRES_OTHER_PERSON')
        assert state() == before


def test_can_flags_say_what_the_server_does_for_every_combination(world, superuser):
    """Each actor x each record: ``can_repair`` / ``can_write_off`` against the real answer."""
    UserRole.objects.create(user=world.central_keeper, role=RoleChoices.LOGISTICS_CHIEF)
    dual = world.central_keeper
    plain_keeper = make_user('t_central_2', RoleChoices.CENTRAL_WAREHOUSE)
    loan = lend_over_http(dual, world, 2)
    from_return = return_over_http(dual, loan, 2)
    split = mark(world, 3, user=world.supervisor, reason='LOST')
    resolve(world.chief, split, 'write-off', 1)
    closed = mark(world, 1, user=plain_keeper)
    resolve(plain_keeper, closed, 'repair', 1)
    records = [
        mark(world, 1, user=world.chief), mark(world, 1, user=plain_keeper, note='otra'),
        mark(world, 1, user=world.keeper_a, warehouse=world.a.pk),
        from_return, split, closed,
    ]
    actors = [
        world.chief, world.supervisor, world.coordinator, dual, plain_keeper, world.keeper_a,
        world.keeper_b, world.requester, superuser,
    ]

    def accepted(user, record, action):
        with transaction.atomic():
            response = resolve(user, record, action, note='sonda')
            transaction.set_rollback(True)
        assert response.status_code in (200, 403, 404, 409), response.content
        return response.status_code == 200

    seen = set()
    for user in actors:
        for record in records:
            detail = client_for(user).get(f'{OOS}{record["id"]}/')
            flags = (False, False)
            if detail.status_code == 200:
                flags = (detail.json()['can_repair'], detail.json()['can_write_off'])
            real = (accepted(user, record, 'repair'), accepted(user, record, 'write-off'))
            assert flags == real, (user.username, record['id'], flags, real)
            seen.add(flags)
    assert seen == {(False, False), (True, False), (True, True)}


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

def test_every_refusal_over_http_leaves_everything_as_it_was(world, superuser, real_exit_guards):
    keeper = world.central_keeper
    pending = mark(world, 4, user=world.chief)
    twin = mark(world, 2, user=keeper, note='gemelo')
    done = mark(world, 1, user=keeper, reason='LOST', note='cerrado')
    assert resolve(keeper, done, 'repair', 1).status_code == 200

    def url(record, action):
        return f'{OOS}{record["id"]}/{action}/'

    cases = [
        (keeper, OOS, body(world, note=' '), 400, 'OUT_OF_SERVICE_NOTE_REQUIRED'),
        (keeper, OOS, body(world, '1.5'), 400, 'QUANTITY_MUST_BE_INTEGER'),
        (keeper, OOS, body(world, inventory_id=999999), 400, 'ITEM_NOT_FOUND'),
        (keeper, OOS, body(world, 2, item=world.drill), 409, 'SERIALIZED_ITEM_SINGLE_UNIT'),
        (keeper, OOS, body(world, 50), 400, 'INSUFFICIENT_AVAILABLE_STOCK'),
        (keeper, OOS, body(world, 2, note='gemelo'), 409, 'DUPLICATE_OUT_OF_SERVICE'),
        (keeper, OOS, body(world, warehouse=world.a.pk), 403, 'WAREHOUSE_FORBIDDEN'),
        (world.chief, OOS, body(world, warehouse=999999), 404, 'WAREHOUSE_NOT_FOUND'),
        (world.chief, OOS, body(world, warehouse=''), 400, 'WAREHOUSE_REQUIRED'),
        (keeper, url(pending, 'repair'), {'note': ''}, 400, 'OUT_OF_SERVICE_NOTE_REQUIRED'),
        (keeper, url(pending, 'repair'), {'note': 'x', 'quantity': '5'}, 400,
         'QUANTITY_EXCEEDS_RECORD'),
        (keeper, url(pending, 'repair'), {'note': 'x', 'quantity': '0.5'}, 400,
         'QUANTITY_MUST_BE_INTEGER'),
        (world.supervisor, url(pending, 'write-off'), {'note': 'x', 'quantity': '5'}, 400,
         'QUANTITY_EXCEEDS_RECORD'),
        (world.coordinator, url(pending, 'write-off'), {'note': 'x'}, 403, 'WRITE_OFF_FORBIDDEN'),
        (keeper, url(pending, 'write-off'), {'note': 'x'}, 403, 'WRITE_OFF_FORBIDDEN'),
        (world.chief, url(pending, 'write-off'), {'note': 'x'}, 403,
         'WRITE_OFF_REQUIRES_OTHER_PERSON'),
        (world.keeper_a, url(pending, 'repair'), {'note': 'x'}, 404, 'OUT_OF_SERVICE_NOT_FOUND'),
        (keeper, url(done, 'repair'), {'note': 'x'}, 409, 'OUT_OF_SERVICE_RESOLVED'),
        (world.chief, url(done, 'write-off'), {'note': 'x'}, 409, 'OUT_OF_SERVICE_RESOLVED'),
    ]
    for user, target, data, status, code in cases:
        before = state()
        assert_error(post(user, target, data), status, code)
        assert state() == before, (target, code)
    assert twin['id'] and get(world.chief)['count'] == 2
    assert_invariants()


@pytest.mark.parametrize('action', ['repair', 'write-off'])
def test_a_resolution_on_an_inactive_warehouse_cannot_happen(world, action):
    """A warehouse with something unserviceable cannot be deactivated (its stock is not zero)."""
    load(world, world.b, world.grinder, 2)
    record = mark(world, 2, user=world.keeper_b, warehouse=world.b.pk)
    response = client_for(world.chief).patch(
        f'{BASE}warehouses/{world.b.pk}/', {'is_active': False}, format='json')
    assert 400 <= response.status_code < 500, response.content
    world.b.refresh_from_db()
    assert world.b.is_active
    assert resolve(world.chief, record, action, 2).status_code == 200
    again = client_for(world.chief).patch(
        f'{BASE}warehouses/{world.b.pk}/', {'is_active': False}, format='json')
    # Only a write-off leaves the warehouse empty; a repaired unit is still there.
    assert (again.status_code == 200) is (action == 'write-off'), again.content


# ---------------------------------------------------------------------------
# Splits
# ---------------------------------------------------------------------------

ORIGIN = ('source', 'loan_id', 'worker', 'reported_by', 'reported_on', 'reason', 'note',
          'inventory', 'warehouse')


@pytest.mark.parametrize('origin', ['shelf', 'return'])
def test_three_splits_in_a_row_keep_the_id_and_the_origin(world, origin):
    keeper = world.central_keeper
    if origin == 'shelf':
        record = mark(world, 5, reason='LOST', reported_on='2026-03-10')
    else:
        record = return_over_http(keeper, lend_over_http(keeper, world, 5), 5, 'LOST')
    steps = [
        (keeper, 'repair', 1, 'uno'), (world.chief, 'write-off', 1, 'dos'),
        (keeper, 'repair', 1, 'tres'), (world.supervisor, 'write-off', None, 'cuatro'),
    ]
    parts = []
    for index, (user, action, quantity, note) in enumerate(steps):
        data = resolve(user, record, action, quantity, note).json()
        parts.append(data['resolved'])
        if index < 3:
            remaining = data['remaining']
            assert (remaining['id'], remaining['quantity'], remaining['status']) == (
                record['id'], f'{4 - index}.000', 'open')
            for key in ORIGIN:
                assert remaining[key] == record[key], key
        else:
            assert data['remaining'] is None and data['resolved']['id'] == record['id']
    assert len({p['id'] for p in parts}) == 4
    for part in parts:
        for key in ORIGIN:
            assert part[key] == record[key], key
    assert [p['quantity'] for p in parts] == ['1.000', '1.000', '1.000', '2.000']
    assert figures(world.central, world.grinder)[0] == D(7)       # 10 - 1 - 2
    assert figures(world.central, world.grinder)[2] == 0
    assert_invariants()


def test_a_stale_screen_cannot_resolve_more_than_what_is_left(world):
    record = mark(world, 4)
    assert resolve(world.central_keeper, record, 'repair', 3).status_code == 200
    before = state()
    assert_error(resolve(world.chief, record, 'write-off', 4), 400, 'QUANTITY_EXCEEDS_RECORD')
    assert state() == before
    assert resolve(world.chief, record, 'write-off', 1).status_code == 200


# ---------------------------------------------------------------------------
# Double submit, with the clock under control
# ---------------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = timezone.now()

        def advance(self, seconds):
            self.now += timedelta(seconds=seconds)

    value = Clock()
    monkeypatch.setattr(timezone, 'now', lambda: value.now)
    return value


class TestDoubleSubmit:
    @pytest.mark.parametrize('seconds, duplicate', [(0, True), (15, True), (15.001, False)])
    def test_of_a_mark(self, world, real_exit_guards, clock, seconds, duplicate):
        mark(world, 2)
        clock.advance(seconds)
        response = post(world.central_keeper, OOS, body(world, 2))
        assert response.status_code == (409 if duplicate else 201), response.content
        assert figures(world.central, world.grinder)[2] == D(2 if duplicate else 4)

    @pytest.mark.parametrize('action', ['repair', 'write-off'])
    @pytest.mark.parametrize('seconds, duplicate', [(0, True), (15, True), (15.001, False)])
    def test_of_a_partial_resolution(self, world, real_exit_guards, clock, action, seconds,
                                     duplicate):
        record = mark(world, 6)
        assert resolve(world.chief, record, action, 2).status_code == 200
        clock.advance(seconds)
        before = state()
        response = resolve(world.chief, record, action, 2)
        if duplicate:
            assert_error(response, 409, 'DUPLICATE_RESOLUTION')
            assert state() == before
        else:
            assert response.status_code == 200, response.content
            assert figures(world.central, world.grinder)[2] == D(2)

    @pytest.mark.parametrize('change', [
        {'note': 'otra nota'}, {'quantity': 1}, {'user': 'supervisor'}, {'action': 'write-off'},
    ])
    def test_something_different_is_not_a_duplicate(self, world, real_exit_guards, change):
        record = mark(world, 6)
        values = {'user': 'chief', 'action': 'repair', 'quantity': 2, 'note': 'igual'}
        first = resolve(world.chief, record, 'repair', 2, 'igual')
        assert first.status_code == 200
        values.update(change)
        second = resolve(
            getattr(world, values['user']), record, values['action'], values['quantity'],
            values['note'])
        assert second.status_code == 200, second.content

    def test_a_mark_compares_the_note(self, world, real_exit_guards):
        """Two real units broken in different ways, registered one after the other."""
        mark(world, 1, note='Cable cortado')
        response = post(world.central_keeper, OOS, body(world, 1, note='Disco roto'))
        assert response.status_code == 201, response.content
        assert_error(
            post(world.central_keeper, OOS, body(world, 1, note='  Disco roto ')),
            409, 'DUPLICATE_OUT_OF_SERVICE')

    def test_a_twin_record_is_not_the_same_operation(self, world, real_exit_guards, clock):
        first = mark(world, 4)
        clock.advance(16)                  # two genuine marks of identical data
        second = mark(world, 4)
        assert resolve(world.chief, first, 'repair', 2).status_code == 200
        response = resolve(world.chief, second, 'repair', 2)
        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# Kardex
# ---------------------------------------------------------------------------

def test_a_write_off_appears_in_the_kardex_and_in_the_movements(world):
    record = mark(world, 3)
    resolved = resolve(world.chief, record, 'write-off', 2, 'Motor fundido').json()['resolved']
    number = resolved['adjustment']['movement_number']

    kardex = get_plain(
        world.chief, f'{BASE}inventory/{world.grinder.pk}/kardex/?warehouse={world.central.pk}')
    row = next(m for m in kardex['movements'] if m['movement_number'] == number)
    assert (row['movement_type'], row['delta'], row['balance_after']) == ('ADJUSTMENT', -2.0, 8.0)
    assert kardex['closing_stock'] == 8.0
    assert row['registered_by'] == world.chief.pk
    assert row['notes'].startswith('Baja definitiva de inoperativo')
    assert str(resolved['id']) in row['notes'] and 'Motor fundido' in row['notes']

    listing = get_plain(
        world.chief, f'{BASE}movements/?warehouse={world.central.pk}&no_page=true')
    listed = [m for m in listing if m['movement_number'] == number]
    assert len(listed) == 1
    assert (listed[0]['registered_by'], float(listed[0]['quantity'])) == (world.chief.pk, 2.0)


def test_a_total_write_off_leaves_zero_and_serial_equipment_can_come_back(world):
    record = mark(world, 1, item=world.drill)
    assert resolve(world.chief, record, 'write-off', 1).status_code == 200
    assert figures(world.central, world.drill) == (0, 0, 0)
    load(world, world.central, world.drill, 1)
    assert figures(world.central, world.drill) == (1, 0, 0)
    again = mark(world, 1, item=world.drill, note='segunda vez')
    assert again['id'] != record['id']


# ---------------------------------------------------------------------------
# Numbering of the adjustment
# ---------------------------------------------------------------------------

class TestAdjustmentNumbering:
    """A real UNIQUE violation, with the message of the engine in use."""

    @pytest.fixture
    def taken(self, world):
        return InventoryMovement.objects.first().movement_number

    def test_one_collision_is_retried_and_writes_once(self, world, monkeypatch, taken):
        record = mark(world, 2)
        real = movements._generate_movement_number
        numbers = iter([taken])
        monkeypatch.setattr(
            movements, '_generate_movement_number',
            lambda kind: next(numbers, None) or real(kind))
        count = InventoryMovement.objects.count()
        response = resolve(world.chief, record, 'write-off', 1)
        assert response.status_code == 200, response.content
        assert InventoryMovement.objects.count() == count + 1
        assert figures(world.central, world.grinder) == (D(9), 0, D(1))
        assert ToolOutOfService.objects.count() == 2
        assert_invariants()

    def test_a_collision_every_time_is_a_409_with_nothing_written(self, world, monkeypatch, taken):
        record = mark(world, 2)
        calls = []

        def always(kind):
            calls.append(kind)
            return taken

        monkeypatch.setattr(movements, '_generate_movement_number', always)
        before = state()
        assert_error(resolve(world.chief, record, 'write-off', 1), 409, 'WRITE_OFF_BUSY')
        assert state() == before
        assert len(calls) == tool_loans._NUMBERING_ATTEMPTS

    def test_another_integrity_error_is_not_disguised(self, world, monkeypatch):
        record = mark(world, 2)

        def broken(*args, **kwargs):
            raise IntegrityError('some_other_constraint')

        monkeypatch.setattr(movements, 'register_adjustment', broken)
        before = state()
        with pytest.raises(IntegrityError):
            tool_loans.write_off_out_of_service(
                user=world.chief, record_id=record['id'], note='x')
        assert state() == before


# ---------------------------------------------------------------------------
# Dates: "today" is the day in Lima
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('utc, lima_day', [
    ('2027-01-02T23:59:59+00:00', '2027-01-02'),
    ('2027-01-03T00:00:00+00:00', '2027-01-02'),
    ('2027-01-03T04:59:59+00:00', '2027-01-02'),
    ('2027-01-03T05:00:00+00:00', '2027-01-03'),
])
def test_today_is_the_day_in_lima(world, monkeypatch, utc, lima_day):
    instant = datetime.datetime.fromisoformat(utc)
    monkeypatch.setattr(timezone, 'now', lambda: instant)
    today = datetime.date.fromisoformat(lima_day)
    after = (today + timedelta(days=1)).isoformat()

    assert_field_error(
        post(world.central_keeper, OOS, body(world, reported_on=after)), 'reported_on')
    omitted = mark(world, 1)
    assert omitted['reported_on'] == lima_day
    assert mark(world, 2, reported_on=lima_day)['reported_on'] == lima_day
    resolved = resolve(world.chief, omitted, 'write-off', 1).json()['resolved']
    assert resolved['resolved_on'] == lima_day
    movement = InventoryMovement.objects.get(pk=resolved['adjustment']['id'])
    assert movement.movement_date.isoformat() == lima_day


@pytest.mark.parametrize('value, ok', [('1999-12-31', False), ('2000-01-01', True)])
def test_lower_bound_of_the_report_over_http(world, value, ok):
    response = post(world.central_keeper, OOS, body(world, reported_on=value))
    if ok:
        assert response.status_code == 201, response.content
    else:
        assert_field_error(response, 'reported_on')


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------

class TestScope:
    def test_out_of_scope_answers_exactly_like_missing(self, world):
        record = mark(world, 2)
        client = client_for(world.keeper_a)
        missing = 987654
        assert client.get(f'{OOS}{record["id"]}/').json() == client.get(f'{OOS}{missing}/').json()
        for action in ('repair', 'write-off'):
            hidden = client.post(f'{OOS}{record["id"]}/{action}/', {'note': 'x'}, format='json')
            absent = client.post(f'{OOS}{missing}/{action}/', {'note': 'x'}, format='json')
            assert (hidden.status_code, hidden.json()) == (absent.status_code, absent.json())
            assert hidden.status_code == 404

    def test_a_warehouse_in_the_body_of_a_resolution_changes_nothing(self, world):
        record = mark(world, 2)
        before = state()
        response = post(world.keeper_a, f'{OOS}{record["id"]}/repair/', {
            'note': 'x', 'warehouse': world.a.pk, 'inventory_id': world.grinder.pk})
        assert_error(response, 404, 'OUT_OF_SERVICE_NOT_FOUND')
        assert state() == before
        response = post(world.central_keeper, f'{OOS}{record["id"]}/repair/', {
            'note': 'x', 'warehouse': world.a.pk})
        assert response.status_code == 200, response.content
        assert response.json()['resolved']['warehouse']['id'] == world.central.pk
        assert figures(world.a, world.grinder) == (D(10), 0, 0)

    def test_logistics_sees_all_or_one_warehouse(self, world):
        central = mark(world, 1)
        site = mark(world, 1, user=world.keeper_a, warehouse=world.a.pk)

        def ids(**params):
            return {r['id'] for r in get(world.chief, **params)['results']}

        assert ids() == {central['id'], site['id']}
        assert ids(warehouse=world.a.pk) == {site['id']}
        assert ids(warehouse='CENTRAL') == {central['id']}
        assert ids(inventory=world.grinder.pk, warehouse=world.b.pk) == set()

    def test_a_keeper_without_a_warehouse_marks_nothing(self, world):
        orphan = make_user('t_orphan', RoleChoices.SITE_WAREHOUSE)
        mark(world, 1)
        before = state()
        assert get(orphan)['count'] == 0
        response = post(orphan, OOS, body(world, warehouse=None))
        assert response.status_code in (400, 403), response.content
        assert state() == before


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

def test_records_cannot_be_deleted_from_the_admin_list(world, client, superuser):
    record = mark(world, 2)
    assert resolve(world.chief, record, 'write-off', 1).status_code == 200
    client.force_login(superuser)
    url = '/mgmt-panel/warehouse/tooloutofservice/'
    before = state()
    for row in ToolOutOfService.objects.all():
        client.post(url, {
            'action': 'delete_selected', '_selected_action': [row.pk], 'post': 'yes'})
        assert client.post(f'{url}{row.pk}/delete/', {'post': 'yes'}).status_code == 403
        assert client.post(f'{url}{row.pk}/change/', {'quantity': '9'}).status_code == 403
    assert client.get(f'{url}add/').status_code == 403
    assert state() == before


def test_lending_what_is_unserviceable_is_refused_until_repaired(world):
    record = mark(world, 10)
    before = state()
    with pytest.raises(tool_loans.InsufficientAvailableStock):
        lend(world, (world.grinder, 1))
    assert state() == before
    assert resolve(world.central_keeper, record, 'repair', 10).status_code == 200
    lend(world, (world.grinder, 10))
    assert_invariants()
