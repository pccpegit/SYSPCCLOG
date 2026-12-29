"""
SYSPCC-048 · QA: real races (PostgreSQL only) around request deliveries, on top of
``test_request_site_deliveries_concurrency.py``. Every race ends with the same books check.
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.core.enums import RoleChoices as R
from apps.warehouse.models import (
    InventoryMovement,
    MovementGroup,
    Warehouse,
    WarehouseDispatch,
    WarehouseTransfer,
)
from apps.warehouse.services import rq_fulfillment, transfers, warehouses
from apps.warehouse.services.dispatch_totals import net_dispatched_by_item

from . import qa7_support as q
from .test_transfers_concurrency import _split, _together

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]


@pytest.fixture(autouse=True)
def _no_double_submit_window(monkeypatch):
    monkeypatch.setattr(rq_fulfillment, 'DUPLICATE_DELIVERY_WINDOW', timedelta(0))


@pytest.fixture
def w():
    world = q.build_world()
    q.set_switch(world.store)
    world.rq = q.make_rq(world, lines=((10, 'helmet'), (6, 'cable')))
    return world


def deliver(w, *pairs, user=None):
    def run():
        return rq_fulfillment.deliver_request_items(
            w.rq.pk, user or w.keeper,
            [{'request_item_id': w.rq.lines[i].pk, 'quantity': Decimal(n)} for i, n in pairs],
        )
    return run


def books(w):
    """Conservation, stock = kardex, delivered within bounds, guides without gaps."""
    for index, item in enumerate((w.helmet, w.cable)):
        unsettled = sum(
            line.quantity_sent - line.quantity_received
            for t in WarehouseTransfer.objects.filter(
                status='RECEIVED_WITH_DIFFERENCE').exclude(resolution='RETURN_TO_ORIGIN')
            for line in t.items.filter(inventory=item)
        )
        assert q.stock(w.central, item) + q.stock(w.store, item) + q.in_transit(item) + unsettled == 100
        for store in (w.central, w.store):
            net = sum(
                n if kind == 'ENTRY' else -n
                for kind, n in InventoryMovement.objects.filter(
                    inventory=item, warehouse_obj=store).values_list('movement_type', 'quantity')
            )
            assert q.stock(store, item) == net >= 0
        line = w.rq.lines[index]
        out = net_dispatched_by_item([line.pk]).get(line.pk, Decimal('0'))
        assert 0 <= out <= line.quantity
    guides = sorted(
        int(n.rsplit('-', 1)[1]) for n in MovementGroup.objects.filter(movement_type='EXIT')
        .values_list('internal_guide_number', flat=True))
    assert guides == list(range(1, len(guides) + 1))


def delivered(w, index=0) -> Decimal:
    line = w.rq.lines[index]
    return net_dispatched_by_item([line.pk]).get(line.pk, Decimal('0'))


@pytest.mark.parametrize('attempt', range(3))
def test_two_batches_that_both_fit(w, attempt):
    other = q.make_user('q7_central_2', R.CENTRAL_WAREHOUSE)

    done, errors = _split(_together(
        deliver(w, (0, 4), (1, 2)), deliver(w, (1, 3), (0, 5), user=other)))

    assert not errors and len(done) == 2, errors
    assert WarehouseTransfer.objects.count() == WarehouseDispatch.objects.count() == 2
    assert MovementGroup.objects.filter(movement_type='EXIT').count() == 2
    assert (delivered(w, 0), delivered(w, 1)) == (9, 5)
    books(w)


@pytest.mark.parametrize('attempt', range(3))
def test_a_manual_batch_against_the_automatic_dispatch(w, attempt):
    done, errors = _split(_together(
        deliver(w, (0, 4)),
        lambda: q.engine(w.rq.__class__.objects.get(pk=w.rq.pk), w.keeper,
                         R.CENTRAL_WAREHOUSE, 'DISPATCHED'),
    ))

    # The dispatch always goes through; the batch either went first or finds the request gone.
    assert 'DISPATCHED_TO_SITE' in done, errors
    assert all(isinstance(e, rq_fulfillment.DeliveryError) for e in errors), errors
    assert (delivered(w, 0), delivered(w, 1)) == (10, 6)
    books(w)


@pytest.mark.parametrize('attempt', range(4))
def test_settling_against_a_new_batch_of_the_same_request(w, attempt):
    first = deliver(w, (0, 10))()
    q.receive(w, first.transfer.pk, {w.helmet: 6})

    done, errors = _split(_together(
        lambda: transfers.resolve_difference(
            user=w.chief, transfer_id=first.transfer.pk, action='RETURN_TO_ORIGIN', note='x'),
        deliver(w, (0, 4)),
    ))

    # Either the batch waited for the settlement, or it came first and found nothing pending.
    assert all(isinstance(e, rq_fulfillment.DeliveryError) for e in errors), errors
    assert any(isinstance(r, WarehouseTransfer) for r in done), errors
    assert delivered(w) == (10 if not errors else 6)
    books(w)


@pytest.mark.parametrize('attempt', range(3))
def test_two_reversals_of_the_same_travelling_delivery(w, attempt):
    result = deliver(w, (0, 4))()

    def undo():
        return rq_fulfillment.reverse_delivery(
            w.rq.pk, result.dispatch.pk, w.keeper, reason='Mal registrada')

    done, errors = _split(_together(undo, undo))

    assert len(done) == len(errors) == 1, (done, errors)
    assert errors[0].code == 'ALREADY_REVERSED'
    assert q.stock(w.central, w.helmet) == 100
    books(w)


@pytest.mark.parametrize('attempt', range(3))
def test_reception_against_reversal_repeated(w, attempt):
    result = deliver(w, (0, 4), (1, 2))()

    done, errors = _split(_together(
        lambda: transfers.receive_transfer(
            user=w.site_keeper, transfer_id=result.transfer.pk, items=[
                {'inventory': w.helmet.pk, 'quantity_received': Decimal('4')},
                {'inventory': w.cable.pk, 'quantity_received': Decimal('2')},
            ]),
        lambda: rq_fulfillment.reverse_delivery(
            w.rq.pk, result.dispatch.pk, w.keeper, reason='Mal registrada'),
    ))

    assert len(done) == len(errors) == 1, (done, errors)
    books(w)


@pytest.mark.parametrize('attempt', range(4))
@pytest.mark.parametrize('change', ['switch_off', 'deactivate'])
def test_a_confirmed_batch_against_a_change_of_the_site_warehouse(w, attempt, change):
    """With the mode confirmed, it is a transfer or nothing: never silent consumption."""
    values = (
        {'receives_request_deliveries': False} if change == 'switch_off' else {'is_active': False})

    results = _together(
        lambda: rq_fulfillment.deliver_request_items(
            w.rq.pk, w.keeper, [{'request_item_id': w.rq.lines[0].pk, 'quantity': Decimal('3')}],
            expected_destination_mode='TRANSFER'),
        lambda: warehouses.update_warehouse(
            Warehouse.objects.get(pk=w.store.pk), user=w.chief, **values),
    )

    delivery = results[0]
    if isinstance(delivery, Exception):
        assert getattr(delivery, 'code', None) == 'DELIVERY_DESTINATION_CHANGED', delivery
        assert not WarehouseDispatch.objects.exists()
    else:
        assert delivery.transfer is not None
    books(w)


@pytest.mark.parametrize('attempt', range(4))
def test_a_confirmed_dispatch_action_against_a_switch_off(w, attempt):
    done, errors = _split(_together(
        lambda: q.act(
            w, w.rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED',
            expected_destination_mode='TRANSFER'),
        lambda: warehouses.update_warehouse(
            Warehouse.objects.get(pk=w.store.pk), user=w.chief,
            receives_request_deliveries=False),
    ))

    assert not errors, errors
    response = next(r for r in done if hasattr(r, 'status_code'))
    w.rq.refresh_from_db()
    if response.status_code == 409:
        assert response.json()['code'] == 'DELIVERY_DESTINATION_CHANGED'
        assert w.rq.status == 'IN_STOCK' and not WarehouseDispatch.objects.exists()
    else:
        assert response.status_code == 200, response.content
        assert WarehouseTransfer.objects.count() == 1
    books(w)
