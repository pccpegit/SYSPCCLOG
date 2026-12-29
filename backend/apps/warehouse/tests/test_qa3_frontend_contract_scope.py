"""
SYSPCC-045 · QA: the requests ``frontend/src/api/almacen.js`` makes, with the exact parameters the
screens send, and the fields those screens read.
"""
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
REF_KEYS = {'id', 'code', 'name', 'kind'}
SCOPE_KEYS = {'id', 'code', 'name', 'kind', 'project', 'is_active', 'can_operate'}


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db, central_store):
    project = Project.objects.create(code='PRY-CT', name='Proyecto Contrato')
    keeper = make_user('ct_keeper', RoleChoices.SITE_WAREHOUSE, project=project)
    return {
        'project': project,
        'store': resolve_legacy_warehouse('SITE', project),
        'central': central_store,
        'keeper': client_for(keeper),
        'keeper_user': keeper,
        'central_keeper': client_for(make_user('ct_central', RoleChoices.CENTRAL_WAREHOUSE)),
        'chief': client_for(make_user('ct_chief', RoleChoices.LOGISTICS_CHIEF)),
        'item': Inventory.objects.create(
            product_code='CT-001', description='CASCO', unit='EA', category='EPP',
        ),
    }


def ok(response, status=200):
    assert response.status_code == status, (response.status_code, response.content[:300])
    return response.json() if 'json' in response.headers.get('Content-Type', '') else response


def test_scope_and_me_give_what_the_provider_and_the_hooks_read(world):
    body = ok(world['keeper'].get(API + 'scope/'))
    assert set(body) == {
        'warehouses', 'default_warehouse_id', 'can_view_all', 'can_manage_warehouses', 'can_manage_catalog',
    }
    (store,) = body['warehouses']
    assert set(store) == SCOPE_KEYS
    assert body['default_warehouse_id'] == store['id'] == world['store'].pk
    assert store['project'] == {'id': world['project'].pk, 'code': 'PRY-CT', 'name': 'Proyecto Contrato'}
    # useCanHandToPerson compares `user_roles[].project` of /users/me/ with `project.id` of scope/.
    me = ok(world['keeper'].get('/api/v1/users/me/'))
    assert [(r['role'], r['project']) for r in me['user_roles']] == [('SITE_WAREHOUSE', store['project']['id'])]


def test_warehouses_list_pagination_matches_the_screen_page_size(world):
    for n in range(26):
        resolve_legacy_warehouse('SITE', Project.objects.create(code=f'P{n:02d}', name=f'Obra {n:02d}'))
    first = ok(world['chief'].get(API + 'warehouses/', {'page': 1}))
    assert (first['count'], len(first['results'])) == (28, 25)        # AlmacenesPage PAGE_SIZE = 25
    second = ok(world['chief'].get(API + 'warehouses/', {'page': 2}))
    assert len(second['results']) == 3 and second['next'] is None
    assert first['results'][0]['kind'] == 'CENTRAL'
    assert set(first['results'][1]) == SCOPE_KEYS | {
        'items_with_stock', 'created_at', 'receives_request_deliveries',
    }


def test_warehouse_administration_calls(world):
    new = Project.objects.create(code='PRY-NEW', name='Nuevo')
    named = Project.objects.create(code='PRY-NAMED', name='Con nombre')
    chief = world['chief']
    available = ok(chief.get(API + 'warehouses/available-projects/'))
    assert isinstance(available, list) and {'id', 'code', 'name'} == set(available[0])
    created = ok(chief.post(API + 'warehouses/', {'project': new.pk}, format='json'), 201)
    assert created['name'] == 'Almacén de Obra – Nuevo'
    ok(chief.post(API + 'warehouses/', {'project': named.pk, 'name': 'Mi almacén'}, format='json'), 201)
    url = f'{API}warehouses/{created["id"]}/'
    assert ok(chief.patch(url, {'name': 'Obra Norte'}, format='json'))['name'] == 'Obra Norte'
    assert ok(chief.patch(url, {'is_active': False}, format='json'))['is_active'] is False
    assert ok(chief.patch(url, {'is_active': True}, format='json'))['is_active'] is True
    # CreateDialog reads the field errors from `detail.{project,name}`.
    for body, field in (({'project': 999999}, 'project'), ({'project': new.pk, 'name': 'x' * 201}, 'name')):
        error = ok(chief.post(API + 'warehouses/', body, format='json'), 400)
        assert field in error['detail'], error


def test_a_new_site_store_gets_the_whole_catalog_with_scope_stock_zero(world):
    pk = world['store'].pk
    listed = ok(world['keeper'].get(API + 'inventory/', {'no_page': 'true', 'warehouse': pk}))
    assert isinstance(listed, list)                                  # Entrada / Salida / Cambio de piso
    assert [(i['product_code'], i['scope_stock'], i['stocks']) for i in listed] == [('CT-001', '0.000', [])]
    page = ok(world['keeper'].get(API + 'inventory/', {'page': 1, 'page_size': 25, 'warehouse': pk}))
    assert page['count'] == 1 and page['results'][0]['scope_stock'] == '0.000'
    assert ok(world['keeper'].get(API + 'inventory/categories/')) == ['EPP']


def test_the_counter_flow_of_a_site_keeper_with_the_screen_payloads(world):
    """Entrada, Salida (proyecto), entrega de EPP, then every read of the query screens."""
    keeper, pk, item = world['keeper'], world['store'].pk, world['item'].pk
    day = timezone.localdate().isoformat()

    entry = ok(keeper.post(API + 'movements/batch-entry/', {
        'warehouse': pk, 'movement_date': day, 'source_type': 'PURCHASE',
        'items': [{'inventory': item, 'quantity': 10}],
    }, format='json'), 201)
    exit_ = ok(keeper.post(API + 'movements/batch-exit/', {
        'warehouse': pk, 'movement_date': day, 'destination_type': 'PROJECT', 'destination_detail': 'Frente',
        'items': [{'inventory': item, 'quantity': 2}],
    }, format='json'), 201)
    epp = ok(keeper.post(API + 'movements/epp-delivery/', {
        'warehouse': pk, 'movement_date': day, 'recipient': {'name': 'Persona Prueba'},
        'items': [{'inventory': item, 'quantity': 1}],
    }, format='json'), 201)
    for group in (entry, exit_, epp):
        assert set(group['warehouse']) == REF_KEYS and group['warehouse']['id'] == pk, group
        assert group['warehouse_code'] == 'SITE'
        assert group['group_number'] and group['id']
    assert exit_['internal_guide_number'].startswith('GR-') and epp['internal_guide_number'].startswith('GR-')

    scoped = {'warehouse': pk}
    detail = ok(keeper.get(f'{API}inventory/{item}/', scoped))
    assert Decimal(detail['scope_stock']) == 7
    assert [s['warehouse']['name'] for s in detail['stocks']] == [world['store'].name]
    kardex = ok(keeper.get(f'{API}inventory/{item}/kardex/', scoped))
    assert kardex['closing_stock'] == 7 and Decimal(kardex['item']['scope_stock']) == 7
    assert ok(keeper.get(API + 'inventory/summary/', scoped))['total_units'] == 7
    movements = ok(keeper.get(API + 'movements/', {'page': 1, 'page_size': 25, **scoped}))
    assert movements['count'] == 3
    assert {m['warehouse']['name'] for m in movements['results']} == {world['store'].name}
    voucher = ok(keeper.get(f"{API}movements/{movements['results'][0]['id']}/voucher/", scoped))
    assert set(voucher['warehouse']) == REF_KEYS and voucher['warehouse_code'] == 'SITE'
    pdf = keeper.get(f"{API}movements/groups/{epp['id']}/pdf/", scoped)
    assert pdf.status_code == 200 and pdf.headers['Content-Type'] == 'application/pdf'
    summary = ok(keeper.get(API + 'inventory/movement-summary/', {'page': 1, **scoped}))
    assert summary['meta']['totals']['closing'] == 7
    for url, params in (
        ('inventory/export/', {'search': 'CASCO'}),
        ('inventory/movement-summary/export/', {'include_movements': 'true'}),
        ('movements/export/', {'layout': 'excel_pcc'}),
        ('movements/export/', {}),
    ):
        response = keeper.get(API + url, {**params, **scoped})
        assert response.status_code == 200 and 'spreadsheet' in response.headers['Content-Type'], url


def test_pending_requests_calls_of_a_site_keeper(world):
    for url in ('pending-requests/list/', 'pending-requests/count/'):
        ok(world['keeper'].get(API + url, {'page': 1}))
    assert ok(world['keeper'].get(API + 'pending-requests/deliverable/', {'page': 1}))['results'] == []
