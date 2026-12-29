"""SYSPCC-046 · QA: simultaneous writes of the store location (PostgreSQL only: row locks)."""
import threading
from decimal import Decimal

import pytest
from django.db import connection, connections, transaction

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, InventoryStock, Warehouse
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services import site_locations
from apps.warehouse.services import warehouses as warehouses_svc
from apps.warehouse.services.access import WarehouseInactive
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import make_user

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='row locks need PostgreSQL'),
]


def in_thread(function, outcome, barrier=None):
    def run():
        try:
            if barrier:
                barrier.wait(timeout=10)
            outcome.append(('ok', function()))
        except Exception as exc:        # noqa: BLE001 - the test asserts on it
            outcome.append(('error', exc))
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def blocked_then_done(function, holding):
    """
    Run ``holding`` in an open transaction, start ``function`` in another one, check that it waits,
    commit and return what it gave.
    """
    outcome: list = []
    with transaction.atomic():
        holding()
        thread = in_thread(function, outcome)
        thread.join(timeout=1.5)
        assert thread.is_alive(), outcome
    thread.join(timeout=15)
    assert not thread.is_alive()
    return outcome[0]


@pytest.fixture
def world(central_store):
    project = Project.objects.create(code='PRY-C5', name='Proyecto C5')
    store = resolve_legacy_warehouse('SITE', project)
    keeper = make_user('c5_keeper', RoleChoices.SITE_WAREHOUSE, project=project)
    item = Inventory.objects.create(product_code='C5-1', description='x', unit='EA')
    return {'store': store, 'keeper': keeper, 'item': item, 'project': project}


def place(world, text):
    return lambda: site_locations.set_site_location(
        user=world['keeper'], inventory=world['item'], warehouse=world['store'], location=text,
    )


def receive(world, quantity=5, location=''):
    return lambda: movements_svc.register_entry_batch(
        [{'inventory_id': world['item'].pk, 'quantity': quantity, 'location': location}],
        world['store'], None, 'PURCHASE', '', '', '', world['keeper'],
    ).pk


def the_row(world):
    [row] = InventoryStock.objects.filter(inventory=world['item'])
    return row.site_location, row.quantity


def add_row(world, quantity, text=''):
    InventoryStock.objects.create(
        inventory=world['item'], warehouse=world['store'], warehouse_type='SITE',
        project=world['project'], quantity=quantity, site_location=text,
    )


@pytest.mark.parametrize('existing', [False, True], ids=['no-row', 'existing-row'])
def test_two_simultaneous_placements_leave_one_row_with_one_of_the_texts(existing, world):
    if existing:
        add_row(world, 3)
    barrier, outcome = threading.Barrier(2), []
    for thread in [in_thread(place(world, t), outcome, barrier) for t in ('uno', 'dos')]:
        thread.join(timeout=15)
    assert [kind for kind, _ in outcome] == ['ok', 'ok'], outcome
    text, quantity = the_row(world)
    assert text in ('uno', 'dos') and quantity == Decimal('3' if existing else '0')


@pytest.mark.parametrize('existing', [False, True], ids=['no-row', 'existing-row'])
def test_a_placement_waits_for_an_uncommitted_entry_and_keeps_its_quantity(existing, world):
    if existing:
        add_row(world, 2)
    kind, value = blocked_then_done(place(world, 'Rack 1'), receive(world))
    assert kind == 'ok', value
    assert the_row(world) == ('Rack 1', Decimal('7' if existing else '5'))


@pytest.mark.parametrize('location,expected', [('', 'Antes'), ('Del ingreso', 'Del ingreso')])
def test_an_entry_waits_for_an_uncommitted_placement(location, expected, world):
    """An entry without a location keeps the one just committed; with one, the last write wins."""
    kind, value = blocked_then_done(receive(world, location=location), place(world, 'Antes'))
    assert kind == 'ok', value
    assert the_row(world) == (expected, Decimal('5'))


def test_a_placement_waits_for_a_deactivation_and_is_then_refused(world):
    chief = make_user('c5_chief', RoleChoices.LOGISTICS_CHIEF)

    def deactivate():
        warehouses_svc.update_warehouse(
            warehouse=Warehouse.objects.get(pk=world['store'].pk), is_active=False, user=chief,
        )

    kind, value = blocked_then_done(place(world, 'tarde'), deactivate)
    assert kind == 'error' and isinstance(value, WarehouseInactive), value
    assert not InventoryStock.objects.exists()
