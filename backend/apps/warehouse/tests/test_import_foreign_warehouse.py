"""
SYSPCC-046: the Excel import is only for the Central. A workbook exported from another warehouse
(column ALMACÉN) is refused at preview and cannot be confirmed.
"""
import io
from unittest import mock

import openpyxl
import pytest

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, Warehouse
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user
from .qa_support import (  # noqa: F401  (fixture)
    IMPORTS,
    confirm,
    import_throttle_isolated,
    snapshot_database,
    upload,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('import_throttle_isolated')]

API = '/api/v1/warehouse/'
SUMMARY = ('inventory/movement-summary/export/', {})
FULL_SUMMARY = ('inventory/movement-summary/export/', {'include_movements': 'true'})
SHEETS = ('movements/export/', {'layout': 'excel_pcc'})
ONLY_CENTRAL = 'La importación de Excel es solo para el Almacén Central.'


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(central_store):
    project = Project.objects.create(code='PRY-A', name='Proyecto A')
    return {
        'central': central_store,
        'store': resolve_legacy_warehouse('SITE', project),
        'chief': client_for(make_user('chief', RoleChoices.LOGISTICS_CHIEF)),
        'item': Inventory.objects.create(product_code='MAT-001', description='CEMENTO', unit='KG'),
    }


def move(world, warehouse, kind='entry', quantity=5):
    body = {'warehouse': warehouse.pk, 'items': [{'inventory': world['item'].pk, 'quantity': quantity}]}
    if kind == 'entry':
        body['source_type'] = 'PURCHASE'
    else:
        body.update(destination_type='PROJECT', destination_detail='Frente 1')
    response = world['chief'].post(f'{API}movements/batch-{kind}/', body, format='json')
    assert response.status_code == 201, response.data


def export(world, path, params, warehouse=None) -> bytes:
    if warehouse is not None:
        params = {**params, 'warehouse': warehouse.pk}
    response = world['chief'].get(API + path, params)
    assert response.status_code == 200
    return response.content


def preview_of(world, data: bytes) -> tuple:
    response = upload(world['chief'], data)
    assert response.status_code == 201, response.data
    preview = response.json()
    listing = world['chief'].get(f"{IMPORTS}{preview['id']}/problems/").json()
    return preview, listing['results']


def assert_refused(world, data: bytes, origin: str):
    before = snapshot_database()
    preview, problems = preview_of(world, data)

    assert preview['can_confirm'] is False
    assert [(p['code'], p['severity'], p['message']) for p in problems if p['severity'] == 'blocker'] == [
        ('ALMACEN_NO_CENTRAL', 'blocker', f'{origin} {ONLY_CENTRAL}'),
    ]
    # Nothing was planned.
    assert preview['summary']['catalog']['new'] == 0
    assert preview['summary']['catalog_source'] is None
    response = confirm(world['chief'], preview, project_map={})
    assert (response.status_code, response.json()['code']) == (400, 'blockers')
    assert snapshot_database() == before


def assert_accepted(world, data: bytes) -> dict:
    preview, problems = preview_of(world, data)
    assert 'ALMACEN_NO_CENTRAL' not in {p['code'] for p in problems}
    return preview


def rewrite(data: bytes, change) -> bytes:
    book = openpyxl.load_workbook(io.BytesIO(data))
    for sheet in book.worksheets:
        change(sheet, [c.value for c in sheet[1]].index('ALMACÉN') + 1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.mark.parametrize('path,params', [SUMMARY, FULL_SUMMARY])
def test_a_store_export_is_refused(path, params, world):
    move(world, world['store'])
    data = export(world, path, params, world['store'])
    assert_refused(world, data, 'Este libro se exportó del almacén «Almacén de Obra – Proyecto A».')


def test_the_movement_sheets_of_a_store_are_refused(world):
    move(world, world['store'])
    preview, problems = preview_of(world, export(world, *SHEETS, warehouse=world['store']))
    assert preview['can_confirm'] is False
    [message] = [p['message'] for p in problems if p['code'] == 'ALMACEN_NO_CENTRAL']
    assert message == f'Este libro se exportó del almacén «Almacén de Obra – Proyecto A». {ONLY_CENTRAL}'


def test_the_summary_of_all_warehouses_is_refused_even_with_only_central_figures(world):
    move(world, world['central'])
    assert_refused(
        world, export(world, *SUMMARY),
        'Este libro suma «Todos los almacenes». Expórtelo eligiendo el Almacén Central.',
    )


def test_movement_sheets_of_all_warehouses_are_judged_row_by_row(world):
    move(world, world['central'])
    assert_accepted(world, export(world, *SHEETS))

    move(world, world['store'])
    preview, problems = preview_of(world, export(world, *SHEETS))
    assert preview['can_confirm'] is False
    assert any('Almacén de Obra – Proyecto A' in p['message'] for p in problems)


@pytest.mark.parametrize('path,params', [SUMMARY, FULL_SUMMARY, SHEETS])
def test_a_central_export_is_planned_as_without_the_column(path, params, world):
    move(world, world['central'])
    move(world, world['central'], 'exit', 2)
    data = export(world, path, params, world['central'])

    with_column = assert_accepted(world, data)
    without = assert_accepted(world, rewrite(data, lambda ws, col: ws.delete_cols(col)))

    assert with_column['summary'] == without['summary']
    assert with_column['can_confirm'] == without['can_confirm']


def test_a_renamed_central_is_still_the_central(world):
    move(world, world['central'])
    old = export(world, *FULL_SUMMARY, warehouse=world['central'])
    Warehouse.objects.filter(pk=world['central'].pk).update(name='Central Lurín')
    assert_accepted(world, export(world, *FULL_SUMMARY, warehouse=world['central']))
    assert_accepted(world, old)          # exported before the rename


def test_the_text_of_a_cell_is_never_echoed(world):
    move(world, world['central'])
    data = export(world, *FULL_SUMMARY, warehouse=world['central'])

    def name_a_person(sheet, column):
        for row in range(2, sheet.max_row + 1):
            sheet.cell(row, column).value = 'Quispe Mamani, Rosa Test'

    assert_refused(
        world, rewrite(data, name_a_person), 'Este libro se exportó de un almacén que no es el Central.',
    )
