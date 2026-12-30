"""
SYSPCC-048, REAL concurrency (threads, one connection each): only meaningful on PostgreSQL.
"""
from decimal import Decimal

import pytest
from django.db import connection, transaction

from apps.core.enums import RoleChoices
from apps.rq.tests.catalog_fixtures import make_item, make_request, make_user
from apps.warehouse.models import Warehouse, WarehouseDispatch, WarehouseTransfer
from apps.warehouse.services import movements, transfers, warehouses
from apps.warehouse.services.rq_fulfillment import (
    DeliveryError,
    deliver_request_items,
    reverse_delivery,
)
from apps.warehouse.services.scope import get_central_warehouse, resolve_legacy_warehouse

from .test_request_site_deliveries import make_inventory, stock, switch
from .test_rq_delivery_concurrency import _run_in_threads

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]


@pytest.fixture
def scenario(project, requester):
    central = get_central_warehouse()
    store = resolve_legacy_warehouse('SITE', project)
    switch(store)
    chief = make_user('c48_chief', RoleChoices.LOGISTICS_CHIEF)
    keeper = make_user('c48_central', RoleChoices.CENTRAL_WAREHOUSE)
    helmet = make_inventory('C48-001', 'Casco', 'UND')
    movements.register_entry_batch(
        [{'inventory_id': helmet.pk, 'quantity': Decimal('100')}],
        central, None, 'PURCHASE', '', '', '', chief,
    )
    rq = make_request(number='RQ-CONC-48', requester=requester, project=project, status='IN_STOCK')
    item = make_item(rq, 1, quantity=10, inventory_item=helmet, confirmed=True)

    def deliver(quantity):
        return lambda: deliver_request_items(
            rq.pk, keeper, [{'request_item_id': item.pk, 'quantity': Decimal(quantity)}])

    return central, store, chief, keeper, helmet, rq, deliver


def test_two_simultaneous_batches(scenario):
    central, _store, _chief, _keeper, helmet, _rq, deliver = scenario

    results = _run_in_threads([deliver('6'), deliver('5')])

    assert len([r for r in results if isinstance(r, DeliveryError)]) == 1
    assert WarehouseTransfer.objects.count() == WarehouseDispatch.objects.count() == 1
    sent = WarehouseTransfer.objects.get().items.get().quantity_sent
    assert stock(central, helmet) == 100 - sent


@pytest.mark.parametrize('change', ['deactivate', 'switch_off'])
def test_delivery_against_a_change_of_the_site_warehouse(scenario, change):
    central, store, chief, _keeper, helmet, _rq, deliver = scenario
    values = {'is_active': False} if change == 'deactivate' else {'receives_request_deliveries': False}

    results = _run_in_threads([
        deliver('3'),
        lambda: warehouses.update_warehouse(store, user=chief, **values),
    ])

    delivery, update = results
    assert not isinstance(delivery, Exception), delivery
    store = Warehouse.objects.get(pk=store.pk)
    if delivery.transfer is None:               # the change won
        assert not isinstance(update, Exception), update
        assert not WarehouseTransfer.objects.exists()
    elif change == 'deactivate':                # the delivery won: material on its way
        assert isinstance(update, warehouses.WarehouseHasOpenTransfers), update
        assert store.is_active
    else:
        assert not isinstance(update, Exception), update
    assert stock(central, helmet) == 97


def test_the_delivery_waits_for_a_switch_off_in_progress(scenario):
    """Deterministic: the change holds the row while the delivery asks for it."""
    _central, store, chief, _keeper, _helmet, _rq, deliver = scenario
    import threading

    locked = threading.Event()

    def change():
        with transaction.atomic():
            warehouses.update_warehouse(store, user=chief, receives_request_deliveries=False)
            locked.set()
            threading.Event().wait(1)

    def late_delivery():
        assert locked.wait(10)
        return deliver('3')()

    results = _run_in_threads([change, late_delivery])

    assert not any(isinstance(r, Exception) for r in results), results
    assert results[1].transfer is None


def test_reception_against_reversal(scenario):
    central, store, chief, keeper, helmet, rq, deliver = scenario
    result = deliver('3')()
    site_keeper = make_user('c48_site', RoleChoices.SITE_WAREHOUSE, project=rq.project)

    outcomes = _run_in_threads([
        lambda: transfers.receive_transfer(
            user=site_keeper, transfer_id=result.transfer.pk,
            items=[{'inventory': helmet.pk, 'quantity_received': Decimal('3')}],
        ),
        lambda: reverse_delivery(rq.pk, result.dispatch.pk, keeper, reason='Mal registrada'),
    ])

    errors = [o for o in outcomes if isinstance(o, Exception)]
    assert len(errors) == 1, outcomes
    assert stock(central, helmet) + stock(store, helmet) == 100
    transfer = WarehouseTransfer.objects.get()
    if transfer.status == 'RECEIVED':
        assert errors[0].code == 'DELIVERY_ALREADY_RECEIVED'
    else:
        assert transfer.status == 'CANCELLED'
        assert isinstance(errors[0], transfers.TransferNotInTransit)


def test_reversal_against_the_settlement_of_a_difference(scenario):
    central, store, chief, keeper, helmet, rq, deliver = scenario
    result = deliver('3')()
    site_keeper = make_user('c48_site2', RoleChoices.SITE_WAREHOUSE, project=rq.project)
    transfers.receive_transfer(
        user=site_keeper, transfer_id=result.transfer.pk,
        items=[{'inventory': helmet.pk, 'quantity_received': Decimal('1')}], note='Faltan',
    )

    outcomes = _run_in_threads([
        lambda: transfers.resolve_difference(
            user=chief, transfer_id=result.transfer.pk, action='RETURN_TO_ORIGIN', note='ok'),
        lambda: reverse_delivery(rq.pk, result.dispatch.pk, keeper, reason='Mal registrada'),
        deliver('2'),
    ])

    settled, reversal, _again = outcomes
    assert not isinstance(settled, Exception), outcomes
    assert isinstance(reversal, DeliveryError) and reversal.code == 'DELIVERY_ALREADY_RECEIVED'
    in_transit = sum(
        line.quantity_sent for t in WarehouseTransfer.objects.filter(status='IN_TRANSIT')
        for line in t.items.all())
    assert stock(central, helmet) + stock(store, helmet) + in_transit == 100
