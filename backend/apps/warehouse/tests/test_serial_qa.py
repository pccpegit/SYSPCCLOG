"""
SYSPCC-051 (QA): who may set a serial (the 13 roles), the single-unit rule on the paths
``test_serial_numbers.py`` does not walk, and the exact filter with non-ASCII text. Invented data.
"""
from decimal import Decimal

import pytest
from django.db import connection

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.rq.tests.catalog_fixtures import make_item as make_line, ops_rq  # noqa: F401
from apps.warehouse.models import Inventory, InventoryStock

from .conftest import client_for, make_user
from .transfer_world import BASE, URL, build_world, load, payload

pytestmark = pytest.mark.django_db

ITEMS = f'{BASE}inventory/'

CREATORS = {
    'CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE', 'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR',
    'LOGISTICS_CHIEF',
}
# The catalog is shared: editing takes operating the Central.
EDITORS = CREATORS - {'SITE_WAREHOUSE'}


@pytest.fixture
def world():
    return build_world()


@pytest.fixture
def drill(db):
    return Inventory.objects.create(
        product_code='QA-EQ', description='TALADRO DE PRUEBA', unit='UND', serial_number='SN-QA',
    )


def test_the_matrix_covers_the_thirteen_roles():
    assert len(RoleChoices.values) == 13


def actor(role, project):
    return make_user(f'role_{role.lower()}', role, project if role == 'SITE_WAREHOUSE' else None)


@pytest.mark.parametrize('role', RoleChoices.values)
def test_who_may_create_an_item_with_serial(role, project, central_store):
    response = client_for(actor(role, project)).post(ITEMS, {
        'product_code': 'QA-NEW', 'description': 'EQUIPO NUEVO', 'unit': 'UND',
        'item_type': 'EQUIPMENT', 'serial_number': 'SN-NEW',
    }, format='json')
    if role in CREATORS:
        assert response.status_code == 201, response.content
        assert Inventory.objects.get(product_code='QA-NEW').serial_number == 'SN-NEW'
    else:
        assert response.status_code == 403, response.content
        assert not Inventory.objects.exists()


@pytest.mark.parametrize('role', RoleChoices.values)
def test_who_may_change_or_remove_a_serial(role, project, central_store, drill):
    client = client_for(actor(role, project))
    for value in ('SN-OTRA', ''):
        drill.serial_number = 'SN-QA'
        drill.save(update_fields=['serial_number'])
        response = client.patch(f'{ITEMS}{drill.pk}/', {'serial_number': value}, format='json')
        drill.refresh_from_db()
        if role in EDITORS:
            assert response.status_code == 200, response.content
            assert drill.serial_number == value
        else:
            assert response.status_code == 403, response.content
            assert drill.serial_number == 'SN-QA'
            if role == 'SITE_WAREHOUSE':
                assert response.json()['code'] == 'CATALOG_FORBIDDEN'


def test_superuser_without_role_has_no_bypass(superuser, central_store, drill):
    client = client_for(superuser)
    assert client.patch(f'{ITEMS}{drill.pk}/', {'serial_number': 'X'}).status_code == 403
    assert client.post(ITEMS, {'product_code': 'QA-S', 'description': 'x', 'unit': 'UND',
                               'serial_number': 'X'}).status_code == 403
    drill.refresh_from_db()
    assert drill.serial_number == 'SN-QA' and Inventory.objects.count() == 1


@pytest.mark.parametrize('method, url', [
    ('post', ITEMS), ('patch', f'{ITEMS}1/'), ('get', f'{ITEMS}?serial_number=SN'),
])
def test_anonymous_gets_401(api_client, method, url):
    assert getattr(api_client, method)(url, {}).status_code == 401


# ---------------------------------------------------------------------------
# One unit: remaining paths
# ---------------------------------------------------------------------------

def units(item):
    return sum(
        (r.quantity for r in InventoryStock.objects.filter(inventory=item)), Decimal('0'))


def batch_entry(world, source, *lines, warehouse=None):
    return client_for(world.chief).post(f'{BASE}movements/batch-entry/', {
        'warehouse': (warehouse or world.central).pk, 'source_type': source,
        'items': [{'inventory': item.pk, 'quantity': q} for item, q in lines],
    }, format='json')


def test_floor_transfer_entry_cannot_duplicate_the_equipment(world, drill):
    """In the Central, TRANSFER_IN is a plain entry: it adds units like any other."""
    load(world, world.central, drill, 1)
    response = batch_entry(world, 'TRANSFER_IN', (drill, '1'))
    assert response.status_code == 409, response.content
    assert response.json()['code'] == 'SERIALIZED_ITEM_SINGLE_UNIT'
    assert units(drill) == 1


def test_two_halves_are_not_one_equipment(world):
    cable = world.cable
    cable.serial_number = 'C-QA'
    cable.save()
    response = batch_entry(world, 'PURCHASE', (cable, '0.5'), (cable, '0.5'))
    assert response.status_code == 400, response.content
    assert units(cable) == 0


@pytest.mark.parametrize('call', ['exit', 'transfer'])
def test_a_fraction_of_an_equipment_cannot_leave(world, call):
    cable = world.cable
    load(world, world.central, cable, 1)
    cable.serial_number = 'C-QA'
    cable.save()
    if call == 'exit':
        response = client_for(world.chief).post(f'{BASE}movements/exit/', {
            'inventory': cable.pk, 'quantity': '0.5', 'warehouse': world.central.pk,
            'destination_type': 'PROJECT', 'destination_detail': 'Frente',
        }, format='json')
    else:
        response = client_for(world.chief).post(
            URL, payload(world.central, world.a, (cable, '0.5')), format='json')
    assert response.status_code == 400, response.content
    assert units(cable) == 1


@pytest.mark.parametrize('how', ['deliver', 'dispatch'])
def test_a_fraction_of_an_equipment_cannot_leave_for_a_request(world, ops_rq, how):  # noqa: F811
    cable = world.cable        # unit M: only the serial makes it indivisible
    load(world, world.central, cable, 1)
    cable.serial_number = 'C-QA'
    cable.save()
    ops_rq.status = RQStatusChoices.IN_STOCK
    ops_rq.save(update_fields=['status'])
    line = make_line(ops_rq, 1, quantity='0.5', unit='M', inventory_item=cable, confirmed=True)
    client = client_for(world.central_keeper)
    if how == 'deliver':
        response = client.post(
            f'{BASE}pending-requests/{ops_rq.pk}/deliver/',
            {'lines': [{'request_item_id': line.pk, 'quantity': '0.5'}]}, format='json',
        )
    else:
        response = client.post(
            f'/api/v1/requests/{ops_rq.pk}/action/',
            {'action': 'DISPATCHED', 'acting_role': 'CENTRAL_WAREHOUSE'}, format='json',
        )
    assert response.status_code < 500, response.content
    assert units(cable) == 1


@pytest.mark.xfail(
    not connection.vendor == 'postgresql', strict=True,
    reason='SQLite compares case only for ASCII: Ñ and accents do not fold (dev engine only)',
)
def test_serial_filter_ignores_case_of_non_ascii_letters(world):
    Inventory.objects.create(
        product_code='QA-N', description='x', unit='UND', serial_number='ÑANDÚ-É1')
    rows = client_for(world.chief).get(ITEMS, {'serial_number': 'ñandú-é1'}).json()['results']
    assert [r['product_code'] for r in rows] == ['QA-N']


def test_serial_filter_does_not_strip_accents(world):
    Inventory.objects.create(
        product_code='QA-N', description='x', unit='UND', serial_number='ÑANDÚ-1')
    rows = client_for(world.chief).get(ITEMS, {'serial_number': 'NANDU-1'}).json()['results']
    assert rows == []


def test_two_items_may_share_a_serial(world, drill):
    response = client_for(world.chief).post(ITEMS, {
        'product_code': 'QA-EQ2', 'description': 'OTRA MARCA', 'unit': 'UND',
        'serial_number': 'SN-QA',
    }, format='json')
    assert response.status_code == 201, response.content
    rows = client_for(world.chief).get(ITEMS, {'serial_number': 'sn-qa'}).json()['results']
    assert sorted(r['product_code'] for r in rows) == ['QA-EQ', 'QA-EQ2']
