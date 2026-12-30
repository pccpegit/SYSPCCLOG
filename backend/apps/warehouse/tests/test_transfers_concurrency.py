"""
SYSPCC-047: REAL concurrency (threads, separate connections) around transfers. Only PostgreSQL:
``select_for_update()`` is a no-op in SQLite. ``transaction=True`` flushes the Central of 0016.
"""
import threading
from decimal import Decimal

import pytest
from django.db import connection, connections

from apps.warehouse.models import MovementGroup, Warehouse, WarehouseTransfer
from apps.warehouse.services import movements, transfers, warehouses

from .transfer_world import build_world, load, stock

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]


@pytest.fixture
def world():
    w = build_world()
    load(w, w.central, w.helmet, 10)
    load(w, w.central, w.cable, 10)
    return w


def _together(*callables):
    results = [None] * len(callables)
    barrier = threading.Barrier(len(callables))

    def worker(index, function):
        try:
            barrier.wait(timeout=10)
            results[index] = function()
        except Exception as exc:  # noqa: BLE001 - the test inspects the exception
            results[index] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(callables)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    return results


def _split(results):
    errors = [r for r in results if isinstance(r, Exception)]
    return [r for r in results if not isinstance(r, Exception)], errors


def _create(world, quantity, *, item=None, destination=None, user=None):
    item = item or world.helmet
    return lambda: transfers.create_transfer(
        user=user or world.chief, origin=Warehouse.objects.get(pk=world.central.pk),
        destination=(destination or world.a).pk,
        items=[{'inventory': item, 'quantity': Decimal(quantity)}],
    )


def _receive(world, transfer, quantity, note=''):
    return lambda: transfers.receive_transfer(
        user=world.chief, transfer_id=transfer.pk, note=note,
        items=[{'inventory': world.helmet.pk, 'quantity_received': Decimal(quantity)}],
    )


def _cancel(world, transfer):
    return lambda: transfers.cancel_transfer(user=world.chief, transfer_id=transfer.pk, reason='x')


@pytest.mark.parametrize('attempt', range(3))
def test_receive_against_cancel(world, attempt):
    transfer = _create(world, '6')()

    done, errors = _split(_together(_receive(world, transfer, '6'), _cancel(world, transfer)))

    assert len(done) == 1 and len(errors) == 1, (done, errors)
    assert isinstance(errors[0], transfers.TransferNotInTransit), errors
    transfer.refresh_from_db()
    expected = {'RECEIVED': (4, 6), 'CANCELLED': (10, 0)}[transfer.status]
    assert (stock(world.central, world.helmet), stock(world.a, world.helmet)) == expected


def test_two_receptions(world):
    transfer = _create(world, '6')()

    done, errors = _split(_together(_receive(world, transfer, '6'), _receive(world, transfer, '5', 'x')))

    assert len(done) == 1 and isinstance(errors[0], transfers.TransferNotInTransit), (done, errors)
    assert stock(world.a, world.helmet) in (5, 6)
    assert MovementGroup.objects.filter(warehouse_obj=world.a).count() == 1


def test_two_resolutions_return_only_once(world):
    transfer = _create(world, '6')()
    _receive(world, transfer, '2', 'x')()

    def resolve():
        return transfers.resolve_difference(
            user=world.supervisor, transfer_id=transfer.pk, action='RETURN_TO_ORIGIN', note='x',
        )

    done, errors = _split(_together(resolve, resolve))

    assert len(done) == 1 and isinstance(errors[0], transfers.DifferenceAlreadyResolved), (done, errors)
    assert stock(world.central, world.helmet) == 8


def test_two_transfers_cannot_spend_the_same_stock(world):
    done, errors = _split(_together(_create(world, '7'), _create(world, '6', destination=world.b)))

    assert len(done) == 1 and isinstance(errors[0], transfers.InsufficientStock), (done, errors)
    assert stock(world.central, world.helmet) in (3, 4)
    assert WarehouseTransfer.objects.count() == 1


def test_a_transfer_and_an_exit_cannot_spend_the_same_stock(world):
    def exit_():
        return movements.register_exit(
            world.helmet, Decimal('7'), world.central, None, 'ADJUSTMENT', 'x', None, None, '', world.chief,
        )

    done, errors = _split(_together(_create(world, '6'), exit_))

    assert len(done) == 1 and len(errors) == 1, (done, errors)
    assert isinstance(errors[0], (ValueError, transfers.InsufficientStock)), errors
    assert stock(world.central, world.helmet) in (3, 4)


@pytest.mark.parametrize('attempt', range(3))
def test_double_submit(world, attempt, monkeypatch):
    from datetime import timedelta

    monkeypatch.setattr(movements, 'DUPLICATE_EXIT_WINDOW', timedelta(seconds=15))

    done, errors = _split(_together(_create(world, '3'), _create(world, '3')))

    assert len(done) == 1 and isinstance(errors[0], transfers.DuplicateTransfer), (done, errors)
    assert stock(world.central, world.helmet) == 7


def test_simultaneous_receptions_of_different_transfers_get_their_own_voucher(world):
    first = _create(world, '2')()
    second = _create(world, '3', destination=world.b)()

    done, errors = _split(_together(_receive(world, first, '2'), _receive(world, second, '3')))

    assert not errors, errors
    assert (stock(world.a, world.helmet), stock(world.b, world.helmet)) == (2, 3)


@pytest.mark.parametrize('side', ['origin', 'destination'])
@pytest.mark.parametrize('attempt', range(3))
def test_a_transfer_against_the_deactivation_of_a_warehouse(world, side, attempt):
    load(world, world.b, world.cable, 1)
    if side == 'origin':
        def create():
            return transfers.create_transfer(
                user=world.chief, origin=Warehouse.objects.get(pk=world.b.pk), destination=world.a.pk,
                items=[{'inventory': world.cable, 'quantity': Decimal('1')}],
            )
        target = world.b
    else:
        create, target = _create(world, '1'), world.a

    def deactivate():
        return warehouses.update_warehouse(
            Warehouse.objects.get(pk=target.pk), user=world.chief, is_active=False,
        )

    results = _together(create, deactivate)

    target.refresh_from_db()
    open_transfers = WarehouseTransfer.objects.filter(status='IN_TRANSIT').count()
    # Never an inactive warehouse with material on its way.
    assert (target.is_active, open_transfers) in ((True, 1), (False, 0)), results
    assert len(_split(results)[1]) == 1, results
