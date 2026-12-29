"""SYSPCC-045 · QA: nothing that worked before broke (RQ end to end, guides, invariant, commands)."""
from decimal import Decimal
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command
from django.db.models import Sum
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import Project, UserRole
from apps.rq.tests.catalog_fixtures import make_item as make_rq_item, ops_rq  # noqa: F401 (fixture)
from apps.warehouse.models import Inventory, InventoryMovement, InventoryStock, MovementGroup, Warehouse
from apps.warehouse.services.scope import resolve_legacy_warehouse, stock_rows_q

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def stores(db, central_store):
    projects = [Project.objects.create(code=f'PRY-{x}', name=f'Proyecto {x}') for x in ('R1', 'R2')]
    return {
        'projects': projects,
        'central': central_store,
        'obra1': resolve_legacy_warehouse('SITE', projects[0]),
        'obra2': resolve_legacy_warehouse('SITE', projects[1]),
    }


def post(client, url, body, status=201):
    response = client.post(url, body, format='json')
    assert response.status_code == status, (url, response.status_code, response.content[:300])
    return response.json()


def rq_action(client, rq, action, role, status=200):
    return post(client, f'/api/v1/requests/{rq.pk}/action/', {'action': action, 'acting_role': role}, status)


def stock_in(store, item):
    total = InventoryStock.objects.filter(stock_rows_q([store]), inventory=item).aggregate(t=Sum('quantity'))['t']
    return total or Decimal('0')


def move(client, kind, store, item, quantity, **extra):
    body = {'warehouse': store.pk, 'items': [{'inventory': item.pk, 'quantity': quantity}], **extra}
    if kind == 'entry':
        body.setdefault('source_type', 'PURCHASE')
    else:
        body.setdefault('destination_type', 'PROJECT')
        body.setdefault('destination_detail', 'Frente')
    return post(client, f'{API}movements/batch-{kind}/', body)


def test_an_operations_rq_from_purchase_to_the_reception_on_site(stores, ops_rq, project):
    """Compra -> ingreso al Central -> disponibilidad -> picking -> entrega -> recepción en obra."""
    site = resolve_legacy_warehouse('SITE', project)          # the warehouse of the RQ's project
    users = {
        'logistics': make_user('e2e_log', RoleChoices.LOGISTICS_COORDINATOR),
        'central': make_user('e2e_central', RoleChoices.CENTRAL_WAREHOUSE),
        'site': make_user('e2e_site', RoleChoices.SITE_WAREHOUSE, project=project),
        'other_site': make_user('e2e_other', RoleChoices.SITE_WAREHOUSE, project=stores['projects'][0]),
    }
    clients = {name: client_for(user) for name, user in users.items()}
    item = Inventory.objects.create(product_code='E2E-1', description='CASCO', unit='EA')
    line = make_rq_item(ops_rq, 1, quantity=4, inventory_item=item, confirmed=True)
    ops_rq.status = 'PO_GENERATED'
    ops_rq.save(update_fields=['status'])
    logistics_role = RoleChoices.LOGISTICS_COORDINATOR

    rq_action(clients['logistics'], ops_rq, 'RECEIVED', logistics_role)
    assert stock_in(stores['central'], item) == 4 and stock_in(site, item) == 0
    rq_action(clients['logistics'], ops_rq, 'QUALITY_APPROVED', logistics_role)
    ops_rq.refresh_from_db()
    assert ops_rq.status == 'QUALITY_APPROVED'

    availability = clients['logistics'].get(f'/api/v1/requests/{ops_rq.pk}/stock-availability/')
    assert Decimal(availability.json()['items'][0]['available_central']) == 4
    picking = clients['central'].get(f'{API}pending-requests/{ops_rq.pk}/picking/')
    assert picking.status_code == 200, picking.content

    delivered = post(clients['logistics'], f'{API}pending-requests/{ops_rq.pk}/deliver/', {
        'lines': [{'request_item_id': line.pk, 'quantity': '4'}],
    })
    assert delivered['delivery']['dispatch_guide_number'].startswith('GR-')
    assert stock_in(stores['central'], item) == 0 and stock_in(site, item) == 0
    ops_rq.refresh_from_db()
    if ops_rq.status == 'QUALITY_APPROVED':
        rq_action(clients['logistics'], ops_rq, 'DISPATCHED', logistics_role)
        ops_rq.refresh_from_db()
    assert ops_rq.status == 'DISPATCHED_TO_SITE'

    # The keeper of the project's site finds it in "RQ pendientes" and confirms; the other one cannot.
    pending = clients['site'].get(f'{API}pending-requests/list/').json()['results']
    assert [(r['id'], r['can_act']) for r in pending] == [(ops_rq.pk, True)]
    assert clients['other_site'].get(f'{API}pending-requests/list/').json()['results'] == []
    rq_action(clients['other_site'], ops_rq, 'WAREHOUSE_RECORDS_UPDATED', RoleChoices.SITE_WAREHOUSE, status=404)
    rq_action(clients['site'], ops_rq, 'WAREHOUSE_RECORDS_UPDATED', RoleChoices.SITE_WAREHOUSE)
    ops_rq.refresh_from_db()
    assert ops_rq.status == 'DELIVERED'


def test_guides_are_one_sequence_without_gaps_across_warehouses(stores):
    client = client_for(make_user('gr_chief', RoleChoices.LOGISTICS_CHIEF))
    item = Inventory.objects.create(product_code='GR-1', description='x', unit='EA')
    targets = [stores[n] for n in ('central', 'obra1', 'obra2')]
    for store in targets:
        move(client, 'entry', store, item, 10)
    numbers = []
    for store in targets + targets:
        numbers.append(move(client, 'exit', store, item, 1, destination_detail=f'F{len(numbers)}')
                       ['internal_guide_number'])
    # A rejected exit does not burn a number.
    post(client, f'{API}movements/batch-exit/', {
        'warehouse': stores['obra1'].pk, 'items': [{'inventory': item.pk, 'quantity': 999}],
        'destination_type': 'PROJECT', 'destination_detail': 'x',
    }, status=400)
    numbers.append(move(client, 'exit', stores['obra2'], item, 1, destination_detail='last')['internal_guide_number'])
    year = timezone.localdate().year
    assert numbers == [f'GR-{year}-{n:06d}' for n in range(1, 8)]


def test_stock_is_the_net_of_the_movements_of_each_warehouse(stores):
    chief = client_for(make_user('inv_chief', RoleChoices.LOGISTICS_CHIEF))
    both = make_user('inv_site', RoleChoices.SITE_WAREHOUSE, project=stores['projects'][0])
    UserRole.objects.create(user=both, role=RoleChoices.SITE_WAREHOUSE, project=stores['projects'][1])
    keeper = client_for(both)
    items = [Inventory.objects.create(product_code=f'INV-{n}', description='x', unit='KG') for n in (1, 2)]
    steps = [
        (chief, 'entry', 'central', 0, '20'), (keeper, 'entry', 'obra1', 0, '8.500'),
        (keeper, 'entry', 'obra2', 0, '3'), (keeper, 'exit', 'obra1', 0, '1.250'),
        (chief, 'exit', 'central', 0, '5'), (chief, 'entry', 'obra2', 1, '9'),
        (keeper, 'exit', 'obra2', 1, '9'), (chief, 'exit', 'obra2', 0, '3'),
    ]
    for n, (client, kind, store, index, quantity) in enumerate(steps):
        extra = {'destination_detail': f'F{n}'} if kind == 'exit' else {}
        move(client, kind, stores[store], items[index], quantity, **extra)

    for name in ('central', 'obra1', 'obra2'):
        for item in items:
            net = sum(
                (m.quantity if m.movement_type == 'ENTRY' else -m.quantity
                 for m in InventoryMovement.objects.filter(inventory=item, warehouse_obj=stores[name])),
                Decimal('0'),
            )
            assert stock_in(stores[name], item) == net, (name, item.product_code)
    assert stock_in(stores['obra1'], items[0]) == Decimal('7.250')
    totals = keeper.get(API + 'inventory/summary/').json()['total_units']
    assert totals == 7.25


def test_the_site_alias_works_per_keeper(stores):
    item = Inventory.objects.create(product_code='AL-1', description='x', unit='EA')
    for n, project in enumerate(stores['projects']):
        keeper = client_for(make_user(f'al_{n}', RoleChoices.SITE_WAREHOUSE, project=project))
        created = post(keeper, API + 'movements/batch-entry/', {
            'warehouse': 'SITE', 'source_type': 'PURCHASE', 'items': [{'inventory': item.pk, 'quantity': n + 1}],
        })
        assert created['warehouse']['id'] == stores[f'obra{n + 1}'].pk
        read = keeper.get(API + 'inventory/', {'warehouse': 'SITE'}).json()['results'][0]
        assert read['scope_stock'] == f'{n + 1}.000'
    assert not Warehouse.objects.filter(code='SITE').exists()


# -- assign_legacy_site_warehouse ----------------------------------------------

def assign(*args):
    out = StringIO()
    call_command('assign_legacy_site_warehouse', *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def legacy_world(stores):
    legacy = resolve_legacy_warehouse('SITE')
    item = Inventory.objects.create(product_code='LG-1', description='x', unit='KG')
    InventoryStock.objects.create(
        inventory=item, warehouse=legacy, warehouse_type='SITE', quantity=Decimal('4.125'), site_location='Rack 3',
    )
    InventoryStock.objects.create(
        inventory=item, warehouse=stores['obra1'], warehouse_type='SITE', project=stores['projects'][0],
        quantity=Decimal('1'),
    )
    return item


def test_assign_keeps_the_total_and_the_location_text(stores, legacy_world):
    assign('--project', 'PRY-R1')
    (row,) = InventoryStock.objects.filter(inventory=legacy_world)
    assert (row.warehouse, row.quantity, row.site_location) == (stores['obra1'], Decimal('5.125'), 'Rack 3')


def test_assign_without_a_historical_warehouse_does_nothing(stores):
    assert 'No hay nada que asignar' in assign('--project', 'PRY-R1')
    assert not Warehouse.objects.filter(code='SITE').exists() and not MovementGroup.objects.exists()


def test_assign_refuses_a_deactivated_target(stores, legacy_world):
    Warehouse.objects.filter(pk=stores['obra1'].pk).update(is_active=False)
    with pytest.raises(CommandError):
        assign('--project', 'PRY-R1')
    assert InventoryStock.objects.filter(inventory=legacy_world).count() == 2


# -- demo data -------------------------------------------------------------------

def test_seed_screenshots_leaves_its_site_keeper_with_project_and_warehouse(db, settings):
    settings.DEBUG = True
    call_command('seed_demo', stdout=StringIO())
    call_command('seed_screenshots', stdout=StringIO())
    role = UserRole.objects.get(user__username='nmamani', role=RoleChoices.SITE_WAREHOUSE)
    assert role.project is not None
    store = Warehouse.objects.get(project=role.project, kind='PROJECT', is_active=True)
    assert InventoryStock.objects.filter(warehouse=store, quantity__gt=0).exists()
