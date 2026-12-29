"""
SYSPCC-046: free-text location in the warehouses other than the Central, and documents / exports
that name their warehouse.
"""
import io
from decimal import Decimal
from unittest import mock

import openpyxl
import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pypdf import PdfReader

from apps.core.enums import RoleChoices
from apps.core.models import Project, UserRole
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
)
from apps.warehouse.services.imports import parser
from apps.warehouse.services.pdf_generator import (
    generate_group_pdf,
    generate_movement_pdf,
    get_group_month_folder,
    get_month_folder,
)
from apps.warehouse.services.scope import resolve_legacy_warehouse
from apps.warehouse.throttling import WarehouseLocationThrottle

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
STORES = ['central', 'obra1', 'obra2', 'legacy', 'office']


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
def stores(central_store, projects):
    p1, p2 = projects
    return {
        'central': central_store,
        'obra1': resolve_legacy_warehouse('SITE', p1),
        'obra2': resolve_legacy_warehouse('SITE', p2),
        'legacy': resolve_legacy_warehouse('SITE'),
        'office': resolve_legacy_warehouse('OFFICE'),
    }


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
        'requester': make_user('requester', RoleChoices.REQUESTER),
    }


@pytest.fixture
def item(db):
    return Inventory.objects.create(
        product_code='MAT-001', description='CEMENTO', unit='KG', location='B3-2', floor=1,
    )


def set_location(user, item, warehouse, location):
    body = {'location': location}
    if warehouse is not None:
        body['warehouse'] = warehouse.pk
    return client_for(user).post(f'{API}inventory/{item.pk}/set-location/', body, format='json')


def row(item, warehouse):
    return InventoryStock.objects.filter(inventory=item, warehouse=warehouse).first()


def listed(user, **params):
    response = client_for(user).get(f'{API}inventory/', params)
    assert response.status_code == 200, response.data
    return {i['product_code']: i for i in response.data['results']}


def enter(user, item, warehouse, quantity=5, **line):
    return client_for(user).post(f'{API}movements/batch-entry/', {
        'warehouse': warehouse.pk, 'source_type': 'PURCHASE',
        'items': [{'inventory': item.pk, 'quantity': str(quantity), **line}],
    }, format='json')


def leave(user, item, warehouse, quantity=1):
    return client_for(user).post(f'{API}movements/batch-exit/', {
        'warehouse': warehouse.pk, 'destination_type': 'PROJECT', 'destination_detail': 'Frente 1',
        'items': [{'inventory': item.pk, 'quantity': str(quantity)}],
    }, format='json')


def workbook(user, path, **params):
    response = client_for(user).get(f'{API}{path}', params)
    assert response.status_code == 200, response.content[:300]
    return openpyxl.load_workbook(io.BytesIO(response.content))


def records(sheet):
    header, *rows = [[c.value for c in r] for r in sheet.iter_rows()]
    return [dict(zip(header, values)) for values in rows]


def pdf_text(pdf: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf))
    return ' '.join(' '.join(page.extract_text() or '' for page in reader.pages).split())


# ---------------------------------------------------------------------------
# set-location
# ---------------------------------------------------------------------------

ALLOWED = {
    'chief': ['obra1', 'obra2', 'legacy', 'office'],
    'coordinator': ['obra1', 'obra2', 'legacy', 'office'],
    'supervisor': ['obra1', 'obra2', 'legacy', 'office'],
    'central_keeper': [],
    'keeper_p1': ['obra1'],
    'keeper_two': ['obra1', 'obra2'],
    'keeper_unassigned': [],
    'requester': [],
}
REACHES_CENTRAL = {'chief', 'coordinator', 'supervisor', 'central_keeper'}


@pytest.mark.parametrize('store', STORES)
@pytest.mark.parametrize('who', list(ALLOWED))
def test_set_location_by_role_and_warehouse(who, store, users, stores, item):
    response = set_location(users[who], item, stores[store], 'Estante 3')

    if store in ALLOWED[who]:
        assert response.status_code == 200, response.data
        assert response.data == {
            'inventory': item.pk,
            'warehouse': {
                'id': stores[store].pk, 'code': stores[store].code,
                'name': stores[store].name, 'kind': stores[store].kind,
            },
            'location': 'Estante 3',
        }
        created = row(item, stores[store])
        assert (created.quantity, created.site_location) == (Decimal('0'), 'Estante 3')
    elif store == 'central' and who in REACHES_CENTRAL:
        assert (response.status_code, response.data['code']) == (400, 'USE_ASSIGN_LOCATIONS')
        assert not InventoryStock.objects.exists()
    else:
        assert response.status_code == 403, response.data
        assert not InventoryStock.objects.exists()
    item.refresh_from_db()
    assert (item.location, item.floor) == ('B3-2', 1)


def test_set_location_requires_authentication(stores, item, api_client):
    response = api_client.post(
        f'{API}inventory/{item.pk}/set-location/',
        {'warehouse': stores['obra1'].pk, 'location': 'X'}, format='json',
    )
    assert response.status_code == 401


def test_set_location_keeps_the_quantity(users, stores, item):
    InventoryStock.objects.create(
        inventory=item, warehouse=stores['obra1'], warehouse_type='SITE',
        project=stores['obra1'].project, quantity=Decimal('7'),
    )
    before = row(item, stores['obra1']).last_updated
    assert set_location(users['keeper_p1'], item, stores['obra1'], 'Rack 2').status_code == 200
    after = row(item, stores['obra1'])
    assert (after.quantity, after.site_location, after.last_updated) == (Decimal('7'), 'Rack 2', before)
    assert InventoryStock.objects.count() == 1


def test_set_location_trims_to_one_line_and_clears_with_empty(users, stores, item):
    keeper = users['keeper_p1']
    response = set_location(keeper, item, stores['obra1'], '  Contenedor \n\t azul  ')
    assert response.data['location'] == 'Contenedor azul'

    assert set_location(keeper, item, stores['obra1'], '   ').data['location'] == ''
    assert row(item, stores['obra1']).site_location == ''


@pytest.mark.parametrize('text,status_code', [
    ('x' * 60, 200), ('x' * 61, 400), ('Estante\x01', 400), ('a\x00b', 400), ('a\uffff', 400),
    ('\u202egnp.exe', 400), ('a\u200bb', 400), ('a\ufeff', 400), ('a\u00adb', 400),
])
def test_set_location_validates_the_text(text, status_code, users, stores, item):
    response = set_location(users['keeper_p1'], item, stores['obra1'], text)
    assert response.status_code == status_code, response.data
    if status_code == 400:
        assert 'location' in response.data['detail']
        assert not InventoryStock.objects.exists()


def test_set_location_needs_the_location_field(users, stores, item):
    response = client_for(users['keeper_p1']).post(
        f'{API}inventory/{item.pk}/set-location/', {'warehouse': stores['obra1'].pk}, format='json',
    )
    assert response.status_code == 400


def test_set_location_inherits_the_only_warehouse(users, stores, item):
    assert set_location(users['keeper_p1'], item, None, 'A').status_code == 200
    assert row(item, stores['obra1']).site_location == 'A'
    assert set_location(users['keeper_two'], item, None, 'A').data['code'] == 'WAREHOUSE_REQUIRED'


def test_set_location_unknown_warehouse_and_item(users, stores, item):
    response = client_for(users['chief']).post(
        f'{API}inventory/{item.pk}/set-location/', {'warehouse': 999999, 'location': 'A'},
        format='json',
    )
    assert (response.status_code, response.data['code']) == (404, 'WAREHOUSE_NOT_FOUND')
    response = client_for(users['chief']).post(
        f'{API}inventory/999999/set-location/',
        {'warehouse': stores['obra1'].pk, 'location': 'A'}, format='json',
    )
    assert response.status_code == 404


def test_clearing_where_there_is_no_stock_row_creates_none(users, stores, item):
    response = set_location(users['keeper_p1'], item, stores['obra1'], '')
    assert (response.status_code, response.data['location']) == (200, '')
    assert not InventoryStock.objects.exists()


def test_set_location_has_its_own_rate_limit(users, stores, item, monkeypatch):
    monkeypatch.setattr(
        WarehouseLocationThrottle, 'THROTTLE_RATES',
        {**WarehouseLocationThrottle.THROTTLE_RATES, 'warehouse_location': '3/min'},
    )
    keeper = users['keeper_p1']
    statuses = [set_location(keeper, item, stores['obra1'], 'A').status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    # Only this action: the rest of the module keeps the global limit.
    assert client_for(keeper).get(f'{API}inventory/').status_code == 200


def test_the_rate_of_set_location_is_configured():
    assert settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['warehouse_location'] == '120/min'


def test_set_location_on_an_inactive_warehouse(users, stores, item):
    Warehouse.objects.filter(pk=stores['obra1'].pk).update(is_active=False)
    response = set_location(users['keeper_p1'], item, stores['obra1'], 'A')
    assert (response.status_code, response.data['code']) == (400, 'WAREHOUSE_INACTIVE')
    assert response.data['detail'] == (
        'Este almacén está desactivado: no se puede cambiar la ubicación. Logística puede reactivarlo '
        'en «Almacenes».'
    )
    assert not InventoryStock.objects.exists()


# ---------------------------------------------------------------------------
# scope_location and search
# ---------------------------------------------------------------------------

@pytest.fixture
def placed(stores, item):
    for store, text in (('obra1', 'Contenedor azul'), ('obra2', 'Carpa norte')):
        warehouse = stores[store]
        InventoryStock.objects.create(
            inventory=item, warehouse=warehouse, warehouse_type='SITE', project=warehouse.project,
            quantity=Decimal('3'), site_location=text,
        )
    return item


@pytest.mark.parametrize('who,param,expected', [
    ('chief', None, 'B3-2'),
    ('chief', 'central', 'B3-2'),
    ('chief', 'obra1', 'Contenedor azul'),
    ('chief', 'obra2', 'Carpa norte'),
    ('chief', 'legacy', ''),
    ('central_keeper', None, 'B3-2'),
    ('keeper_p1', None, 'Contenedor azul'),
    ('keeper_p1', 'obra1', 'Contenedor azul'),
    ('keeper_two', None, ''),
    ('keeper_two', 'obra2', 'Carpa norte'),
    ('keeper_unassigned', None, ''),
])
def test_scope_location(who, param, expected, users, stores, placed):
    params = {'warehouse': stores[param].pk} if param else {}
    assert listed(users[who], **params)['MAT-001']['scope_location'] == expected
    detail = client_for(users[who]).get(f'{API}inventory/{placed.pk}/', params)
    assert detail.data['scope_location'] == expected


def test_stocks_carry_the_location_of_their_own_warehouse_only(users, stores, placed):
    by_store = {
        s['warehouse']['code']: s['site_location']
        for s in listed(users['chief'])['MAT-001']['stocks']
    }
    assert by_store == {'OBRA-PRY-A': 'Contenedor azul', 'OBRA-PRY-B': 'Carpa norte'}
    own = listed(users['keeper_p1'])['MAT-001']['stocks']
    assert [s['site_location'] for s in own] == ['Contenedor azul']


@pytest.mark.parametrize('who,param,search,found', [
    ('keeper_p1', None, 'contenedor', True),
    ('keeper_p1', None, 'carpa', False),           # another store's text
    ('keeper_two', None, 'carpa', True),
    ('chief', 'obra1', 'contenedor', True),
    ('chief', 'obra1', 'carpa', False),
    ('chief', None, 'contenedor', False),          # "all": Central rules
    ('chief', 'central', 'contenedor', False),
    ('central_keeper', None, 'contenedor', False),
    ('keeper_unassigned', None, 'contenedor', False),
    ('keeper_p1', None, 'cemento', True),
])
def test_search_by_site_location(who, param, search, found, users, stores, placed):
    params = {'search': search}
    if param:
        params['warehouse'] = stores[param].pk
    result = listed(users[who], **params)
    assert ('MAT-001' in result) is found
    if found:
        assert result['MAT-001']['scope_stock'] in ('3.000', '6.000')   # no join duplication


def test_inventory_list_does_not_query_per_item(users, stores, django_assert_max_num_queries):
    for n in range(12):
        product = Inventory.objects.create(product_code=f'M{n}', description='X', unit='KG')
        InventoryStock.objects.create(
            inventory=product, warehouse=stores['obra1'], warehouse_type='SITE',
            project=stores['obra1'].project, quantity=1, site_location=f'R{n}',
        )
    with django_assert_max_num_queries(14):
        result = listed(users['keeper_p1'], search='R')
    assert len(result) == 12


# ---------------------------------------------------------------------------
# Entries with a location
# ---------------------------------------------------------------------------

def test_batch_entry_sets_the_location_and_an_omitted_one_keeps_it(users, stores, item):
    keeper = users['keeper_p1']
    response = enter(keeper, item, stores['obra1'], location='  Rack 1 ')
    assert response.status_code == 201, response.data
    assert row(item, stores['obra1']).site_location == 'Rack 1'

    assert enter(keeper, item, stores['obra1']).status_code == 201
    assert enter(keeper, item, stores['obra1'], location='').status_code == 201
    stock = row(item, stores['obra1'])
    assert (stock.site_location, stock.quantity) == ('Rack 1', Decimal('15'))
    item.refresh_from_db()
    assert item.location == 'B3-2'


def test_single_entry_sets_the_location(users, stores, item):
    response = client_for(users['keeper_p1']).post(f'{API}movements/entry/', {
        'warehouse': stores['obra1'].pk, 'source_type': 'PURCHASE', 'inventory': item.pk,
        'quantity': '2', 'location': 'Mesa 4',
    }, format='json')
    assert response.status_code == 201, response.data
    assert row(item, stores['obra1']).site_location == 'Mesa 4'


@pytest.mark.parametrize('endpoint', ['entry', 'batch-entry'])
def test_an_entry_into_the_central_refuses_a_location_and_writes_nothing(endpoint, users, stores, item):
    line = {'inventory': item.pk, 'quantity': '2', 'location': 'Mesa 4'}
    body = {'warehouse': stores['central'].pk, 'source_type': 'PURCHASE'}
    body.update(line if endpoint == 'entry' else {'items': [line]})
    response = client_for(users['central_keeper']).post(
        f'{API}movements/{endpoint}/', body, format='json',
    )
    assert (response.status_code, response.data['code']) == (400, 'USE_ASSIGN_LOCATIONS')
    assert not InventoryStock.objects.exists()
    assert not MovementGroup.objects.exists()
    assert not InventoryMovement.objects.exists()


def test_an_entry_with_a_location_too_long_writes_nothing(users, stores, item):
    response = enter(users['keeper_p1'], item, stores['obra1'], location='x' * 61)
    assert response.status_code == 400
    assert not MovementGroup.objects.exists()


# ---------------------------------------------------------------------------
# Vales: PDF and OneDrive folder
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('store', ['central', 'obra1'])
def test_every_vale_pdf_names_its_warehouse(store, users, stores, item):
    assert enter(users['chief'], item, stores[store]).status_code == 201
    assert leave(users['chief'], item, stores[store]).status_code == 201
    for group in MovementGroup.objects.all():
        movement = group.movements.get()
        for pdf in (generate_group_pdf(group), generate_movement_pdf(movement)):
            text = pdf_text(pdf)
            assert stores[store].name in text
            assert 'B3-2' not in text
            assert ('Almacén de origen' in text) is (group.movement_type == 'EXIT')
        for url in (f'movements/groups/{group.pk}/pdf/', f'movements/{movement.pk}/pdf/'):
            response = client_for(users['chief']).get(API + url)
            assert stores[store].name in pdf_text(response.content)
        voucher = client_for(users['chief']).get(f'{API}movements/{movement.pk}/voucher/')
        assert voucher.data['warehouse']['name'] == stores[store].name


def test_the_onedrive_folder_tells_warehouses_apart_and_keeps_the_central_one(users, stores, item):
    for store in ('central', 'obra1'):
        assert enter(users['chief'], item, stores[store]).status_code == 201
    central, obra = MovementGroup.objects.order_by('pk')
    month = central.created_at
    for group, folder in ((central, ''), (obra, '/Almacenes/OBRA-PRY-A')):
        for path in (get_group_month_folder(group), get_month_folder(group.movements.get())):
            assert path.startswith(f'Documentos/SYSPCC-Almacen{folder}/{month.year}-{month.month:02d} ')
            assert path.endswith('/Entradas')


def test_the_onedrive_folder_is_safe_for_any_project_code(users, stores, item):
    Warehouse.objects.filter(pk=stores['obra1'].pk).update(code='OBRA-../A#?/B 1')
    stores['obra1'].refresh_from_db()
    assert enter(users['chief'], item, stores['obra1']).status_code == 201
    folder = get_group_month_folder(MovementGroup.objects.get())
    assert folder.startswith('Documentos/SYSPCC-Almacen/Almacenes/OBRA-___A___B_1/')


def test_a_vale_without_the_foreign_key_is_named_by_its_legacy_key(users, stores, item):
    assert enter(users['chief'], item, stores['obra1']).status_code == 201
    MovementGroup.objects.update(warehouse_obj=None)
    group = MovementGroup.objects.get()
    assert stores['obra1'].name in pdf_text(generate_group_pdf(group))
    assert '/Almacenes/OBRA-PRY-A/' in get_group_month_folder(group)


# ---------------------------------------------------------------------------
# Excel exports
# ---------------------------------------------------------------------------

@pytest.fixture
def moved(users, stores, item):
    """One entry and one exit in the Central and in the store of project A."""
    for store in ('central', 'obra1'):
        assert enter(users['chief'], item, stores[store]).status_code == 201
        assert leave(users['chief'], item, stores[store]).status_code == 201
    assert set_location(users['chief'], item, stores['obra1'], 'Contenedor azul').status_code == 200
    return item


@pytest.mark.parametrize('who,param,central,site,label', [
    ('chief', None, 'B3-2', None, 'Todos los almacenes'),
    ('chief', 'central', 'B3-2', None, 'Almacén Central'),
    ('chief', 'obra1', None, 'Contenedor azul', 'Almacén de Obra – Proyecto A'),
    ('keeper_p1', None, None, 'Contenedor azul', 'Almacén de Obra – Proyecto A'),
    ('keeper_two', None, None, None,
     'Almacén de Obra – Proyecto A, Almacén de Obra – Proyecto B'),
])
def test_inventory_export(who, param, central, site, label, users, stores, moved):
    params = {'warehouse': stores[param].pk} if param else {}
    [record] = records(workbook(users[who], 'inventory/export/', **params).active)
    assert (record['Ubicación'], record['Ubicación en obra'], record['Almacén']) == (
        central, site, label,
    )


def test_movement_export_names_the_warehouse_of_each_row(users, moved):
    rows = records(workbook(users['chief'], 'movements/export/').active)
    assert sorted(r['Almacén'] for r in rows) == [
        'Almacén Central', 'Almacén Central',
        'Almacén de Obra – Proyecto A', 'Almacén de Obra – Proyecto A',
    ]


SHEET_EXPORTS = [
    ('movements/export/', {'layout': 'excel_pcc'}),
    ('inventory/movement-summary/export/', {'include_movements': 'true'}),
]
BY_WAREHOUSE = [
    ('Almacén Central', 'B3-2', None),
    ('Almacén de Obra – Proyecto A', None, 'Contenedor azul'),
]


def placements(sheet):
    return sorted(
        ((r['ALMACÉN'], r['LOCACIÓN'], r['UBICACIÓN EN OBRA']) for r in records(sheet)),
        key=str,
    )


@pytest.mark.parametrize('path,params', SHEET_EXPORTS)
def test_movement_sheets_show_the_location_of_the_row_warehouse(path, params, users, moved):
    book = workbook(users['chief'], path, **params)
    for name in ('INGRESOS', 'EGRESOS'):
        assert placements(book[name]) == BY_WAREHOUSE


@pytest.mark.parametrize('path,params', SHEET_EXPORTS)
def test_rows_without_the_foreign_key_keep_their_warehouse(path, params, users, moved):
    InventoryMovement.objects.update(warehouse_obj=None)
    book = workbook(users['chief'], path, **params)
    for name in ('INGRESOS', 'EGRESOS'):
        assert placements(book[name]) == BY_WAREHOUSE
    flat = records(workbook(users['chief'], 'movements/export/').active)
    assert {r['Almacén'] for r in flat} == {'Almacén Central', 'Almacén de Obra – Proyecto A'}


@pytest.mark.parametrize('who,param,central,site,label', [
    ('chief', None, 'B3-2', None, 'Todos los almacenes'),
    ('chief', 'central', 'B3-2', None, 'Almacén Central'),
    ('chief', 'obra1', None, 'Contenedor azul', 'Almacén de Obra – Proyecto A'),
    ('keeper_p1', None, None, 'Contenedor azul', 'Almacén de Obra – Proyecto A'),
    ('keeper_two', None, None, None,
     'Almacén de Obra – Proyecto A, Almacén de Obra – Proyecto B'),
])
def test_the_summary_says_the_same_on_screen_and_in_excel(
    who, param, central, site, label, users, stores, moved,
):
    params = {'warehouse': stores[param].pk} if param else {}
    expected = central or site or ''
    client = client_for(users[who])
    for extra in ({}, {'no_page': 'true'}):
        [row_] = client.get(f'{API}inventory/movement-summary/', {**params, **extra}).data['results']
        assert row_['scope_location'] == expected
    assert listed(users[who], **params)['MAT-001']['scope_location'] == expected
    [record] = records(workbook(users[who], 'inventory/movement-summary/export/', **params).active)
    assert (record['LOCACIÓN'], record['UBICACIÓN EN OBRA'], record['ALMACÉN']) == (
        central, site, label,
    )


def test_a_legacy_text_location_of_the_central_reads_the_same_everywhere(users, stores, moved):
    Inventory.objects.filter(pk=moved.pk).update(location='Estante antiguo', floor=None)
    chief = users['chief']
    summary = client_for(chief).get(f'{API}inventory/movement-summary/').data['results'][0]
    [record] = records(workbook(chief, 'inventory/export/').active)
    assert listed(chief)['MAT-001']['scope_location'] == 'Estante antiguo'
    assert (summary['scope_location'], record['Ubicación']) == ('Estante antiguo',) * 2


@pytest.mark.parametrize('path,params', SHEET_EXPORTS)
def test_the_importer_does_not_read_the_store_text_as_a_central_location(
    path, params, users, stores, moved,
):
    assert set_location(users['chief'], moved, stores['obra1'], 'A1-1').status_code == 200
    response = client_for(users['keeper_p1']).get(f'{API}{path}', params)
    parsed = parser.parse_workbook(response.content)

    rows = [r for sheet in parsed.sheets.values() for r in sheet.rows]
    assert rows
    assert not any(r.values.get('location') for r in rows)


@pytest.mark.parametrize('path,params', [
    ('inventory/export/', {}),
    ('movements/export/', {}),
    ('inventory/movement-summary/', {'no_page': 'true'}),
    *SHEET_EXPORTS,
])
def test_exports_do_not_query_per_row(path, params, users, stores):
    chief = users['chief']

    def add_items(start, count):
        for n in range(start, start + count):
            product = Inventory.objects.create(product_code=f'Q{n}', description='X', unit='KG')
            for store in ('central', 'obra1'):
                assert enter(chief, product, stores[store]).status_code == 201
                assert leave(chief, product, stores[store]).status_code == 201
            assert set_location(chief, product, stores['obra1'], f'R{n}').status_code == 200

    def queries():
        with CaptureQueriesContext(connection) as captured:
            assert client_for(chief).get(f'{API}{path}', params).status_code == 200
        return len(captured)

    add_items(0, 2)
    before = queries()
    add_items(2, 6)
    assert queries() == before


def test_the_kardex_rows_of_a_store_name_it(users, stores, moved):
    data = client_for(users['keeper_p1']).get(f'{API}inventory/{moved.pk}/kardex/').data
    assert data['item']['scope_location'] == 'Contenedor azul'
    assert {m['warehouse']['id'] for m in data['movements']} == {stores['obra1'].pk}


@pytest.mark.parametrize('payload', ['=HYPERLINK("http://x","y")', '+1+1', '-2+3', '@SUM(A1)'])
def test_exports_do_not_let_a_location_or_a_name_become_a_formula(payload, users, stores, moved):
    Warehouse.objects.filter(pk=stores['obra1'].pk).update(name=payload)
    assert set_location(users['chief'], moved, stores['obra1'], payload).status_code == 200
    keeper = users['keeper_p1']
    for path, params in (
        ('inventory/export/', {}),
        ('movements/export/', {}),
        ('movements/export/', {'layout': 'excel_pcc'}),
        ('inventory/movement-summary/export/', {'include_movements': 'true'}),
    ):
        book = workbook(keeper, path, **params)
        cells = [c for ws in book.worksheets for r in ws.iter_rows() for c in r]
        assert any(c.value == "'" + payload for c in cells), path
        assert not any(c.data_type == 'f' or c.value == payload for c in cells), path
