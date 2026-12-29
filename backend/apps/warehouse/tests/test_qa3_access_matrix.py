"""
SYSPCC-045 · QA: full access matrix, role x warehouse x operation.

The expected HTTP status and ``code`` of every cell are derived from the tables below (the API
contract), never from ``services/access.py``. Each test collects every mismatch of one
(user, warehouse) pair and reports them together.
"""
from decimal import Decimal
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import Project, UserRole
from apps.warehouse.models import Inventory, InventoryStock, MovementGroup, Warehouse
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services.access import WarehouseForbidden, WarehouseInactive
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
STORES = ['central', 'obra_a', 'obra_b', 'legacy', 'office', 'inactive']
QUANTITY = {'central': 10, 'obra_a': 20, 'obra_b': 30, 'legacy': 40, 'office': 50, 'inactive': 60}
CODES = {
    'central': 'CENTRAL', 'obra_a': 'OBRA-PRY-A', 'obra_b': 'OBRA-PRY-B', 'legacy': 'SITE',
    'office': 'OFFICE', 'inactive': 'OBRA-PRY-C',
}

LOGISTICS = ['coordinator', 'supervisor', 'chief']
# user -> warehouses it reads
ACCESS = {
    'coordinator': STORES,
    'supervisor': STORES,
    'chief': STORES,
    'central': ['central'],
    'site_a': ['obra_a'],
    'site_ab': ['obra_a', 'obra_b'],
    'site_c': ['inactive'],          # keeper of the deactivated warehouse
    'site_none': [],
    'requester': None,               # no warehouse role at all
    'superuser': None,
}
CUSTODY = {                          # who may hand material to people from that warehouse
    'central': ['central'], 'site_a': ['obra_a'], 'site_ab': ['obra_a', 'obra_b'], 'site_c': ['inactive'],
}
OPERATES_CENTRAL = set(LOGISTICS) | {'central'}


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db, central_store, superuser, requester):
    projects = {
        letter: Project.objects.create(code=f'PRY-{letter}', name=f'Proyecto {letter}') for letter in 'ABC'
    }
    users = {
        'coordinator': make_user('mx_coord', RoleChoices.LOGISTICS_COORDINATOR),
        'supervisor': make_user('mx_sup', RoleChoices.LOGISTICS_SUPERVISOR),
        'chief': make_user('mx_chief', RoleChoices.LOGISTICS_CHIEF),
        'central': make_user('mx_central', RoleChoices.CENTRAL_WAREHOUSE),
        'site_a': make_user('mx_site_a', RoleChoices.SITE_WAREHOUSE, project=projects['A']),
        'site_ab': make_user('mx_site_ab', RoleChoices.SITE_WAREHOUSE, project=projects['A']),
        'site_c': make_user('mx_site_c', RoleChoices.SITE_WAREHOUSE, project=projects['C']),
        'site_none': make_user('mx_site_none', RoleChoices.SITE_WAREHOUSE),
        'requester': requester,
        'superuser': superuser,
    }
    UserRole.objects.create(user=users['site_ab'], role=RoleChoices.SITE_WAREHOUSE, project=projects['B'])
    item = Inventory.objects.create(
        product_code='MX-001', description='CEMENTO', unit='KG', min_stock=Decimal('5'),
    )
    stores = {
        'central': resolve_legacy_warehouse('CENTRAL'),
        'obra_a': resolve_legacy_warehouse('SITE', projects['A']),
        'obra_b': resolve_legacy_warehouse('SITE', projects['B']),
        'legacy': resolve_legacy_warehouse('SITE'),
        'office': resolve_legacy_warehouse('OFFICE'),
        'inactive': resolve_legacy_warehouse('SITE', projects['C']),
    }
    groups = {}
    for name, store in stores.items():
        groups[name] = movements_svc.register_entry_batch(
            items_data=[{'inventory_id': item.pk, 'quantity': QUANTITY[name]}], warehouse=store,
            project_id=None, source_type='PURCHASE', supplier_name='', invoice_number='', notes='',
            registered_by=users['chief'],
        )
    Warehouse.objects.filter(pk=stores['inactive'].pk).update(is_active=False)
    stores['inactive'].refresh_from_db()
    return {'projects': projects, 'users': users, 'stores': stores, 'groups': groups, 'item': item}


class Report:
    """Collects every mismatch of one test, so a failure shows the whole row of the matrix."""

    def __init__(self):
        self.errors = []

    def check(self, label, response, status, code=None):
        got_code = None
        if response.status_code >= 400 and response.headers.get('Content-Type', '').startswith('application/json'):
            body = response.json()
            got_code = body.get('code') if isinstance(body, dict) else None
        if response.status_code != status or (code is not None and got_code != code):
            self.errors.append(f'{label}: expected {status} {code}, got {response.status_code} {got_code}')

    def done(self):
        assert not self.errors, '\n'.join(self.errors)


def read_urls(item, pk):
    """Every read that accepts ``?warehouse=``."""
    return [
        f'movements/?warehouse={pk}', f'movements/export/?warehouse={pk}',
        f'movements/export/?layout=excel_pcc&warehouse={pk}',
        f'inventory/?warehouse={pk}', f'inventory/?no_page=true&warehouse={pk}',
        f'inventory/{item}/?warehouse={pk}', f'inventory/{item}/kardex/?warehouse={pk}',
        f'inventory/{item}/recent-movements/?warehouse={pk}', f'inventory/summary/?warehouse={pk}',
        f'inventory/movement-summary/?warehouse={pk}',
        f'inventory/movement-summary/export/?include_movements=true&warehouse={pk}',
        f'inventory/export/?warehouse={pk}', f'inventory/check-stock/?descriptions=CEMENTO&warehouse={pk}',
    ]


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', ACCESS)
def test_matrix_reads(name, store, world):
    client = client_for(world['users'][name])
    pk, item = world['stores'][store].pk, world['item'].pk
    group = world['groups'][store]
    movement = group.movements.get()
    access = ACCESS[name]
    allowed = access is not None and store in access
    report = Report()

    for url in read_urls(item, pk):
        if access is None:
            report.check(url, client.get(API + url), 403)
        elif allowed:
            report.check(url, client.get(API + url), 200)
        else:
            report.check(url, client.get(API + url), 403, 'WAREHOUSE_FORBIDDEN')

    alerts = client.get(f'{API}inventory/alerts/?warehouse={pk}')
    if access is None:
        report.check('alerts', alerts, 403)
    elif not allowed:
        report.check('alerts', alerts, 403, 'WAREHOUSE_FORBIDDEN')
    elif store == 'central':
        report.check('alerts', alerts, 200)
    else:
        report.check('alerts', alerts, 400, 'CENTRAL_ONLY')

    for url in (
        f'movements/{movement.pk}/', f'movements/{movement.pk}/voucher/', f'movements/{movement.pk}/pdf/',
        f'movements/groups/{group.pk}/voucher/', f'movements/groups/{group.pk}/pdf/',
    ):
        expected = 403 if access is None else 200 if allowed else 404
        report.check(url, client.get(API + url), expected)

    detail = client.get(f'{API}warehouses/{pk}/')
    if access is None:
        report.check('warehouse detail', detail, 403)
    elif allowed:
        report.check('warehouse detail', detail, 200)
    else:
        report.check('warehouse detail', detail, 404, 'WAREHOUSE_NOT_FOUND')
    report.done()


@pytest.mark.parametrize('name', ACCESS)
def test_matrix_reads_without_warehouse_and_scope(name, world):
    """No ``?warehouse=``: only the own stock is ever added up, and scope/ lists it."""
    client = client_for(world['users'][name])
    item = world['item'].pk
    access = ACCESS[name]
    if access is None:
        for url in ('scope/', 'warehouses/', 'inventory/', f'inventory/{item}/', 'movements/'):
            assert client.get(API + url).status_code == 403, url
        return

    scope = client.get(API + 'scope/').json()
    by_code = {w['code']: w for w in scope['warehouses']}
    assert sorted(by_code) == sorted(CODES[s] for s in access)
    assert {c: w['can_operate'] for c, w in by_code.items()} == {
        CODES[s]: s != 'inactive' for s in access
    }
    assert scope['can_view_all'] is (name in LOGISTICS)
    assert scope['can_manage_warehouses'] is (name == 'chief')
    assert scope['can_manage_catalog'] is (name in OPERATES_CENTRAL)

    total = sum(QUANTITY[s] for s in access)
    detail = client.get(f'{API}inventory/{item}/').json()
    assert detail['scope_stock'] == f'{total}.000'
    assert sorted(s['warehouse']['code'] for s in detail['stocks']) == sorted(CODES[s] for s in access)
    listed = client.get(API + 'movements/?page_size=100').json()
    assert sorted(m['warehouse']['code'] for m in listed['results']) == sorted(CODES[s] for s in access)
    assert client.get(API + 'warehouses/').json()['count'] == len(access)


def write_bodies(item, warehouse):
    lines = [{'inventory': item, 'quantity': 1}]
    day = timezone.localdate().isoformat()
    single = {'inventory': item, 'quantity': 1, 'warehouse': warehouse}

    def exit_to(destination, line):
        return {**line, 'destination_type': destination, 'destination_detail': 'Frente 1'}

    batch = {'items': lines, 'warehouse': warehouse}
    return {
        ('entry', None): ('movements/entry/', {**single, 'source_type': 'PURCHASE'}),
        ('batch-entry', None): ('movements/batch-entry/', {**batch, 'source_type': 'PURCHASE'}),
        ('exit', None): ('movements/exit/', exit_to('PROJECT', single)),
        ('batch-exit', None): ('movements/batch-exit/', exit_to('PROJECT', batch)),
        ('exit', 'person'): ('movements/exit/', exit_to('EMPLOYEE', single)),
        ('batch-exit', 'person'): ('movements/batch-exit/', exit_to('EMPLOYEE', batch)),
        ('batch-exit', 'floor'): ('movements/batch-exit/', exit_to('TRANSFER_OUT', batch)),
        ('epp', 'epp'): ('movements/epp-delivery/', {
            **batch, 'movement_date': day, 'recipient': {'name': 'Persona Prueba'},
        }),
    }


def expected_write(name, store, kind):
    access = ACCESS[name]
    if access is None:
        return 403, None
    if kind == 'epp' and name in LOGISTICS:
        return 403, None
    if store not in access:
        return 403, 'WAREHOUSE_FORBIDDEN'
    if store == 'inactive':
        return 400, 'WAREHOUSE_INACTIVE'
    if kind in ('person', 'floor', 'epp') and store not in CUSTODY.get(name, []):
        return 403, 'WAREHOUSE_FORBIDDEN'
    if kind == 'floor' and store != 'central':
        return 400, 'FLOOR_TRANSFER_CENTRAL_ONLY'
    return 201, None


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', ACCESS)
def test_matrix_writes(name, store, world):
    client = client_for(world['users'][name])
    target = world['stores'][store]
    item = world['item']
    report = Report()

    def stock():
        return InventoryStock.objects.get(inventory=item, warehouse=target).quantity

    for (operation, kind), (url, body) in write_bodies(item.pk, target.pk).items():
        status, code = expected_write(name, store, kind)
        before, groups = stock(), MovementGroup.objects.count()
        response = client.post(API + url, body, format='json')
        report.check(f'{operation}/{kind}', response, status, code)
        if status != 201 and (stock(), MovementGroup.objects.count()) != (before, groups):
            report.errors.append(f'{operation}/{kind}: a rejected write changed data')
        if status == 201:
            delta = 1 if 'entry' in operation else -1
            if stock() - before != delta:
                report.errors.append(f'{operation}/{kind}: stock moved {stock() - before}, not {delta}')
    report.done()


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', ACCESS)
def test_matrix_adjustment_service(name, store, world):
    """Adjustments have no endpoint: the service itself must check the user."""
    user, target, item = world['users'][name], world['stores'][store], world['item']
    access = ACCESS[name]

    def adjust():
        movements_svc.register_adjustment(item, 1, target, None, '', user)

    if access is None or store not in access:
        with pytest.raises(WarehouseForbidden):
            adjust()
    elif store == 'inactive':
        with pytest.raises(WarehouseInactive):
            adjust()
    else:
        adjust()
        assert InventoryStock.objects.get(inventory=item, warehouse=target).quantity == QUANTITY[store] + 1


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('name', ACCESS)
def test_matrix_rq_attention_and_import(name, store, world):
    client = client_for(world['users'][name])
    pk = world['stores'][store].pk
    member = ACCESS[name] is not None
    report = Report()

    for method, path in (
        ('get', 'pending-requests/999999/picking/'),
        ('post', 'pending-requests/999999/deliver/'),
        ('post', 'pending-requests/999999/deliveries/1/reverse/'),
    ):
        response = getattr(client, method)(API + path, {}, format='json')
        if not member:
            report.check(path, response, 403)
        elif name not in OPERATES_CENTRAL:
            report.check(path, response, 403, 'CENTRAL_ONLY')
        elif path.endswith('reverse/') and name in ('coordinator', 'supervisor'):
            report.check(path, response, 403)
        else:
            report.check(path, response, 404)

    deliverable = client.get(f'{API}pending-requests/deliverable/?warehouse={pk}')
    if not member:
        report.check('deliverable', deliverable, 403)
    elif store == 'central':
        report.check('deliverable', deliverable, 200)
    else:
        report.check('deliverable', deliverable, 400, 'CENTRAL_ONLY')

    upload = SimpleUploadedFile('libro.xlsx', b'not-a-workbook')
    response = client.post(API + 'imports/', {'file': upload, 'warehouse': pk}, format='multipart')
    if name not in ('central', 'chief'):
        report.check('import', response, 403)
    elif store != 'central':
        report.check('import', response, 400, 'CENTRAL_ONLY')
    elif response.status_code == 403 or (
        response.status_code == 400 and response.json().get('code') == 'CENTRAL_ONLY'
    ):
        report.errors.append(f'import on the Central was refused by scope: {response.content}')
    report.done()


@pytest.mark.parametrize('name', ACCESS)
def test_matrix_catalog_and_warehouse_administration(name, world):
    client = client_for(world['users'][name])
    member = ACCESS[name] is not None
    central_operator = name in OPERATES_CENTRAL
    obra_a = world['stores']['obra_a'].pk
    report = Report()

    def new_item(code, **extra):
        return client.post(
            API + 'inventory/', {'product_code': code, 'description': code, 'unit': 'EA', **extra}, format='json',
        )

    report.check('create', new_item('MX-NEW'), 201 if member else 403)
    with_minimum = new_item('MX-MIN', min_stock='3')
    if not member:
        report.check('create min_stock', with_minimum, 403)
    elif central_operator:
        report.check('create min_stock', with_minimum, 201)
    else:
        report.check('create min_stock', with_minimum, 403, 'CATALOG_FORBIDDEN')

    spare = Inventory.objects.create(product_code='MX-SPARE', description='x', unit='EA')
    for label, response, ok in (
        ('edit', client.patch(f'{API}inventory/{spare.pk}/', {'observation': 'x'}, format='json'), 200),
        ('delete', client.delete(f'{API}inventory/{spare.pk}/'), 204),
    ):
        if not member:
            report.check(label, response, 403)
        elif central_operator:
            report.check(label, response, ok)
        else:
            report.check(label, response, 403, 'CATALOG_FORBIDDEN')

    project = Project.objects.create(code='PRY-D', name='Proyecto D')
    chief = name == 'chief'
    report.check('available-projects', client.get(API + 'warehouses/available-projects/'), 200 if chief else 403)
    report.check(
        'warehouse create', client.post(API + 'warehouses/', {'project': project.pk}, format='json'),
        201 if chief else 403,
    )
    report.check(
        'warehouse rename', client.patch(f'{API}warehouses/{obra_a}/', {'name': 'Otro'}, format='json'),
        200 if chief else 403,
    )
    report.check('warehouse delete', client.delete(f'{API}warehouses/{obra_a}/'), 405 if member else 403)
    report.done()


def test_an_anonymous_client_is_rejected_everywhere(api_client, world):
    for url in ('scope/', 'warehouses/', 'inventory/', 'movements/', 'pending-requests/list/', 'imports/'):
        assert api_client.get(API + url).status_code == 401, url
    for url in ('movements/batch-entry/', 'movements/batch-exit/', 'warehouses/'):
        assert api_client.post(API + url, {}, format='json').status_code == 401, url
