"""
SYSPCC-045 (second round): picking and RQ deliveries are of who operates the Central; editing or
deleting the shared catalog too; and the positions of the Central are not shown to a site keeper.
"""
import io

import openpyxl
import pytest
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, InventoryStock
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
ROLES = [
    RoleChoices.CENTRAL_WAREHOUSE, RoleChoices.SITE_WAREHOUSE, RoleChoices.LOGISTICS_COORDINATOR,
    RoleChoices.LOGISTICS_SUPERVISOR, RoleChoices.LOGISTICS_CHIEF,
]
OPERATE_CENTRAL = set(ROLES) - {RoleChoices.SITE_WAREHOUSE}


@pytest.fixture
def own_project(central_store):
    project = Project.objects.create(code='PRY-CAT', name='Proyecto Catálogo')
    resolve_legacy_warehouse('SITE', project)
    return project


def user_of(role, project):
    return make_user(f'u_{role.lower()}', role, project=project if role == RoleChoices.SITE_WAREHOUSE else None)


@pytest.fixture
def located_item(own_project):
    item = Inventory.objects.create(
        product_code='EPP000900', description='CASCO', unit='EA', location='B3-2', floor=1, min_stock=2,
    )
    InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', quantity=5)
    InventoryStock.objects.create(inventory=item, warehouse_type='SITE', project=own_project, quantity=7)
    return item


# ---------------------------------------------------------------------------
# Picking, deliveries and reversals
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('method,path', [
    ('get', 'pending-requests/{rq}/picking/'),
    ('post', 'pending-requests/{rq}/deliver/'),
    ('post', 'pending-requests/{rq}/deliveries/1/reverse/'),
])
def test_a_site_keeper_never_reaches_the_attention_of_an_rq(method, path, own_project):
    client = client_for(user_of(RoleChoices.SITE_WAREHOUSE, own_project))
    for rq_id in (1, 999999):          # the same answer whether the RQ exists or not
        response = getattr(client, method)(API + path.format(rq=rq_id), {}, format='json')
        assert (response.status_code, response.json()['code']) == (403, 'CENTRAL_ONLY')
        assert 'Almacén Central' in response.json()['detail']


@pytest.mark.parametrize('role', sorted(OPERATE_CENTRAL))
def test_who_operates_the_central_reaches_the_picking(role, own_project):
    response = client_for(user_of(role, own_project)).get(API + 'pending-requests/999999/picking/')
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Shared catalog
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_scope_says_who_manages_the_catalog(role, own_project):
    body = client_for(user_of(role, own_project)).get(API + 'scope/').json()
    assert body['can_manage_catalog'] is (role in OPERATE_CENTRAL)


@pytest.mark.parametrize('role', ROLES)
def test_every_role_creates_items_only_central_operators_edit_or_delete_them(role, own_project, located_item):
    client = client_for(user_of(role, own_project))
    created = client.post(
        API + 'inventory/', {'product_code': 'NEW-1', 'description': 'NUEVO', 'unit': 'EA'}, format='json',
    )
    assert created.status_code == 201, created.content

    url = f'{API}inventory/{located_item.pk}/'
    new_item = Inventory.objects.get(product_code='NEW-1')
    responses = [
        client.patch(url, {'min_stock': '9'}, format='json'),
        client.put(url, {'product_code': 'EPP000900', 'description': 'CASCO 2', 'unit': 'EA'}, format='json'),
        client.delete(f'{API}inventory/{new_item.pk}/'),
    ]
    if role in OPERATE_CENTRAL:
        assert [r.status_code for r in responses] == [200, 200, 204], [r.content for r in responses]
    else:
        assert [(r.status_code, r.json()['code']) for r in responses] == [(403, 'CATALOG_FORBIDDEN')] * 3
        located_item.refresh_from_db()
        assert (located_item.description, located_item.min_stock) == ('CASCO', 2)
        assert Inventory.objects.filter(pk=new_item.pk).exists()


# ---------------------------------------------------------------------------
# Positions of the Central
# ---------------------------------------------------------------------------

def sheet_text(response):
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    return ' '.join(str(c.value) for ws in book for row in ws.iter_rows() for c in row if c.value is not None)


@pytest.mark.parametrize('role', ROLES)
def test_central_positions_are_only_for_who_reaches_the_central(role, own_project, located_item):
    client = client_for(user_of(role, own_project))
    visible = role in OPERATE_CENTRAL
    client.post(API + 'movements/batch-entry/', {
        'warehouse': 'CENTRAL' if visible else 'SITE', 'source_type': 'PURCHASE',
        'movement_date': timezone.localdate().isoformat(),
        'items': [{'inventory': located_item.pk, 'quantity': 1}],
    }, format='json')

    rows = [
        client.get(API + 'inventory/').json()['results'][0],
        client.get(f'{API}inventory/{located_item.pk}/').json(),
        client.get(f'{API}inventory/{located_item.pk}/kardex/').json()['item'],
        client.get(API + 'inventory/movement-summary/').json()['results'][0],
        client.get(API + 'inventory/check-stock/?descriptions=CASCO').json()[0],
    ]
    for row in rows:
        assert ('B3-2' in str(row.get('location'))) is visible, row
        assert (row['floor'] == 1) is visible, row
    for url in (
        'inventory/export/', 'inventory/movement-summary/export/?include_movements=true',
        'movements/export/?layout=excel_pcc',
    ):
        response = client.get(API + url)
        assert response.status_code == 200
        assert ('B3-2' in sheet_text(response)) is visible, url
    # Filtering by position must not work as an oracle either.
    assert client.get(API + 'inventory/?floor=2').json()['count'] == (0 if visible else 1)
