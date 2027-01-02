"""
SYSPCC-051 (QA): REAL concurrency with something held. Two writers that together take more than
the AVAILABLE, but not more than the existences, must not both pass. PostgreSQL only.

``available_quantity`` is slowed down to widen the window between checking and writing: without the
row lock both would accept, and the second would hit the check constraint (IntegrityError) instead
of getting the business message.
"""
import threading
import time
from decimal import Decimal

import pytest
from django.db import connection, connections, transaction

from apps.warehouse.models import InventoryStock, MovementGroup, Warehouse, WarehouseTransfer
from apps.warehouse.services import movements, transfers
from apps.warehouse.services.scope import stock_rows_q

from .test_transfers_concurrency import _split, _together
from .transfer_world import build_world, load

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='SQLite has no row locks.'),
]


def row(world, item) -> InventoryStock:
    return InventoryStock.objects.get(stock_rows_q([world.central]), inventory=item)


@pytest.fixture
def world():
    w = build_world()
    load(w, w.central, w.helmet, 10)
    InventoryStock.objects.filter(pk=row(w, w.helmet).pk).update(
        loaned_quantity=3, unserviceable_quantity=1,     # available: 6
    )
    return w


@pytest.fixture(autouse=True)
def slow_check(monkeypatch):
    real = InventoryStock.available_quantity.fget

    def slow(self):
        value = real(self)
        time.sleep(0.2)
        return value

    monkeypatch.setattr(InventoryStock, 'available_quantity', property(slow))


def exit_of(world, quantity):
    return lambda: movements.register_exit_batch(
        [{'inventory_id': world.helmet.pk, 'quantity': Decimal(quantity)}],
        Warehouse.objects.get(pk=world.central.pk), None, 'PROJECT', 'Frente', None, None, '',
        world.chief,
    )


def adjustment_of(world, quantity):
    return lambda: movements.register_adjustment(
        world.helmet, Decimal(quantity), Warehouse.objects.get(pk=world.central.pk), None, 'conteo',
        world.chief,
    )


def transfer_of(world, quantity):
    return lambda: transfers.create_transfer(
        user=world.chief, origin=Warehouse.objects.get(pk=world.central.pk),
        destination=world.a.pk, items=[{'inventory': world.helmet, 'quantity': Decimal(quantity)}],
    )


def assert_only_one(world, results, expected_quantity):
    done, errors = _split(results)
    assert len(done) == 1 and len(errors) == 1, results
    assert isinstance(errors[0], (ValueError, transfers.InsufficientStock)), repr(errors[0])
    assert 'prestado: 3' in str(errors[0])
    assert row(world, world.helmet).quantity == expected_quantity


@pytest.mark.parametrize('attempt', range(3))
def test_two_exits_over_the_available_only_one_passes(world, attempt):
    assert_only_one(world, _together(exit_of(world, '4'), exit_of(world, '4')), 6)
    assert MovementGroup.objects.filter(movement_type='EXIT').count() == 1


def test_two_exits_that_fit_both_pass(world):
    done, errors = _split(_together(exit_of(world, '3'), exit_of(world, '3')))
    assert not errors and row(world, world.helmet).quantity == 4


def test_exit_against_negative_adjustment(world):
    assert_only_one(world, _together(exit_of(world, '4'), adjustment_of(world, '-4')), 6)


def test_exit_against_transfer(world):
    assert_only_one(world, _together(exit_of(world, '4'), transfer_of(world, '4')), 6)
    assert WarehouseTransfer.objects.count() <= 1


def test_an_exit_waits_for_something_being_lent_and_sees_it(world):
    """The contract for the loans of stage 2: lend under the stock row lock."""
    locked, results = threading.Event(), []

    def lend():
        with transaction.atomic():
            held = InventoryStock.objects.select_for_update().get(pk=row(world, world.helmet).pk)
            locked.set()
            time.sleep(0.5)
            held.loaned_quantity += 4                     # available: 2
            held.save(update_fields=['loaned_quantity'])
        connections.close_all()

    def leave():
        locked.wait(timeout=10)
        try:
            results.append(exit_of(world, '4')())
        except Exception as exc:  # noqa: BLE001
            results.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=lend), threading.Thread(target=leave)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert isinstance(results[0], ValueError), results
    assert 'Disponible: 2 (prestado: 7, inoperativo: 1), solicitado: 4' in str(results[0])
    assert row(world, world.helmet).quantity == 10
