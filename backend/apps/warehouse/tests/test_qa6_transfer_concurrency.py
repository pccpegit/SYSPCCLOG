"""
SYSPCC-047 · QA: more real races (PostgreSQL only), on top of ``test_transfers_concurrency.py``.
Every race ends with the same check: stock + in transit + unsettled + written off is constant and
the stock of each warehouse is the net of its movements.
"""
from decimal import Decimal

import pytest
from django.db import connection
from django.db.models import Sum

from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
    WarehouseTransfer,
    WarehouseTransferItem,
)
from apps.warehouse.services import movements, transfers, warehouses

from .test_transfers_concurrency import _split, _together
from .transfer_world import build_world, load, stock

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]

INITIAL = Decimal('20')


@pytest.fixture
def world():
    w = build_world()
    for store in (w.central, w.a):
        load(w, store, w.helmet, 10)
        load(w, store, w.cable, 10)
    return w


def balanced(world):
    assert not InventoryStock.objects.filter(quantity__lt=0).exists()
    for item in (world.helmet, world.cable):
        lines = WarehouseTransferItem.objects.filter(inventory=item)
        transit = lines.filter(transfer__status='IN_TRANSIT').aggregate(t=Sum('quantity_sent'))['t'] or 0
        missing = sum(
            s - r for s, r in lines.filter(transfer__status='RECEIVED_WITH_DIFFERENCE')
            .exclude(transfer__resolution='RETURN_TO_ORIGIN')
            .values_list('quantity_sent', 'quantity_received')
        )
        total = InventoryStock.objects.filter(inventory=item).aggregate(t=Sum('quantity'))['t'] or 0
        assert total + transit + missing == INITIAL, (item.product_code, total, transit, missing)
        for store in (world.central, world.a, world.b):
            net = sum(
                q if kind == 'ENTRY' else -q
                for kind, q in InventoryMovement.objects.filter(inventory=item, warehouse_obj=store)
                .values_list('movement_type', 'quantity')
            )
            assert stock(store, item) == net, (store.code, item.product_code)
    guides = sorted(
        int(n.rsplit('-', 1)[1]) for n in MovementGroup.objects.filter(movement_type='EXIT')
        .values_list('internal_guide_number', flat=True)
    )
    assert guides == list(range(1, len(guides) + 1))


def send(world, *lines, origin='central', destination='a'):
    def run():
        return transfers.create_transfer(
            user=world.chief, origin=Warehouse.objects.get(pk=getattr(world, origin).pk),
            destination=getattr(world, destination).pk,
            items=[{'inventory': item, 'quantity': Decimal(q)} for item, q in lines],
        )
    return run


def receive(world, transfer, *lines, note=''):
    return lambda: transfers.receive_transfer(
        user=world.chief, transfer_id=transfer.pk, note=note,
        items=[{'inventory': item.pk, 'quantity_received': Decimal(q)} for item, q in lines],
    )


def resolve(world, transfer, action):
    return lambda: transfers.resolve_difference(
        user=world.supervisor, transfer_id=transfer.pk, action=action, note='x',
    )


@pytest.mark.parametrize('attempt', range(4))
def test_opposite_transfers_with_crossed_lines_do_not_deadlock(world, attempt):
    done, errors = _split(_together(
        send(world, (world.helmet, 2), (world.cable, 2)),
        send(world, (world.cable, 3), (world.helmet, 3), origin='a', destination='central'),
        send(world, (world.cable, 1), (world.helmet, 1), destination='b'),
    ))
    assert not errors and len(done) == 3, errors
    balanced(world)


@pytest.mark.parametrize('attempt', range(4))
def test_receiving_while_the_same_stock_leaves_again(world, attempt):
    transfer = send(world, (world.helmet, 6))()

    done, errors = _split(_together(
        receive(world, transfer, (world.helmet, 6)),
        send(world, (world.helmet, 8), origin='a', destination='b'),
    ))
    assert len(done) == 2 - len(errors), errors
    assert all(isinstance(e, transfers.InsufficientStock) for e in errors), errors
    assert any(getattr(r, 'pk', None) == transfer.pk for r in done)
    balanced(world)


@pytest.mark.parametrize('attempt', range(4))
def test_return_against_write_off(world, attempt):
    transfer = send(world, (world.helmet, 6))()
    receive(world, transfer, (world.helmet, 1), note='x')()

    done, errors = _split(_together(
        resolve(world, transfer, 'RETURN_TO_ORIGIN'), resolve(world, transfer, 'WRITE_OFF'),
    ))
    assert len(done) == 1 and isinstance(errors[0], transfers.DifferenceAlreadyResolved), (done, errors)
    transfer.refresh_from_db()
    assert stock(world.central, world.helmet) == (9 if transfer.resolution == 'RETURN_TO_ORIGIN' else 4)
    balanced(world)


@pytest.mark.parametrize('attempt', range(3))
def test_two_cancellations(world, attempt):
    transfer = send(world, (world.helmet, 6), (world.cable, 6))()

    def cancel():
        return transfers.cancel_transfer(user=world.chief, transfer_id=transfer.pk, reason='x')

    done, errors = _split(_together(cancel, cancel))
    assert len(done) == 1 and isinstance(errors[0], transfers.TransferNotInTransit), (done, errors)
    assert stock(world.central, world.helmet) == 10
    balanced(world)


@pytest.mark.parametrize('attempt', range(4))
def test_return_against_the_deactivation_of_the_origin(world, attempt):
    """The origin ends empty, so only the pending return can bring stock back to it."""
    transfer = send(world, (world.helmet, 10), (world.cable, 10), origin='a', destination='central')()
    receive(world, transfer, (world.helmet, 4), (world.cable, 10), note='x')()

    def deactivate():
        return warehouses.update_warehouse(
            Warehouse.objects.get(pk=world.a.pk), user=world.chief, is_active=False,
        )

    results = _together(resolve(world, transfer, 'RETURN_TO_ORIGIN'), deactivate)

    world.a.refresh_from_db()
    transfer.refresh_from_db()
    # Never stock inside a deactivated warehouse.
    assert world.a.is_active or stock(world.a, world.helmet) == 0, results
    assert len(_split(results)[1]) == 1, results
    balanced(world)


@pytest.mark.parametrize('side', ['destination', 'origin'])
@pytest.mark.parametrize('attempt', range(3))
def test_closing_a_transfer_against_the_deactivation(world, side, attempt):
    """Receive / cancel against deactivating that warehouse: blocked or clean, never stuck."""
    transfer = send(world, (world.helmet, 10), (world.cable, 10), origin='a', destination='b')()
    target = world.b if side == 'destination' else world.a
    if side == 'destination':
        close = receive(world, transfer, (world.helmet, 10), (world.cable, 10))
    else:
        def close():
            return transfers.cancel_transfer(user=world.chief, transfer_id=transfer.pk, reason='x')

    def deactivate():
        return warehouses.update_warehouse(
            Warehouse.objects.get(pk=target.pk), user=world.chief, is_active=False,
        )

    results = _together(close, deactivate)

    target.refresh_from_db()
    transfer.refresh_from_db()
    assert transfer.status != 'IN_TRANSIT', results            # the closing action never loses
    assert target.is_active, results                            # it now holds the stock
    balanced(world)


def test_many_mixed_operations_at_once_keep_one_guide_series(world):
    first = send(world, (world.helmet, 2))()
    second = send(world, (world.cable, 2))()

    def exit_():
        return movements.register_exit(
            world.helmet, Decimal('1'), world.central, None, 'ADJUSTMENT', 'x', None, None, '', world.chief,
        )

    def cancel():
        return transfers.cancel_transfer(user=world.chief, transfer_id=second.pk, reason='x')

    done, errors = _split(_together(
        receive(world, first, (world.helmet, 2)), cancel, exit_,
        send(world, (world.cable, 1)), send(world, (world.helmet, 1), origin='a', destination='b'),
    ))
    assert not errors and len(done) == 5, errors
    # The exit is consumption: take it out of the conservation check.
    total = InventoryStock.objects.filter(inventory=world.helmet).aggregate(t=Sum('quantity'))['t']
    transit = WarehouseTransferItem.objects.filter(
        inventory=world.helmet, transfer__status='IN_TRANSIT',
    ).aggregate(t=Sum('quantity_sent'))['t']
    assert total + transit == INITIAL - 1
    assert WarehouseTransfer.objects.count() == 4
    guides = sorted(
        int(n.rsplit('-', 1)[1]) for n in MovementGroup.objects.filter(movement_type='EXIT')
        .values_list('internal_guide_number', flat=True)
    )
    assert guides == [1, 2, 3, 4, 5]
