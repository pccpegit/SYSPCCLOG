"""API of the unserviceable items (SYSPCC-054). All data is synthetic."""
import json
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.core.enums import RoleChoices
from apps.core.models import User, UserRole
from apps.warehouse.models import InventoryMovement, InventoryStock, ToolOutOfService
from apps.warehouse.services import tool_loans
from apps.warehouse.throttling import WarehouseLoanThrottle

from .conftest import client_for, make_user
from .tool_loan_world import D, assert_invariants, figures, give_back, lend, loan_world, snapshot
from .transfer_world import BASE, load

pytestmark = pytest.mark.django_db

OOS = f'{BASE}out-of-service/'
SECRETS = ('90000001', '90000002', 'FK-7001')
KEYS = {
    'id', 'loan_id', 'warehouse', 'inventory', 'quantity', 'reason', 'reason_display', 'note',
    'reported_on', 'reported_by', 'source', 'worker', 'status', 'resolution',
    'resolution_display', 'resolved_on', 'resolved_by', 'resolution_note', 'adjustment',
    'can_repair', 'can_write_off',
}
LOGISTICS = {'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'}
WRITERS_OFF = {'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'}


@pytest.fixture
def world():
    return loan_world()


def today():
    return tool_loans.today()


def body(world, quantity=1, item=None, **extra):
    data = {
        'warehouse': world.central.pk, 'inventory_id': (item or world.grinder).pk,
        'quantity': str(quantity), 'reason': 'DAMAGED', 'note': 'Carbones quemados', **extra,
    }
    return {key: value for key, value in data.items() if value is not None}


def post(user, url, data):
    return client_for(user).post(url, data, format='json')


def get(user, url=OOS, **params):
    response = client_for(user).get(url, params)
    assert response.status_code == 200, response.content
    assert response['Cache-Control'] == 'no-store'
    return response.json()


def mark(world, quantity=1, *, user=None, **extra):
    response = post(user or world.central_keeper, OOS, body(world, quantity, **extra))
    assert response.status_code == 201, response.content
    return response.json()


def resolve(user, record, action, quantity=None, note='Revisado en taller'):
    data = {'note': note} if quantity is None else {'note': note, 'quantity': str(quantity)}
    return post(user, f'{OOS}{record["id"]}/{action}/', data)


def assert_error(response, status, code):
    assert response.status_code == status, response.content
    data = response.json()
    assert (data['code'], data['status_code'], data['error']) == (code, status, True), data
    return data


def assert_field_error(response, field):
    assert response.status_code == 400, response.content
    assert field in response.json()['detail'], response.content


class TestShapeAndFlows:
    def test_from_the_shelf(self, world, app_logs):
        record = mark(world, 3)
        assert set(record) == KEYS
        assert record == {
            **record,
            'loan_id': None, 'worker': None, 'source': 'SHELF', 'status': 'open',
            'quantity': '3.000', 'reason': 'DAMAGED', 'reason_display': 'Dañado',
            'note': 'Carbones quemados', 'reported_on': today().isoformat(),
            'reported_by': {'id': world.central_keeper.pk, 'full_name': 'T_Central Prueba'},
            'resolution': '', 'resolution_display': '', 'resolved_on': None, 'resolved_by': None,
            'resolution_note': '', 'adjustment': None, 'can_repair': True, 'can_write_off': False,
        }
        assert record['inventory']['product_code'] == 'TL-001'
        assert record['warehouse']['id'] == world.central.pk
        assert figures(world.central, world.grinder) == (D(10), 0, D(3))
        assert get(world.central_keeper, f'{OOS}{record["id"]}/') == record
        assert get(world.chief, f'{OOS}{record["id"]}/') == {**record, 'can_write_off': True}
        assert 'Carbones' not in app_logs.dump()

    def test_from_a_return_keeps_the_previous_keys(self, world):
        loan = lend(world, (world.grinder, 2)).loans[0]
        response = post(world.central_keeper, f'{BASE}tool-loans/return/', {'items': [
            {'loan_id': loan.pk, 'quantity': '1', 'condition': 'LOST', 'note': 'Se extravió'},
        ]})
        assert response.status_code == 200, response.content
        returned = response.json()['out_of_service'][0]
        assert set(returned) == KEYS
        assert {k: returned[k] for k in ('loan_id', 'quantity', 'reason', 'reason_display', 'note')} == {
            'loan_id': loan.pk, 'quantity': '1.000', 'reason': 'LOST', 'reason_display': 'Perdido',
            'note': 'Se extravió',
        }
        assert returned['source'] == 'RETURN'
        assert returned['worker'] == {'name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador'}
        assert get(world.central_keeper)['results'] == [returned]
        text = json.dumps(returned)
        assert not any(secret in text for secret in SECRETS)

    @pytest.mark.parametrize('action, state', [
        ('repair', 'repaired'), ('write-off', 'written_off'),
    ])
    def test_a_resolved_record_of_a_return(self, world, action, state):
        loan = lend(world, (world.grinder, 1)).loans[0]
        give_back(world, (loan, 1, 'DAMAGED', 'Golpeado'))
        record = get(world.chief)['results'][0]
        response = resolve(world.chief, record, action, 1)
        assert response.status_code == 200, response.content
        resolved = response.json()['resolved']
        assert set(resolved) == KEYS
        assert (resolved['source'], resolved['loan_id'], resolved['status']) == ('RETURN', loan.pk, state)
        assert resolved['worker'] == {'name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador'}
        assert bool(resolved['adjustment']) is (state == 'written_off')
        assert get(world.chief, status='resolved')['results'] == [resolved]

    @pytest.mark.parametrize('reason, action, label', [
        ('LOST', 'repair', 'Recuperado'), ('DAMAGED', 'repair', 'Reparado'),
        ('LOST', 'write-off', 'Dado de baja'), ('DAMAGED', 'write-off', 'Dado de baja'),
    ])
    def test_the_label_of_the_resolution(self, world, reason, action, label):
        record = mark(world, 1, reason=reason)
        resolved = resolve(world.chief, record, action, 1).json()['resolved']
        assert resolved['resolution_display'] == label
        assert resolved['resolution'] == ('REPAIRED' if action == 'repair' else 'WRITTEN_OFF')
        assert get(world.chief, f'{OOS}{record["id"]}/')['resolution_display'] == label

    def test_repair_part_then_the_rest(self, world):
        record = mark(world, 3)
        data = resolve(world.central_keeper, record, 'repair', 1).json()
        resolved, remaining = data['resolved'], data['remaining']
        assert set(resolved) == set(remaining) == KEYS
        assert (resolved['status'], resolved['resolution'], resolved['resolution_display']) == (
            'repaired', 'REPAIRED', 'Reparado')
        assert resolved['quantity'] == '1.000' and resolved['adjustment'] is None
        assert resolved['resolved_by']['id'] == world.central_keeper.pk
        assert resolved['resolved_on'] == today().isoformat()
        assert resolved['resolution_note'] == 'Revisado en taller'
        assert (resolved['can_repair'], resolved['can_write_off']) == (False, False)
        assert (remaining['id'], remaining['quantity'], remaining['status']) == (
            record['id'], '2.000', 'open')
        rest = resolve(world.central_keeper, record, 'repair').json()
        assert rest['remaining'] is None and rest['resolved']['id'] == record['id']
        assert figures(world.central, world.grinder) == (D(10), 0, 0)
        assert_invariants()

    def test_write_off_shows_in_the_kardex(self, world):
        record = mark(world, 2)
        response = resolve(world.chief, record, 'write-off', 2, note='Sin arreglo')
        assert response.status_code == 200, response.content
        resolved = response.json()['resolved']
        movement = InventoryMovement.objects.get(movement_type='ADJUSTMENT')
        assert resolved['adjustment'] == {
            'id': movement.pk, 'movement_number': movement.movement_number}
        assert (resolved['status'], resolved['resolution'], resolved['resolution_display']) == (
            'written_off', 'WRITTEN_OFF', 'Dado de baja')
        assert figures(world.central, world.grinder) == (D(8), 0, 0)
        recent = get_plain(world.chief, f'{BASE}inventory/{world.grinder.pk}/recent-movements/')
        assert recent[0]['movement_number'] == movement.movement_number
        assert_invariants()


def get_plain(user, url):
    response = client_for(user).get(url)
    assert response.status_code == 200, response.content
    return response.json()


class TestList:
    def test_filters_order_and_pagination(self, world):
        old = mark(world, 1, reported_on=(today() - timedelta(days=3)).isoformat(),
                   note='Disco roto')
        drill = mark(world, 1, item=world.drill, reason='LOST', note='No aparece')
        done = mark(world, 2)
        assert resolve(world.central_keeper, done, 'repair').status_code == 200
        gone = mark(world, 3)
        assert resolve(world.chief, gone, 'write-off').status_code == 200
        user = world.central_keeper

        def ids(**params):
            return [row['id'] for row in get(user, **params)['results']]

        assert ids() == ids(status='open') == [drill['id'], old['id']]
        assert ids(status='resolved') == [gone['id'], done['id']]
        assert ids(status='all') == [gone['id'], done['id'], drill['id'], old['id']]
        assert ids(status='resolved', resolution='REPAIRED') == [done['id']]
        assert ids(status='resolved', resolution='WRITTEN_OFF') == [gone['id']]
        assert ids(reason='LOST') == [drill['id']]
        assert ids(inventory=world.drill.pk) == [drill['id']]
        assert ids(search='disco') == [old['id']]
        assert ids(search='zz-991') == [drill['id']]
        page = get(user, status='all', page_size=3, page=2)
        assert (page['count'], [r['id'] for r in page['results']]) == (4, [old['id']])
        assert client_for(user).get(OOS, {'page': 9}).status_code == 404

    @pytest.mark.parametrize('params, field', [
        ({'status': 'x'}, 'status'), ({'reason': 'x'}, 'reason'),
        ({'resolution': 'x'}, 'resolution'), ({'inventory': '-1'}, 'inventory'),
        ({'inventory': '9' * 40}, 'inventory'), ({'search': 'a\x00'}, 'search'),
    ])
    def test_a_bad_filter_is_a_400(self, world, params, field):
        assert_field_error(client_for(world.chief).get(OOS, params), field)

    def test_the_queries_do_not_grow_with_the_rows(self, world):
        InventoryStock.objects.filter(inventory=world.grinder).update(quantity=500)
        client = client_for(world.chief)

        def add(number):
            loan = lend(world, (world.grinder, 1), worker_name=f'Obrero {number}').loans[0]
            give_back(world, (loan, 1, 'DAMAGED', f'nota {number}'))
            shelf = mark(world, 1, note=f'estante {number}', reason='LOST',
                         reported_on=(today() - timedelta(days=number)).isoformat())
            assert resolve(world.chief, shelf, 'write-off', 1).status_code == 200

        def measure():
            with CaptureQueriesContext(connection) as captured:
                response = client.get(OOS, {'status': 'all', 'page_size': 100})
            assert response.status_code == 200, response.content
            return len(captured)

        add(0)
        one = measure()
        for number in range(1, 5):
            add(number)
        assert measure() == one <= 12


class TestErrors:
    @pytest.mark.parametrize('extra, field', [
        ({'quantity': '0'}, 'quantity'), ({'quantity': '-1'}, 'quantity'),
        ({'quantity': 'abc'}, 'quantity'), ({'quantity': '1.0001'}, 'quantity'),
        ({'quantity': '9' * 30}, 'quantity'), ({'inventory_id': 10 ** 30}, 'inventory_id'),
        ({'inventory_id': 'x'}, 'inventory_id'), ({'reason': 'x'}, 'reason'),
        ({'note': 'x' * 301}, 'note'), ({'note': 'a\x00'}, 'note'),
        ({'reported_on': '2999-01-01'}, 'reported_on'), ({'reported_on': 'ayer'}, 'reported_on'),
    ])
    def test_field_errors_of_mark(self, world, extra, field):
        before = snapshot()
        data = {**body(world), **extra}
        assert_field_error(post(world.central_keeper, OOS, data), field)
        assert snapshot() == before

    @pytest.mark.parametrize('payload', [[], 'x', {}, {'inventory_id': None}])
    def test_malformed_bodies_never_500(self, world, payload):
        record = mark(world)
        for url in (OOS, f'{OOS}{record["id"]}/repair/', f'{OOS}{record["id"]}/write-off/'):
            assert 400 <= post(world.chief, url, payload).status_code < 500, url

    @pytest.mark.parametrize('pk', ['abc', '-1', '9' * 40, '999999999'])
    def test_bad_ids_in_the_url_are_404(self, world, pk):
        client = client_for(world.chief)
        assert client.get(f'{OOS}{pk}/').status_code == 404
        for action in ('repair', 'write-off'):
            response = client.post(f'{OOS}{pk}/{action}/', {'note': 'x'}, format='json')
            assert response.status_code == 404

    def test_mark_codes(self, world, real_exit_guards):
        user = world.central_keeper
        assert_error(post(user, OOS, body(world, note='  ')), 400, 'OUT_OF_SERVICE_NOTE_REQUIRED')
        assert_error(post(user, OOS, body(world, '1.5')), 400, 'QUANTITY_MUST_BE_INTEGER')
        assert_error(post(user, OOS, body(world, inventory_id=999999)), 400, 'ITEM_NOT_FOUND')
        assert_error(post(user, OOS, body(world, 2, item=world.drill)), 409,
                     'SERIALIZED_ITEM_SINGLE_UNIT')
        data = assert_error(post(user, OOS, body(world, 11)), 400, 'INSUFFICIENT_AVAILABLE_STOCK')
        assert data['items'] == [{
            'inventory': world.grinder.pk, 'product_code': 'TL-001', 'quantity': '10.000',
            'loaned': '0.000', 'unserviceable': '0.000', 'available': '10.000',
            'requested': '11.000',
        }]
        mark(world, 2)
        assert_error(post(user, OOS, body(world, 2)), 409, 'DUPLICATE_OUT_OF_SERVICE')
        world.a.is_active = False
        world.a.save(update_fields=['is_active'])
        assert_error(post(world.keeper_a, OOS, body(world, warehouse=world.a.pk)), 400,
                     'WAREHOUSE_INACTIVE')
        assert_error(post(world.chief, OOS, body(world, warehouse=999999)), 404,
                     'WAREHOUSE_NOT_FOUND')
        assert_error(post(world.chief, OOS, body(world, warehouse='')), 400, 'WAREHOUSE_REQUIRED')

    def test_resolution_codes(self, world, real_exit_guards):
        record = mark(world, 4)
        for action, user in (('repair', world.central_keeper), ('write-off', world.chief)):
            assert_error(resolve(user, record, action, note=' '), 400,
                         'OUT_OF_SERVICE_NOTE_REQUIRED')
            assert_error(resolve(user, record, action, 5), 400, 'QUANTITY_EXCEEDS_RECORD')
            assert_error(resolve(user, record, action, '0.5'), 400, 'QUANTITY_MUST_BE_INTEGER')
            assert_field_error(resolve(user, record, action, 0), 'quantity')
            assert_field_error(resolve(user, record, action, 'x'), 'quantity')
            assert_field_error(resolve(user, record, action, note='x' * 301), 'note')
        assert resolve(world.central_keeper, record, 'repair', 1).status_code == 200
        before = snapshot()
        assert_error(resolve(world.central_keeper, record, 'repair', 1), 409,
                     'DUPLICATE_RESOLUTION')
        assert snapshot() == before
        assert resolve(world.chief, record, 'write-off', 3).status_code == 200
        for action, user in (('repair', world.central_keeper), ('write-off', world.supervisor)):
            assert_error(resolve(user, record, action, note='otra'), 409,
                         'OUT_OF_SERVICE_RESOLVED')

    def test_stock_mismatch_is_a_409(self, world):
        record = mark(world, 2)
        InventoryStock.objects.filter(warehouse=world.central, inventory=world.grinder).update(
            unserviceable_quantity=0)
        assert_error(resolve(world.central_keeper, record, 'repair', 2), 409,
                     'OUT_OF_SERVICE_STOCK_MISMATCH')

    def test_write_off_busy(self, world, monkeypatch):
        from django.db import IntegrityError

        def collide(**kwargs):
            raise IntegrityError('movement_number')

        record = mark(world)
        monkeypatch.setattr(tool_loans, '_write_off', collide)
        assert_error(resolve(world.chief, record, 'write-off', 1), 409, 'WRITE_OFF_BUSY')


class TestPermissions:
    @pytest.mark.parametrize('role', RoleChoices.values)
    def test_the_thirteen_roles(self, world, role):
        """Records of project A, reported by its keeper."""
        record = mark(world, 3, user=world.keeper_a, warehouse=world.a.pk)
        project = world.project_a if role == 'SITE_WAREHOUSE' else None
        user = make_user(f'm_{role.lower()}', role, project)
        client = client_for(user)
        sees = role in LOGISTICS or role == 'SITE_WAREHOUSE'
        keeper_or_logistics = sees or role == 'CENTRAL_WAREHOUSE'

        listing = client.get(OOS)
        assert listing.status_code == (200 if keeper_or_logistics else 403)
        if keeper_or_logistics:
            assert listing.json()['count'] == int(sees)
            if sees:
                row = listing.json()['results'][0]
                assert (row['can_repair'], row['can_write_off']) == (True, role in WRITERS_OFF)
        hidden = 404 if keeper_or_logistics else 403
        assert client.get(f'{OOS}{record["id"]}/').status_code == (200 if sees else hidden)

        marked = post(user, OOS, body(world, warehouse=world.a.pk, reason='LOST'))
        assert marked.status_code == (201 if sees else 403), marked.content

        written = resolve(user, record, 'write-off', 1)
        if role in WRITERS_OFF:
            assert written.status_code == 200, written.content
        elif sees:
            assert_error(written, 403, 'WRITE_OFF_FORBIDDEN')
        else:
            assert written.status_code == hidden

        repaired = resolve(user, record, 'repair', 1, note='otra nota')
        assert repaired.status_code == (200 if sees else hidden), repaired.content

    @pytest.mark.parametrize('who', ['superuser', 'nobody', 'anonymous'])
    def test_no_bypass(self, world, superuser, who):
        record = mark(world)
        client = APIClient()
        if who != 'anonymous':
            user = superuser if who == 'superuser' else User.objects.create_user(
                username='sin_rol', email='sin_rol@test.com', password='x-Clave-2026!')
            client.force_authenticate(user=user)
        expected = 401 if who == 'anonymous' else 403
        before = snapshot()
        for url in (OOS, f'{OOS}{record["id"]}/'):
            assert client.get(url).status_code == expected
        for url in (OOS, f'{OOS}{record["id"]}/repair/', f'{OOS}{record["id"]}/write-off/'):
            assert client.post(url, body(world), format='json').status_code == expected
        assert snapshot() == before

    def test_a_chief_cannot_write_off_their_own_report(self, world):
        record = mark(world, 2, user=world.chief)
        assert (record['can_repair'], record['can_write_off']) == (True, False)
        before = snapshot()
        assert_error(resolve(world.chief, record, 'write-off', 2), 403,
                     'WRITE_OFF_REQUIRES_OTHER_PERSON')
        assert snapshot() == before
        assert get(world.supervisor, f'{OOS}{record["id"]}/')['can_write_off'] is True

    def test_a_site_keeper_cannot_reach_other_warehouses(self, world):
        load(world, world.b, world.grinder, 2)
        records = [mark(world), mark(world, user=world.keeper_b, warehouse=world.b.pk)]
        before = snapshot()
        user = world.keeper_a
        assert get(user)['count'] == 0
        for record in records:
            assert_error(client_for(user).get(f'{OOS}{record["id"]}/'), 404,
                         'OUT_OF_SERVICE_NOT_FOUND')
            for action in ('repair', 'write-off'):
                assert_error(resolve(user, record, action, 1), 404, 'OUT_OF_SERVICE_NOT_FOUND')
        for warehouse in (world.central.pk, world.b.pk):
            assert_error(client_for(user).get(OOS, {'warehouse': warehouse}), 403,
                         'WAREHOUSE_FORBIDDEN')
            assert_error(post(user, OOS, body(world, warehouse=warehouse)), 403,
                         'WAREHOUSE_FORBIDDEN')
        assert snapshot() == before

    def test_logistics_who_only_sometimes_keeps_uses_their_user_id(self, world):
        UserRole.objects.create(user=world.central_keeper, role=RoleChoices.LOGISTICS_SUPERVISOR)
        record = mark(world, user=world.central_keeper)
        assert record['can_write_off'] is False
        assert record['reported_by']['id'] == world.central_keeper.pk


def test_the_writes_are_throttled(world, monkeypatch):
    monkeypatch.setattr(
        WarehouseLoanThrottle, 'THROTTLE_RATES',
        {**WarehouseLoanThrottle.THROTTLE_RATES, 'warehouse_loan': '2/min'},
    )
    record = mark(world, 3)
    assert resolve(world.central_keeper, record, 'repair', 1).status_code == 200
    assert resolve(world.central_keeper, record, 'repair', 2).status_code == 429
    assert client_for(world.central_keeper).get(OOS).status_code == 200
    assert ToolOutOfService.objects.filter(resolution='').count() == 1


def test_the_openapi_schema_lists_the_routes():
    from drf_spectacular.generators import SchemaGenerator

    paths = SchemaGenerator().get_schema(public=True)['paths']
    for path in ('', '{id}/', '{id}/repair/', '{id}/write-off/'):
        assert f'/api/v1/warehouse/out-of-service/{path}' in paths, path
