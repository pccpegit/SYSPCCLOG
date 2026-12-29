"""
SYSPCC-045: each warehouse keeper sees and operates only its warehouse.

The expected scope of every user is written here as a table, independent of
``services/access.py``.
"""
from decimal import Decimal
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command

from apps.core.enums import RoleChoices
from apps.core.models import Project, UserRole
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
)
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user
from .qa_support import snapshot_database

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
STORES = ['central', 'obra1', 'obra2', 'legacy', 'office']
QUANTITY = {'central': 10, 'obra1': 20, 'obra2': 30, 'legacy': 40, 'office': 50}

# user -> stores it reads and operates
SCOPE = {
    'chief': STORES,
    'coordinator': STORES,
    'supervisor': STORES,
    'central_keeper': ['central'],
    'keeper_p1': ['obra1'],
    'keeper_two': ['obra1', 'obra2'],
    'keeper_unassigned': [],
}


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def projects(db):
    return (
        Project.objects.create(code='PRY-A', name='Proyecto A'),
        Project.objects.create(code='PRY-B', name='Proyecto B'),
    )


@pytest.fixture
def users(projects):
    p1, p2 = projects
    keeper_two = make_user('keeper_two', RoleChoices.SITE_WAREHOUSE, project=p1)
    UserRole.objects.create(user=keeper_two, role=RoleChoices.SITE_WAREHOUSE, project=p2)
    return {
        'chief': make_user('chief', RoleChoices.LOGISTICS_CHIEF),
        'coordinator': make_user('coordinator', RoleChoices.LOGISTICS_COORDINATOR),
        'supervisor': make_user('supervisor', RoleChoices.LOGISTICS_SUPERVISOR),
        'central_keeper': make_user('central_keeper', RoleChoices.CENTRAL_WAREHOUSE),
        'keeper_p1': make_user('keeper_p1', RoleChoices.SITE_WAREHOUSE, project=p1),
        'keeper_two': keeper_two,
        'keeper_unassigned': make_user('keeper_unassigned', RoleChoices.SITE_WAREHOUSE),
    }


@pytest.fixture
def item(db):
    return Inventory.objects.create(
        product_code='MAT-001', description='CEMENTO', unit='KG', min_stock=Decimal('100'),
    )


@pytest.fixture
def stores(projects, item, users):
    """The five warehouses, each with one entry (vale + movement) and its stock."""
    p1, p2 = projects
    made = {
        'central': resolve_legacy_warehouse('CENTRAL'),
        'obra1': resolve_legacy_warehouse('SITE', p1),
        'obra2': resolve_legacy_warehouse('SITE', p2),
        'legacy': resolve_legacy_warehouse('SITE'),
        'office': resolve_legacy_warehouse('OFFICE'),
    }
    for name, store in made.items():
        movements_svc.register_entry_batch(
            items_data=[{'inventory_id': item.pk, 'quantity': QUANTITY[name]}],
            warehouse=store, project_id=None, source_type='PURCHASE', supplier_name='', invoice_number='',
            notes='', registered_by=users['chief'],
        )
    return made


def group_of(store):
    return MovementGroup.objects.get(warehouse_obj=store, movement_type='ENTRY')


def stock_of(store, item):
    row = InventoryStock.objects.filter(inventory=item, warehouse=store).first()
    return row.quantity if row else Decimal('0')


def code_of(response):
    return response.json().get('code')


# ---------------------------------------------------------------------------
# Matrix: user x warehouse x read / write
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('name', SCOPE)
def test_scope_endpoint_lists_exactly_the_stores_of_the_user(name, users, stores):
    body = client_for(users[name]).get(API + 'scope/').json()
    ids = [w['id'] for w in body['warehouses']]
    assert sorted(ids) == sorted(stores[s].pk for s in SCOPE[name])
    logistics = name in ('chief', 'coordinator', 'supervisor')
    assert body['can_view_all'] is logistics
    assert body['can_manage_warehouses'] is (name == 'chief')
    if 'central' in SCOPE[name]:
        assert ids[0] == body['default_warehouse_id'] == stores['central'].pk
    else:
        assert body['default_warehouse_id'] == (ids[0] if ids else None)


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', SCOPE)
def test_reads_of_a_store(name, store, users, stores, item):
    client = client_for(users[name])
    allowed = store in SCOPE[name]
    pk = stores[store].pk
    for url in (
        f'movements/?warehouse={pk}', f'inventory/?warehouse={pk}', f'inventory/{item.pk}/kardex/?warehouse={pk}',
        f'inventory/summary/?warehouse={pk}', f'inventory/movement-summary/?warehouse={pk}',
        f'inventory/export/?warehouse={pk}', f'movements/export/?warehouse={pk}',
        f'inventory/movement-summary/export/?warehouse={pk}', f'inventory/{item.pk}/recent-movements/?warehouse={pk}',
    ):
        response = client.get(API + url)
        assert response.status_code == (200 if allowed else 403), (url, response.status_code)
        if not allowed:
            assert code_of(response) == 'WAREHOUSE_FORBIDDEN', url
    if allowed:
        row = client.get(f'{API}inventory/?warehouse={pk}').json()['results'][0]
        assert row['scope_stock'] == f'{QUANTITY[store]}.000'
        assert [s['warehouse']['id'] for s in row['stocks']] == [pk]
        listed = client.get(f'{API}movements/?warehouse={pk}').json()['results']
        assert [m['warehouse']['id'] for m in listed] == [pk]
        assert listed[0]['warehouse_code'] == {'central': 'CENTRAL', 'office': 'OFFICE'}.get(store, 'SITE')


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', SCOPE)
def test_objects_of_another_store_are_404(name, store, users, stores):
    """IDOR by object id: movement, vale, PDF, warehouse."""
    client = client_for(users[name])
    group = group_of(stores[store])
    movement = group.movements.get()
    expected = 200 if store in SCOPE[name] else 404
    for url in (
        f'movements/{movement.pk}/', f'movements/{movement.pk}/voucher/', f'movements/{movement.pk}/pdf/',
        f'movements/groups/{group.pk}/voucher/', f'movements/groups/{group.pk}/pdf/',
        f'warehouses/{stores[store].pk}/',
    ):
        assert client.get(API + url).status_code == expected, url


@pytest.mark.parametrize('name', SCOPE)
def test_reads_without_a_warehouse_never_add_foreign_stock(name, users, stores, item):
    client = client_for(users[name])
    total = sum(QUANTITY[s] for s in SCOPE[name])
    assert client.get(API + 'inventory/').json()['results'][0]['scope_stock'] == f'{total}.000'
    assert client.get(API + 'inventory/summary/').json()['total_units'] == total
    assert client.get(API + 'movements/').json()['count'] == len(SCOPE[name])
    assert client.get(API + 'warehouses/').json()['count'] == len(SCOPE[name])
    kardex = client.get(f'{API}inventory/{item.pk}/kardex/').json()
    assert kardex['closing_stock'] == total
    totals = client.get(API + 'inventory/movement-summary/').json()['meta']['totals']
    assert (totals['closing'], totals['current']) == (total, total)


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', SCOPE)
def test_writes_to_a_store(name, store, users, stores, item):
    client = client_for(users[name])
    target = stores[store]
    allowed = store in SCOPE[name]
    body = {'items': [{'inventory': item.pk, 'quantity': 1}], 'warehouse': target.pk}
    before = snapshot_database()
    entry = client.post(API + 'movements/batch-entry/', {**body, 'source_type': 'PURCHASE'}, format='json')
    exit_ = client.post(
        API + 'movements/batch-exit/',
        {**body, 'destination_type': 'PROJECT', 'destination_detail': 'Frente 1'}, format='json',
    )
    if allowed:
        assert (entry.status_code, exit_.status_code) == (201, 201), (entry.content, exit_.content)
        assert entry.json()['warehouse']['id'] == exit_.json()['warehouse']['id'] == target.pk
        assert stock_of(target, item) == QUANTITY[store]
    else:
        assert (entry.status_code, exit_.status_code) == (403, 403)
        assert code_of(entry) == code_of(exit_) == 'WAREHOUSE_FORBIDDEN'
        assert snapshot_database() == before


@pytest.mark.parametrize('name', ['keeper_p1', 'central_keeper', 'keeper_two'])
def test_epp_delivery_only_from_the_own_store(name, users, stores, item):
    client = client_for(users[name])
    for store in STORES:
        response = client.post(API + 'movements/epp-delivery/', {
            'warehouse': stores[store].pk, 'movement_date': '2026-01-15', 'recipient': {'name': 'Persona Prueba'},
            'items': [{'inventory': item.pk, 'quantity': 1}],
        }, format='json')
        assert response.status_code == (201 if store in SCOPE[name] else 403), (store, response.content)


def test_logistics_operates_every_store_but_hands_nothing_to_people(users, stores, item):
    client = client_for(users['chief'])
    response = client.post(API + 'movements/batch-exit/', {
        'items': [{'inventory': item.pk, 'quantity': 1}], 'warehouse': stores['obra1'].pk,
        'destination_type': 'EMPLOYEE', 'destination_detail': 'Persona Prueba',
    }, format='json')
    assert response.status_code == 403


def test_a_logistics_keeper_of_one_project_does_not_hand_out_from_another(users, stores, item, projects):
    user = users['keeper_p1']
    UserRole.objects.create(user=user, role=RoleChoices.LOGISTICS_COORDINATOR)
    body = {
        'items': [{'inventory': item.pk, 'quantity': 1}], 'destination_type': 'EMPLOYEE',
        'destination_detail': 'Persona Prueba',
    }
    client = client_for(user)
    url = API + 'movements/batch-exit/'
    assert client.post(url, {**body, 'warehouse': stores['obra2'].pk}, format='json').status_code == 403
    assert client.post(url, {**body, 'warehouse': stores['obra1'].pk}, format='json').status_code == 201


def test_a_superuser_without_role_has_no_bypass(superuser, stores, item):
    client = client_for(superuser)
    for url in ('scope/', 'warehouses/', 'warehouses/available-projects/', 'inventory/', 'movements/',
                f'movements/?warehouse={stores["central"].pk}'):
        assert client.get(API + url).status_code == 403, url
    assert client.post(API + 'warehouses/', {'project': 1}, format='json').status_code == 403


# ---------------------------------------------------------------------------
# The warehouse of a write: inherit, require, legacy codes, errors
# ---------------------------------------------------------------------------

def entry(client, item, **extra):
    return client.post(API + 'movements/batch-entry/', {
        'items': [{'inventory': item.pk, 'quantity': 1}], 'source_type': 'PURCHASE', **extra,
    }, format='json')


@pytest.mark.parametrize('name,store', [('keeper_p1', 'obra1'), ('central_keeper', 'central')])
def test_the_only_operable_store_is_inherited(name, store, users, stores, item):
    response = entry(client_for(users[name]), item)
    assert response.status_code == 201, response.content
    assert response.json()['warehouse']['id'] == stores[store].pk


@pytest.mark.parametrize('name,extra,status,code', [
    ('keeper_two', {}, 400, 'WAREHOUSE_REQUIRED'),
    ('keeper_two', {'warehouse': 'SITE'}, 400, 'WAREHOUSE_REQUIRED'),
    ('chief', {}, 400, 'WAREHOUSE_REQUIRED'),
    ('keeper_unassigned', {}, 403, 'WAREHOUSE_FORBIDDEN'),
    ('keeper_unassigned', {'warehouse': 'SITE'}, 403, 'WAREHOUSE_FORBIDDEN'),
    ('keeper_unassigned', {'warehouse': 'CENTRAL'}, 403, 'WAREHOUSE_FORBIDDEN'),
    ('keeper_p1', {'warehouse': 'CENTRAL'}, 403, 'WAREHOUSE_FORBIDDEN'),
    ('central_keeper', {'warehouse': 'SITE'}, 403, 'WAREHOUSE_FORBIDDEN'),
    ('chief', {'warehouse': 999999}, 404, 'WAREHOUSE_NOT_FOUND'),
    ('chief', {'warehouse': '9' * 30}, 404, 'WAREHOUSE_NOT_FOUND'),
    ('chief', {'warehouse': 'NOPE'}, 404, 'WAREHOUSE_NOT_FOUND'),
])
def test_error_codes_of_the_warehouse_of_a_write(name, extra, status, code, users, stores, item):
    before = snapshot_database()
    response = entry(client_for(users[name]), item, **extra)
    assert (response.status_code, code_of(response)) == (status, code), response.content
    assert response.json()['error'] is True
    assert snapshot_database() == before


def test_the_legacy_site_code_means_the_only_project_store_and_forces_its_project(users, stores, item, projects):
    before = Warehouse.objects.count()
    other = Project.objects.create(code='PRY-SIN', name='Sin almacén')
    response = entry(client_for(users['keeper_p1']), item, warehouse='SITE', project=other.pk)
    assert response.status_code == 201, response.content
    assert response.json()['warehouse']['id'] == stores['obra1'].pk
    assert response.json()['project'] == projects[0].pk
    assert Warehouse.objects.count() == before          # a project never creates a warehouse


def test_inactive_store_rejects_writes_and_still_reads(users, stores, item):
    Warehouse.objects.filter(pk=stores['obra1'].pk).update(is_active=False)
    client = client_for(users['keeper_p1'])
    for extra in ({}, {'warehouse': stores['obra1'].pk}, {'warehouse': 'SITE'}):
        response = entry(client, item, **extra)
        assert (response.status_code, code_of(response)) == (400, 'WAREHOUSE_INACTIVE'), extra
    assert client.get(API + 'movements/').json()['count'] == 1
    assert client.get(API + 'scope/').json()['warehouses'][0]['can_operate'] is False


def test_floor_transfer_only_in_the_central(users, stores, item):
    body = {
        'items': [{'inventory': item.pk, 'quantity': 1}], 'destination_type': 'TRANSFER_OUT',
        'destination_detail': 'Piso 1',
    }
    response = client_for(users['keeper_p1']).post(API + 'movements/batch-exit/', body, format='json')
    assert (response.status_code, code_of(response)) == (400, 'FLOOR_TRANSFER_CENTRAL_ONLY')
    assert client_for(users['central_keeper']).post(API + 'movements/batch-exit/', body, format='json').status_code == 201


def test_services_check_the_user_again(users, stores, item):
    from apps.warehouse.services.access import WarehouseForbidden

    keeper = users['keeper_p1']
    for call in (
        lambda: movements_svc.register_entry_batch(
            [{'inventory_id': item.pk, 'quantity': 1}], stores['obra2'], None, 'PURCHASE', '', '', '', keeper),
        lambda: movements_svc.register_exit_batch(
            [{'inventory_id': item.pk, 'quantity': 1}], stores['central'], None, 'PROJECT', 'x', None, None,
            '', keeper),
        lambda: movements_svc.register_adjustment(item, 1, stores['obra2'], None, '', keeper),
    ):
        with pytest.raises(WarehouseForbidden):
            call()


def test_duplicate_vale_is_checked_per_store(users, stores, item):
    client = client_for(users['chief'])
    body = {
        'items': [{'inventory': item.pk, 'quantity': 1}], 'destination_type': 'PROJECT',
        'destination_detail': 'Frente', 'voucher_number': '77',
    }
    url = API + 'movements/batch-exit/'
    assert client.post(url, {**body, 'warehouse': stores['obra1'].pk}, format='json').status_code == 201
    assert client.post(url, {**body, 'warehouse': stores['obra2'].pk}, format='json').status_code == 201
    repeated = client.post(url, {**body, 'warehouse': stores['obra2'].pk}, format='json')
    assert (repeated.status_code, repeated.json()['code']) == (409, 'voucher_number_exists')


# ---------------------------------------------------------------------------
# Central only
# ---------------------------------------------------------------------------

def test_minimum_stock_is_a_central_alert(users, stores, item):
    chief = client_for(users['chief'])
    alert = chief.get(API + 'inventory/alerts/').json()
    assert [a['current_stock'] for a in alert] == [QUANTITY['central']]   # 150 units overall, 10 in Central
    response = chief.get(f'{API}inventory/alerts/?warehouse={stores["obra1"].pk}')
    assert (response.status_code, code_of(response)) == (400, 'CENTRAL_ONLY')
    keeper = client_for(users['keeper_p1'])
    assert keeper.get(API + 'inventory/alerts/').json() == []
    assert keeper.get(API + 'inventory/summary/').json()['low_stock_count'] == 0
    assert keeper.get(API + 'inventory/?low_stock=true').json()['count'] == 0
    assert chief.get(API + 'inventory/?low_stock=true').json()['count'] == 1


def test_deliverable_and_import_reject_other_stores(users, stores):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client = client_for(users['chief'])
    response = client.get(f'{API}pending-requests/deliverable/?warehouse={stores["obra1"].pk}')
    assert (response.status_code, code_of(response)) == (400, 'CENTRAL_ONLY')
    upload = SimpleUploadedFile('libro.xlsx', b'x')
    response = client.post(API + 'imports/', {'file': upload, 'warehouse': stores['obra1'].pk}, format='multipart')
    assert (response.status_code, code_of(response)) == (400, 'CENTRAL_ONLY')


def test_check_stock_hides_the_figures_outside_the_scope(users, stores, projects):
    url = f'{API}inventory/check-stock/?descriptions=CEMENTO&project_id='
    p1, p2 = projects
    own = client_for(users['keeper_p1']).get(url + str(p1.pk)).json()[0]
    assert (own['stock_central'], own['stock_obra']) == (None, QUANTITY['obra1'])
    foreign = client_for(users['keeper_p1']).get(url + str(p2.pk)).json()[0]
    assert (foreign['stock_central'], foreign['stock_obra']) == (None, None)
    everything = client_for(users['chief']).get(url + str(p2.pk)).json()[0]
    assert (everything['stock_central'], everything['stock_obra']) == (QUANTITY['central'], QUANTITY['obra2'])


def test_link_personal_only_touches_the_own_scope(users, stores, item, make_personal):
    for store in ('central', 'obra1'):
        movements_svc.register_exit_batch(
            [{'inventory_id': item.pk, 'quantity': 1}], stores[store], None, 'PROJECT', 'Juan Perez Prueba',
            None, None, '', users['chief'],
        )
    response = client_for(users['central_keeper']).post(
        API + 'movements/link-personal/',
        {'destination_key': 'Juan Perez Prueba', 'personal': make_personal().pk}, format='json',
    )
    assert response.status_code == 200 and response.json()['linked_movements'] == 1
    assert InventoryMovement.objects.get(warehouse_obj=stores['obra1'], movement_type='EXIT').destination_personal is None


# ---------------------------------------------------------------------------
# Administration of warehouses
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('name', [n for n in SCOPE if n != 'chief'])
def test_only_the_logistics_chief_administers(name, users, stores):
    client = client_for(users[name])
    assert client.post(API + 'warehouses/', {'project': 1}, format='json').status_code == 403
    assert client.patch(f'{API}warehouses/{stores["obra1"].pk}/', {'name': 'X'}, format='json').status_code == 403
    assert client.get(API + 'warehouses/available-projects/').status_code == 403


def test_create_a_project_warehouse(users, stores):
    project = Project.objects.create(code='PRY-C', name='Proyecto C')
    Project.objects.create(code='PRY-OFF', name='Inactivo', is_active=False)
    client = client_for(users['chief'])
    assert client.get(API + 'warehouses/available-projects/').json() == [
        {'id': project.pk, 'code': 'PRY-C', 'name': 'Proyecto C'},
    ]
    response = client.post(API + 'warehouses/', {'project': project.pk}, format='json')
    assert response.status_code == 201, response.content
    body = response.json()
    assert body['code'] == 'OBRA-PRY-C' and body['name'] == 'Almacén de Obra – Proyecto C'
    assert body['kind'] == 'PROJECT' and body['items_with_stock'] == 0 and body['can_operate'] is True
    assert body['project'] == {'id': project.pk, 'code': 'PRY-C', 'name': 'Proyecto C'} and body['created_at']
    again = client.post(API + 'warehouses/', {'project': project.pk, 'name': 'Otro'}, format='json')
    assert (again.status_code, code_of(again)) == (409, 'WAREHOUSE_PROJECT_EXISTS')
    assert client.post(API + 'warehouses/', {}, format='json').status_code == 400
    assert client.post(API + 'warehouses/', {'project': 999999}, format='json').status_code == 400


def test_rename_and_deactivate(users, stores, item):
    client = client_for(users['chief'])
    url = f'{API}warehouses/{stores["obra1"].pk}/'
    assert client.patch(url, {'name': 'Obra Norte'}, format='json').json()['name'] == 'Obra Norte'
    assert client.patch(url, {'name': '  '}, format='json').status_code == 400
    response = client.patch(url, {'is_active': False}, format='json')
    assert (response.status_code, code_of(response)) == (409, 'WAREHOUSE_HAS_STOCK')
    InventoryStock.objects.filter(warehouse=stores['obra1']).update(quantity=0)
    body = client.patch(url, {'is_active': False}, format='json').json()
    assert (body['is_active'], body['can_operate']) == (False, False)
    assert client.patch(url, {'is_active': True}, format='json').json()['is_active'] is True
    central = client.patch(f'{API}warehouses/{stores["central"].pk}/', {'is_active': False}, format='json')
    assert (central.status_code, code_of(central)) == (409, 'WAREHOUSE_PROTECTED')
    assert client.patch(f'{API}warehouses/999999/', {'name': 'x'}, format='json').status_code == 404
    assert client.put(url, {'name': 'x'}, format='json').status_code == 405


def test_stock_of_a_row_without_foreign_key_blocks_the_deactivation(users, stores, item):
    InventoryStock.objects.filter(warehouse=stores['obra1']).delete()
    InventoryStock.objects.create(
        inventory=item, warehouse_type='SITE', project=stores['obra1'].project, quantity=5,
    )
    response = client_for(users['chief']).patch(
        f'{API}warehouses/{stores["obra1"].pk}/', {'is_active': False}, format='json',
    )
    assert code_of(response) == 'WAREHOUSE_HAS_STOCK'


# ---------------------------------------------------------------------------
# assign_legacy_site_warehouse
# ---------------------------------------------------------------------------

def assign(*args):
    out = StringIO()
    call_command('assign_legacy_site_warehouse', *args, stdout=out)
    return out.getvalue()


def test_assign_legacy_dry_run_changes_nothing(stores, item):
    before = snapshot_database()
    assert 'SIMULACIÓN' in assign('--project', 'PRY-A', '--dry-run')
    assert snapshot_database() == before
    assert stock_of(stores['legacy'], item) == QUANTITY['legacy']


def test_assign_legacy_moves_stock_and_history_once(stores, item, projects, users, app_logs):
    other = Inventory.objects.create(product_code='MAT-002', description='ARENA', unit='KG')
    InventoryStock.objects.create(inventory=other, warehouse_type='SITE', quantity=7)     # no FK yet
    counts = (InventoryMovement.objects.count(), MovementGroup.objects.count())
    legacy_group = group_of(stores['legacy'])

    assert 'Asignado' in assign('--project', 'PRY-A')

    target = stores['obra1']
    assert stock_of(target, item) == QUANTITY['obra1'] + QUANTITY['legacy']
    assert stock_of(target, other) == 7
    assert not InventoryStock.objects.filter(warehouse=stores['legacy']).exists()
    assert (InventoryMovement.objects.count(), MovementGroup.objects.count()) == counts
    legacy_group.refresh_from_db()
    assert (legacy_group.warehouse_obj, legacy_group.project) == (target, projects[0])
    assert legacy_group.movements.get().warehouse_obj == target
    assert any('warehouse.assign_legacy.stock_merged' in r.getMessage() for r in app_logs.records)
    kardex = client_for(users['keeper_p1']).get(f'{API}inventory/{item.pk}/kardex/').json()
    assert kardex['closing_stock'] == QUANTITY['obra1'] + QUANTITY['legacy']

    assert 'No hay nada que asignar' in assign('--project', 'PRY-A')
    call_command('sync_warehouse_fk', stdout=StringIO())
    assert stock_of(target, item) == QUANTITY['obra1'] + QUANTITY['legacy']


def test_assign_legacy_needs_an_existing_warehouse(stores):
    Project.objects.create(code='PRY-SIN', name='Sin almacén')
    for code in ('PRY-SIN', 'NOPE'):
        with pytest.raises(CommandError):
            assign('--project', code)


# ---------------------------------------------------------------------------
# Demo data
# ---------------------------------------------------------------------------

def test_seed_demo_leaves_the_site_keeper_with_its_warehouse_and_stock(db, settings):
    settings.DEBUG = True           # the seed refuses to run otherwise
    for _ in range(2):
        call_command('seed_demo', stdout=StringIO())
    role = UserRole.objects.get(user__username='psalas', role=RoleChoices.SITE_WAREHOUSE)
    assert role.project.code == 'PROY-2026-001'
    store = Warehouse.objects.get(project=role.project, kind='PROJECT')
    assert InventoryStock.objects.filter(warehouse=store, quantity__gt=0).exists()
