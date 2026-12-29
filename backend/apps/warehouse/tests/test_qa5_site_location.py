"""
SYSPCC-046 · QA: gaps left around the free-text location of the warehouses other than the Central:
input edges, isolation between stores, JSON and Excel row by row, the calls of
``frontend/src/api/almacen.js``, query counts and re-importing a store's export into the Central.
"""
import io
import json
from decimal import Decimal
from unittest import mock

import openpyxl
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
)
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user
from .qa_support import (  # noqa: F401  (fixture)
    confirm,
    import_throttle_isolated,
    snapshot_database,
    upload,
)

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
REF_KEYS = {'id', 'code', 'name', 'kind'}
SECRET_B = 'SECRETO-DE-LA-OBRA-B'
CENTRAL_POSITION = 'B3-2'


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


def ok(response, status=200):
    assert response.status_code == status, (response.status_code, response.content[:300])
    return response.json() if 'json' in response.headers.get('Content-Type', '') else response


@pytest.fixture
def world(central_store):
    projects = {x: Project.objects.create(code=f'PRY-Q{x}', name=f'Obra Q{x}') for x in 'AB'}
    stores = {x: resolve_legacy_warehouse('SITE', p) for x, p in projects.items()}
    people = {
        'chief': make_user('q5_chief', RoleChoices.LOGISTICS_CHIEF),
        'central_keeper': make_user('q5_central', RoleChoices.CENTRAL_WAREHOUSE),
        'keeper_a': make_user('q5_keeper_a', RoleChoices.SITE_WAREHOUSE, project=projects['A']),
        'keeper_b': make_user('q5_keeper_b', RoleChoices.SITE_WAREHOUSE, project=projects['B']),
    }
    return {
        'central': central_store, 'a': stores['A'], 'b': stores['B'], 'projects': projects,
        **people,
        'item': Inventory.objects.create(
            product_code='QA5-001', description='CEMENTO', unit='KG', location=CENTRAL_POSITION,
            floor=1,
        ),
    }


def set_location(user, item, warehouse, location):
    return client_for(user).post(
        f'{API}inventory/{item.pk}/set-location/',
        {'warehouse': warehouse.pk, 'location': location}, format='json',
    )


def enter(user, warehouse, *lines, **body):
    return client_for(user).post(f'{API}movements/batch-entry/', {
        'warehouse': warehouse.pk, 'source_type': 'PURCHASE', 'items': list(lines), **body,
    }, format='json')


def line(item, quantity=5, **extra):
    return {'inventory': item.pk, 'quantity': quantity, **extra}


def leave(user, warehouse, item, quantity=1):
    return client_for(user).post(f'{API}movements/batch-exit/', {
        'warehouse': warehouse.pk, 'destination_type': 'PROJECT', 'destination_detail': 'Frente 1',
        'items': [line(item, quantity)],
    }, format='json')


def text_of(response) -> str:
    """Everything a response shows: JSON text, or every cell of a workbook."""
    kind = response.headers.get('Content-Type', '')
    if 'spreadsheet' in kind:
        book = openpyxl.load_workbook(io.BytesIO(response.content))
        return '\n'.join(
            str(c.value) for ws in book.worksheets for r in ws.iter_rows() for c in r if c.value
        )
    assert 'json' in kind, kind
    return json.dumps(response.json(), ensure_ascii=False)


def sheet_records(response, sheet=None):
    ok(response)
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    header, *rows = [[c.value for c in r] for r in (book[sheet] if sheet else book.active).iter_rows()]
    return [dict(zip(header, values)) for values in rows]


# ---------------------------------------------------------------------------
# set-location: what the input matrix did not cover
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('who', ['keeper_b', 'central_keeper', 'superuser', 'staff_user'])
def test_a_denied_set_location_writes_nothing_and_never_says_why_about_the_store(who, world, request):
    user = world[who] if who in world else request.getfixturevalue(who)
    Warehouse.objects.filter(pk=world['a'].pk).update(is_active=False)

    response = set_location(user, world['item'], world['a'], 'x')

    # Out of scope wins over "deactivated": a stranger learns nothing about the warehouse.
    assert response.status_code == 403, response.data
    if who in ('keeper_b', 'central_keeper'):
        assert response.data['code'] == 'WAREHOUSE_FORBIDDEN'
    assert not InventoryStock.objects.exists()


@pytest.mark.parametrize('method', ['get', 'put', 'patch', 'delete'])
def test_set_location_only_takes_post(method, world):
    client = client_for(world['keeper_a'])
    assert getattr(client, method)(f'{API}inventory/{world["item"].pk}/set-location/').status_code == 405


@pytest.mark.parametrize('value', [None, ['a'], {'a': 1}, True])
def test_set_location_rejects_what_is_not_text(value, world):
    response = set_location(world['keeper_a'], world['item'], world['a'], value)
    assert response.status_code == 400, response.data
    assert 'location' in response.data['detail']
    assert not InventoryStock.objects.exists()


@pytest.mark.parametrize('sent,stored', [
    ('a\u00a0\u00a0b', 'a b'),                  # non breaking spaces (pasted from a sheet)
    ('a\u2028b\r\nc', 'a b c'),                 # line separators
    ('  ' + 'x' * 60 + '  ', 'x' * 60),         # the limit is measured after trimming
    ('Ñandú «2» / nivel 3 🧱', 'Ñandú «2» / nivel 3 🧱'),
])
def test_set_location_stores_the_normalized_text(sent, stored, world):
    body = ok(set_location(world['keeper_a'], world['item'], world['a'], sent))
    assert body['location'] == stored
    assert InventoryStock.objects.get(warehouse=world['a']).site_location == stored


def test_clearing_a_stored_location_keeps_the_row_and_its_quantity(world):
    ok(enter(world['keeper_a'], world['a'], line(world['item'], 4, location='Patio')), 201)
    ok(set_location(world['keeper_a'], world['item'], world['a'], ''))
    row = InventoryStock.objects.get(warehouse=world['a'])
    assert (row.site_location, row.quantity) == ('', Decimal('4'))


def test_placing_before_the_first_entry_creates_the_row_the_entry_then_uses(world):
    ok(set_location(world['keeper_a'], world['item'], world['a'], 'Rack 9'))
    placed = InventoryStock.objects.get(warehouse=world['a'])
    assert placed.quantity == Decimal('0')

    ok(enter(world['keeper_a'], world['a'], line(world['item'], 5)), 201)

    row = InventoryStock.objects.get(inventory=world['item'])
    assert (row.pk, row.quantity, row.site_location) == (placed.pk, Decimal('5'), 'Rack 9')


def test_a_batch_places_only_the_lines_that_bring_a_location(world):
    other = Inventory.objects.create(product_code='QA5-002', description='ARENA', unit='KG')
    ok(set_location(world['keeper_a'], other, world['a'], 'Se queda'))

    ok(enter(world['keeper_a'], world['a'], line(world['item'], location='Nueva'), line(other)), 201)

    by_item = dict(InventoryStock.objects.values_list('inventory_id', 'site_location'))
    assert by_item == {world['item'].pk: 'Nueva', other.pk: 'Se queda'}


@pytest.mark.parametrize('bad', ['a\u200bb', 'a\x07'])
def test_one_bad_location_refuses_the_whole_batch(bad, world):
    other = Inventory.objects.create(product_code='QA5-002', description='ARENA', unit='KG')
    response = enter(
        world['keeper_a'], world['a'], line(world['item'], location='bien'), line(other, location=bad),
    )
    assert response.status_code == 400, response.data
    assert not MovementGroup.objects.exists() and not InventoryStock.objects.exists()


def test_a_blank_location_is_not_a_location_for_the_central(world):
    ok(enter(world['central_keeper'], world['central'], line(world['item'], location='   ')), 201)
    row = InventoryStock.objects.get()
    assert (row.site_location, row.warehouse_id) == ('', world['central'].pk)


# ---------------------------------------------------------------------------
# Isolation: keeper of A never reads what only exists in B (nor the Central's positions)
# ---------------------------------------------------------------------------

@pytest.fixture
def two_stores(world):
    item = world['item']
    for store, keeper, text in (('a', 'keeper_a', 'LUGAR-EN-A'), ('b', 'keeper_b', SECRET_B)):
        ok(enter(world[keeper], world[store], line(item, location=text)), 201)
        ok(leave(world[keeper], world[store], item), 201)
    return world


def reads(item, warehouse=None):
    scope = {'warehouse': warehouse.pk} if warehouse else {}
    detail = f'inventory/{item.pk}/'
    return [
        ('inventory/', scope), ('inventory/', {**scope, 'no_page': 'true'}),
        ('inventory/', {**scope, 'search': 'cemento'}), (detail, scope),
        (detail + 'kardex/', scope), (detail + 'recent-movements/', scope),
        ('inventory/alerts/', scope), ('inventory/summary/', scope),
        ('inventory/export/', scope), ('inventory/movement-summary/', scope),
        ('inventory/movement-summary/', {**scope, 'no_page': 'true'}),
        ('inventory/movement-summary/export/', {**scope, 'include_movements': 'true'}),
        ('movements/', scope), ('movements/export/', scope),
        ('movements/export/', {**scope, 'layout': 'excel_pcc'}),
    ]


def test_no_read_of_keeper_a_carries_the_text_of_b_or_a_central_position(two_stores):
    client = client_for(two_stores['keeper_a'])
    leaks = []
    for path, params in reads(two_stores['item']):
        response = client.get(API + path, params)
        assert response.status_code == 200, (path, params, response.content[:200])
        content = text_of(response)
        leaks += [(path, params, x) for x in (SECRET_B, CENTRAL_POSITION) if x in content]
    assert not leaks
    # Sensitivity: the same scan does see both when the reader may.
    everything = client_for(two_stores['chief']).get(f'{API}inventory/')
    assert SECRET_B in text_of(everything) and CENTRAL_POSITION in text_of(everything)


def test_every_read_of_the_store_of_b_is_refused_to_keeper_a(two_stores):
    client = client_for(two_stores['keeper_a'])
    wrong = []
    for path, params in reads(two_stores['item'], two_stores['b']):
        response = client.get(API + path, params)
        if response.status_code != 403:
            wrong.append((path, params, response.status_code))
    assert not wrong


def test_keeper_a_cannot_search_by_the_text_of_b(two_stores):
    client = client_for(two_stores['keeper_a'])
    for params in ({'search': SECRET_B}, {'search': SECRET_B, 'no_page': 'true'}):
        for path in ('inventory/', 'inventory/export/'):
            assert SECRET_B not in text_of(ok_raw(client.get(API + path, params)))
    assert ok(client.get(f'{API}inventory/', {'search': SECRET_B}))['count'] == 0
    assert ok(client.get(f'{API}inventory/', {'search': 'LUGAR-EN-A'}))['count'] == 1


def ok_raw(response):
    assert response.status_code == 200, response.content[:200]
    return response


# ---------------------------------------------------------------------------
# JSON and Excel say the same, row by row
# ---------------------------------------------------------------------------

@pytest.fixture
def catalog(world):
    """Placed in both, only Central, only A, and nowhere."""
    item = world['item']
    central_only = Inventory.objects.create(
        product_code='QA5-002', description='ARENA', unit='KG', location='F1-1', floor=2,
    )
    a_only = Inventory.objects.create(product_code='QA5-003', description='CLAVO', unit='EA')
    Inventory.objects.create(product_code='QA5-004', description='NADA', unit='EA')
    ok(enter(world['chief'], world['central'], line(item), line(central_only)), 201)
    ok(enter(world['chief'], world['a'], line(item, location='A-uno'), line(a_only, location='A-tres')), 201)
    ok(enter(world['chief'], world['b'], line(item, location='B-uno')), 201)
    return world


CENTRAL_EXPECTED = {'QA5-001': 'B3-2', 'QA5-002': 'F1-1', 'QA5-003': '', 'QA5-004': ''}
A_EXPECTED = {'QA5-001': 'A-uno', 'QA5-002': '', 'QA5-003': 'A-tres', 'QA5-004': ''}


@pytest.mark.parametrize('who,store,expected,column', [
    ('chief', None, CENTRAL_EXPECTED, 'central'),
    ('chief', 'central', CENTRAL_EXPECTED, 'central'),
    ('central_keeper', None, CENTRAL_EXPECTED, 'central'),
    ('chief', 'a', A_EXPECTED, 'site'),
    ('keeper_a', None, A_EXPECTED, 'site'),
])
def test_screen_and_excel_agree_item_by_item(who, store, expected, column, catalog):
    client = client_for(catalog[who])
    params = {'warehouse': catalog[store].pk} if store else {}

    def from_json(path, key, **extra):
        body = ok(client.get(API + path, {**params, **extra}))
        rows = body['results'] if isinstance(body, dict) else body
        return {r['product_code']: r[key] for r in rows}

    assert from_json('inventory/', 'scope_location') == expected
    assert from_json('inventory/', 'scope_location', no_page='true') == expected
    assert from_json('inventory/movement-summary/', 'scope_location') == expected
    assert from_json('inventory/movement-summary/', 'scope_location', no_page='true') == expected

    inventory = sheet_records(client.get(f'{API}inventory/export/', params))
    summary = sheet_records(client.get(f'{API}inventory/movement-summary/export/', params))
    for records, code_key, central_key, site_key in (
        (inventory, 'Código', 'Ubicación', 'Ubicación en obra'),
        (summary, 'ITEM', 'LOCACIÓN', 'UBICACIÓN EN OBRA'),
    ):
        used, unused = (site_key, central_key) if column == 'site' else (central_key, site_key)
        assert {r[code_key]: r[used] or '' for r in records} == expected
        assert not any(r[unused] for r in records)


# ---------------------------------------------------------------------------
# The calls of frontend/src/api/almacen.js
# ---------------------------------------------------------------------------

def test_set_item_location_as_the_cell_sends_it(world):
    client = client_for(world['keeper_a'])
    url = f'{API}inventory/{world["item"].pk}/set-location/'
    for text in ('Estante 3', ''):
        body = ok(client.post(url, {'location': text, 'warehouse': world['a'].pk}, format='json'))
        assert set(body) == {'inventory', 'warehouse', 'location'}
        assert set(body['warehouse']) == REF_KEYS
        assert body['location'] == text


def test_register_entry_batch_as_the_entry_screen_sends_it(world):
    client = client_for(world['keeper_a'])
    body = ok(client.post(f'{API}movements/batch-entry/', {
        'items': [{'inventory': world['item'].pk, 'quantity': 2, 'location': 'Patio'}],
        'source_type': 'PURCHASE', 'movement_date': '2026-10-05', 'warehouse': world['a'].pk,
    }, format='json'), 201)
    assert body['id'] and body['group_number']
    # The catalog the form reloads afterwards (ItemCombobox reads scope_location).
    catalog = ok(client.get(f'{API}inventory/', {'no_page': 'true', 'warehouse': world['a'].pk}))
    assert [(i['scope_location'], i['scope_stock']) for i in catalog] == [('Patio', '2.000')]


def test_inventory_list_detail_and_kardex_as_the_screens_call_them(world):
    ok(enter(world['keeper_a'], world['a'], line(world['item'], location='Patio')), 201)
    client, scope = client_for(world['keeper_a']), {'warehouse': world['a'].pk}

    listed = ok(client.get(f'{API}inventory/', {'page': 1, 'page_size': 25, 'search': 'Pat', **scope}))
    (row,) = listed['results']
    detail = ok(client.get(f'{API}inventory/{world["item"].pk}/', scope))
    kardex = ok(client.get(f'{API}inventory/{world["item"].pk}/kardex/', scope))
    for item in (row, detail, kardex['item']):
        assert item['scope_location'] == 'Patio'
        (stock,) = item['stocks']
        assert stock['site_location'] == 'Patio' and stock['id']
        assert (stock['quantity'], stock['warehouse']['name']) == ('5.000', world['a'].name)
    assert [m['warehouse']['name'] for m in kardex['movements']] == [world['a'].name]


def test_with_all_warehouses_the_kardex_labels_each_row_and_stock(catalog):
    body = ok(client_for(catalog['chief']).get(f'{API}inventory/{catalog["item"].pk}/kardex/'))
    names = {catalog[x].name for x in ('central', 'a', 'b')}
    assert {m['warehouse']['name'] for m in body['movements']} == names
    assert {(s['warehouse']['name'], s['site_location']) for s in body['item']['stocks']} == {
        (catalog['central'].name, ''), (catalog['a'].name, 'A-uno'), (catalog['b'].name, 'B-uno'),
    }


def test_movement_summary_and_voucher_as_the_screens_read_them(world):
    ok(enter(world['keeper_a'], world['a'], line(world['item'], location='Patio')), 201)
    client = client_for(world['keeper_a'])
    units = ok(client.get(f'{API}inventory/movement-summary/', {'page_size': 1, 'warehouse': world['a'].pk}))
    assert units['meta']['totals']['closing'] == 5
    assert (units['results'][0]['scope_location'], units['results'][0]['location']) == ('Patio', '')

    movement = InventoryMovement.objects.get()
    voucher = ok(client.get(f'{API}movements/{movement.pk}/voucher/'))
    assert voucher['warehouse']['name'] == world['a'].name
    assert [set(i) for i in voucher['items']] == [{'product_code', 'description', 'unit', 'quantity'}]


def test_a_voucher_without_the_foreign_key_still_names_the_warehouse(world):
    ok(enter(world['keeper_a'], world['a'], line(world['item'])), 201)
    InventoryMovement.objects.update(warehouse_obj=None)
    movement = InventoryMovement.objects.get()
    voucher = ok(client_for(world['chief']).get(f'{API}movements/{movement.pk}/voucher/'))
    assert voucher['warehouse']['name'] == world['a'].name


def test_a_warehouse_name_with_control_characters_does_not_break_the_documents(world):
    ok(enter(world['keeper_a'], world['a'], line(world['item'])), 201)
    Warehouse.objects.filter(pk=world['a'].pk).update(name='Obra\x01 <b>')
    client = client_for(world['keeper_a'])
    for path, params in (
        ('inventory/export/', {}), ('movements/export/', {}),
        ('movements/export/', {'layout': 'excel_pcc'}),
        ('inventory/movement-summary/export/', {'include_movements': 'true'}),
    ):
        assert 'Obra <b>' in text_of(ok_raw(client.get(API + path, params))), path
    movement = InventoryMovement.objects.get()
    ok_raw(client.get(f'{API}movements/{movement.pk}/pdf/'))
    ok_raw(client.get(f'{API}movements/groups/{movement.group_id}/pdf/'))


# ---------------------------------------------------------------------------
# Query counts with a store in scope (the branch that reads the free text)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path,params', [
    ('inventory/', {}),
    ('inventory/', {'no_page': 'true'}),
    ('inventory/', {'search': 'R'}),
    ('inventory/export/', {}),
    ('inventory/movement-summary/', {}),
    ('inventory/movement-summary/', {'no_page': 'true'}),
    ('inventory/movement-summary/export/', {'include_movements': 'true'}),
    ('movements/export/', {}),
    ('movements/export/', {'layout': 'excel_pcc'}),
])
def test_reads_of_a_store_do_not_query_per_item(path, params, world):
    keeper = world['keeper_a']

    def add(start, count):
        for n in range(start, start + count):
            item = Inventory.objects.create(product_code=f'R{n:03d}', description='X', unit='KG')
            ok(enter(keeper, world['a'], line(item, location=f'R{n}')), 201)
            ok(leave(keeper, world['a'], item), 201)

    def queries():
        with CaptureQueriesContext(connection) as captured:
            ok_raw(client_for(keeper).get(API + path, params))
        return len(captured)

    add(0, 2)
    before = queries()
    add(2, 8)
    assert queries() == before


# ---------------------------------------------------------------------------
# Re-importing into the Central what a store exported
# ---------------------------------------------------------------------------

def import_into_central(world, path, params, mutate=None):
    """Export as the keeper of A and upload it to the import of the Central."""
    content = ok_raw(client_for(world['keeper_a']).get(API + path, params)).content
    if mutate:
        content = mutate(content)
    central = client_for(world['central_keeper'])
    return central, ok(upload(central, content), 201)


def locations_after_reimport(world, path, params, mutate):
    central, preview = import_into_central(world, path, params, mutate)
    ok(confirm(central, preview))
    return dict(Inventory.objects.values_list('product_code', 'location'))


def drop_warehouse_column(content: bytes) -> bytes:
    """A store export without what identifies it: the column guard stays on its own."""
    book = openpyxl.load_workbook(io.BytesIO(content))
    for sheet in book.worksheets:
        sheet.delete_cols([c.value for c in sheet[1]].index('ALMACÉN') + 1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def move_site_text_to_location(content: bytes) -> bytes:
    """What the export would look like if the store's text went in LOCACIÓN."""
    book = openpyxl.load_workbook(io.BytesIO(content))
    for sheet in book.worksheets:
        header = [c.value for c in sheet[1]]
        source, target = header.index('UBICACIÓN EN OBRA'), header.index('LOCACIÓN')
        for row in sheet.iter_rows(min_row=2):
            row[target].value = row[source].value
    out = io.BytesIO()
    book.save(out)
    return drop_warehouse_column(out.getvalue())


SUMMARY_EXPORT = ('inventory/movement-summary/export/', {'include_movements': 'true'})


@pytest.fixture
def placeable_in_store(world, import_throttle_isolated):
    """An item without a Central position whose store text is a valid Central one."""
    item = Inventory.objects.create(product_code='QA5-009', description='PALA', unit='EA')
    ok(enter(world['keeper_a'], world['a'], line(item, location='A1-1')), 201)
    return world


def test_the_export_of_a_store_cannot_be_imported_into_the_central(placeable_in_store):
    before = snapshot_database()
    central, preview = import_into_central(placeable_in_store, *SUMMARY_EXPORT)

    assert preview['can_confirm'] is False
    response = confirm(central, preview)
    assert (response.status_code, response.json()['code']) == (400, 'blockers')
    assert response.json()['problems'][0]['code'] == 'ALMACEN_NO_CENTRAL'
    assert snapshot_database() == before


def test_the_store_text_is_never_proposed_as_a_central_location(placeable_in_store):
    locations = locations_after_reimport(placeable_in_store, *SUMMARY_EXPORT, drop_warehouse_column)
    assert locations == {'QA5-001': CENTRAL_POSITION, 'QA5-009': ''}


def test_the_reimport_check_would_notice_a_location_in_the_central_column(placeable_in_store):
    locations = locations_after_reimport(
        placeable_in_store, *SUMMARY_EXPORT, mutate=move_site_text_to_location,
    )
    assert locations['QA5-009'] == 'A1-1'
