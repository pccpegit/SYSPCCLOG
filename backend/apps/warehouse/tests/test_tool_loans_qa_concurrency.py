"""
SYSPCC-052 (QA): races nobody covered. PostgreSQL only. ``available_quantity`` is slowed down so
that, without the stock row locks, both writers would pass the check.
"""
import datetime
import threading
import time
import uuid

import pytest
from django.db import connection, connections, transaction

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.rq.models import Request
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import make_item as make_line, make_request
from apps.warehouse.models import InventoryStock, ToolLoan, ToolReturn, Warehouse, WarehouseTransfer
from apps.warehouse.services import tool_loans, transfers
from apps.warehouse.services.legacy_assignment import assign_legacy_site_warehouse
from apps.warehouse.services.rq_fulfillment import DeliveryError, deliver_request_items

from .test_tool_loans_concurrency import _fresh, _split, _together
from .tool_loan_world import D, assert_invariants, figures, give_back, lend, loan_world
from .transfer_world import load

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='SQLite has no row locks.'),
]


@pytest.fixture
def world():
    return loan_world()


@pytest.fixture
def slow_check(monkeypatch):
    real = InventoryStock.available_quantity.fget

    def slow(self):
        value = real(self)
        time.sleep(0.2)
        return value

    monkeypatch.setattr(InventoryStock, 'available_quantity', property(slow))


def loan_of(world, quantity):
    return lambda: lend(world, (world.grinder, quantity), warehouse=_fresh(world.central))


@pytest.mark.parametrize('attempt', range(3))
def test_loan_against_a_transfer(world, slow_check, attempt):
    def send():
        return transfers.create_transfer(
            user=world.central_keeper, origin=_fresh(world.central), destination=world.a.pk,
            items=[{'inventory': world.grinder, 'quantity': D(7)}],
        )

    done, errors = _split(_together(loan_of(world, 7), send))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(
        errors[0], (tool_loans.InsufficientAvailableStock, transfers.InsufficientStock)), errors
    sent = WarehouseTransfer.objects.count()
    assert figures(world.central, world.grinder) == ((3, 0, 0) if sent else (10, 7, 0))
    assert_invariants()


@pytest.fixture
def rq(world, requester):
    request = make_request(number='RQ-2027-0100', requester=requester, project=world.project_a)
    request.status = RQStatusChoices.IN_STOCK
    request.save(update_fields=['status'])
    request.line = make_line(request, 1, quantity=7, inventory_item=world.grinder, confirmed=True)
    return request


@pytest.mark.parametrize('attempt', range(3))
def test_loan_against_a_request_delivery(world, rq, slow_check, attempt):
    def deliver():
        return deliver_request_items(
            rq.pk, world.central_keeper, [{'request_item_id': rq.line.pk, 'quantity': D(7)}])

    done, errors = _split(_together(loan_of(world, 7), deliver))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], (tool_loans.InsufficientAvailableStock, DeliveryError)), errors
    lent = ToolLoan.objects.count()
    assert figures(world.central, world.grinder) == ((10, 7, 0) if lent else (3, 0, 0))
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_loan_against_the_automatic_dispatch(world, rq, slow_check, attempt):
    """The dispatch never blocks: it takes what the loan left, or the loan is refused."""
    def dispatch():
        WorkflowEngine(
            Request.objects.get(pk=rq.pk), world.central_keeper, RoleChoices.CENTRAL_WAREHOUSE,
        ).execute('DISPATCHED')

    loan_result, dispatch_result = _together(loan_of(world, 7), dispatch)
    assert dispatch_result is None, dispatch_result
    if isinstance(loan_result, Exception):
        assert isinstance(loan_result, tool_loans.InsufficientAvailableStock), repr(loan_result)
        assert figures(world.central, world.grinder) == (3, 0, 0)
    else:
        assert figures(world.central, world.grinder) == (7, 7, 0)    # sent the other 3
    assert Request.objects.get(pk=rq.pk).status == RQStatusChoices.DISPATCHED_TO_SITE
    assert_invariants()


def test_two_return_batches_over_the_same_loans_in_opposite_order(world):
    first, second = lend(world, (world.grinder, 2), (world.cable, 2)).loans
    done, errors = _split(_together(
        lambda: give_back(world, (first, 2), (second, 2)),
        lambda: give_back(world, (second, 2), (first, 2)),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.LoanClosed), repr(errors[0])
    assert ToolReturn.objects.count() == 2
    assert figures(world.central, world.grinder) == (10, 0, 0)
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_partially_overlapping_batches_lose_no_update(world, attempt):
    grinder = lend(world, (world.grinder, 5)).loans[0]
    cable = lend(world, (world.cable, 5)).loans[0]
    other = lend(world, (world.grinder, 3), worker_name='Otro Obrero').loans[0]
    done, errors = _split(_together(
        lambda: give_back(world, (grinder, 2), (cable, 1, 'DAMAGED', 'x')),
        lambda: give_back(world, (cable, 2), (other, 1, 'LOST', 'y')),
    ))
    assert not errors, errors
    assert figures(world.central, world.grinder) == (10, 5, 1)
    assert figures(world.central, world.cable) == (D('20.5'), 2, 1)
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_assigning_the_historical_pool_while_lending_in_the_destination(world, attempt):
    load(world, world.legacy, world.grinder, 5)
    done, errors = _split(_together(
        lambda: lend(
            world, (world.grinder, 4), user=world.keeper_a, warehouse=_fresh(world.a)),
        lambda: assign_legacy_site_warehouse('TR-A'),
    ))
    assert not errors, errors
    assert figures(world.a, world.grinder) == (15, 4, 0)
    assert_invariants()


def test_the_admin_asks_to_retry_while_a_loan_is_being_registered(world):
    from apps.warehouse.admin import InventoryStockAdminForm

    row = InventoryStock.objects.get(warehouse=world.central, inventory=world.grinder)
    registered, release = threading.Event(), threading.Event()
    failure = []

    def in_progress():
        try:
            with transaction.atomic():
                lend(world, (world.grinder, 4))
                registered.set()                  # the row stays locked until the commit
                release.wait(timeout=20)
        except Exception as exc:  # noqa: BLE001
            failure.append(exc)
        finally:
            connections.close_all()

    def form():
        return InventoryStockAdminForm(
            {'inventory': world.grinder.pk, 'warehouse_type': 'CENTRAL', 'quantity': '12',
             'site_location': ''},
            instance=InventoryStock.objects.get(pk=row.pk),
        )

    thread = threading.Thread(target=in_progress)
    thread.start()
    try:
        assert registered.wait(timeout=10), failure
        busy = form()
        with transaction.atomic():
            assert not busy.is_valid()
        assert 'Vuelva a intentarlo' in str(busy.errors)
    finally:
        release.set()
        thread.join()
    assert not failure, failure
    with transaction.atomic():
        again = form()
        assert again.is_valid(), again.errors
        again.save()
    assert figures(world.central, world.grinder) == (12, 4, 0)
    assert_invariants()


def test_a_loan_waits_for_the_admin_that_is_saving(world):
    """The other order: the admin holds the row, the loan sees the figure it left."""
    from apps.warehouse.admin import InventoryStockAdminForm

    row = InventoryStock.objects.get(warehouse=world.central, inventory=world.grinder)
    locked, results = threading.Event(), []

    def save():
        with transaction.atomic():
            form = InventoryStockAdminForm(
                {'inventory': world.grinder.pk, 'warehouse_type': 'CENTRAL', 'quantity': '2',
                 'site_location': ''},
                instance=InventoryStock.objects.get(pk=row.pk),
            )
            assert form.is_valid(), form.errors
            locked.set()
            time.sleep(0.5)
            form.save()
        connections.close_all()

    def loan():
        locked.wait(timeout=10)
        try:
            results.append(loan_of(world, 5)())
        except Exception as exc:  # noqa: BLE001
            results.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=save), threading.Thread(target=loan)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert isinstance(results[0], tool_loans.InsufficientAvailableStock), results
    assert figures(world.central, world.grinder) == (2, 0, 0)
