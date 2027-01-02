"""
SYSPCC-052: REAL concurrency (threads, separate connections) on the loan service. Only PostgreSQL:
``select_for_update()`` is a no-op in SQLite. ``transaction=True`` flushes the Central of 0016.
"""
import threading
import uuid

import pytest
from django.db import connection, connections

from apps.core.enums import RoleChoices
from apps.warehouse.models import ToolLoan, ToolReturn, Warehouse
from apps.warehouse.services import movements, tool_loans

from .conftest import make_user
from .tool_loan_world import D, assert_invariants, figures, give_back, lend, loan_world

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]


@pytest.fixture
def world():
    return loan_world()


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


def _fresh(warehouse):
    return Warehouse.objects.get(pk=warehouse.pk)


@pytest.mark.parametrize('attempt', range(3))
def test_two_loans_that_together_exceed_the_available(world, attempt):
    done, errors = _split(_together(
        *[lambda: lend(world, (world.grinder, 6), warehouse=_fresh(world.central))] * 2
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.InsufficientAvailableStock), repr(errors[0])
    assert figures(world.central, world.grinder) == (10, 6, 0)
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_the_same_request_key_twice_at_once(world, attempt):
    key = uuid.uuid4()
    done, errors = _split(_together(
        *[lambda: lend(world, (world.grinder, 6), (world.cable, 2), request_key=key)] * 2
    ))
    assert not errors, errors
    assert sorted(b.created for b in done) == [False, True]
    assert {l.pk for l in done[0].loans} == {l.pk for l in done[1].loans}
    assert ToolLoan.objects.count() == 2
    assert figures(world.central, world.grinder) == (10, 6, 0)
    assert_invariants()


def test_the_same_key_in_two_warehouses_at_once(world):
    key = uuid.uuid4()
    done, errors = _split(_together(
        lambda: lend(world, (world.grinder, 1), request_key=key),
        lambda: lend(
            world, (world.grinder, 1), request_key=key, user=world.keeper_a,
            warehouse=_fresh(world.a),
        ),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.RequestKeyReused), repr(errors[0])
    assert ToolLoan.objects.count() == 1
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
@pytest.mark.parametrize('same_user', [True, False])
def test_the_same_key_with_other_items_at_once(world, attempt, same_user):
    """Different stock rows: only the lock on the key can put them in line."""
    key = uuid.uuid4()
    second = (
        world.central_keeper if same_user
        else make_user('tl_central_2', RoleChoices.CENTRAL_WAREHOUSE)
    )
    done, errors = _split(_together(
        lambda: lend(world, (world.grinder, 1), request_key=key),
        lambda: lend(world, (world.cable, 1), request_key=key, user=second),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.RequestKeyReused), repr(errors[0])
    assert ToolLoan.objects.count() == 1
    assert_invariants()


@pytest.mark.parametrize('quantity', [4, 2])      # the whole loan, and half of it
def test_double_return_at_once(world, real_exit_guards, quantity):
    loan = lend(world, (world.grinder, 4)).loans[0]
    done, errors = _split(_together(
        *[lambda: give_back(world, (loan, quantity, 'DAMAGED', 'x'))] * 2
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.DuplicateReturn), repr(errors[0])
    assert ToolReturn.objects.count() == 1
    assert figures(world.central, world.grinder) == (10, 4 - quantity, quantity)
    assert_invariants()


def test_two_different_returns_cannot_exceed_the_pending(world):
    loan = lend(world, (world.grinder, 4)).loans[0]
    done, errors = _split(_together(
        lambda: give_back(world, (loan, 3)), lambda: give_back(world, (loan, 2)),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.ReturnExceedsPending), repr(errors[0])
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_loan_against_an_exit(world, attempt):
    done, errors = _split(_together(
        lambda: lend(world, (world.grinder, 7)),
        lambda: movements.register_exit_batch(
            [{'inventory_id': world.grinder.pk, 'quantity': D(7)}], _fresh(world.central), None,
            'EMPLOYEE', 'X', None, None, '', world.central_keeper,
        ),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], (tool_loans.InsufficientAvailableStock, ValueError)), repr(errors[0])
    assert figures(world.central, world.grinder) in ((10, 7, 0), (3, 0, 0))
    assert_invariants()


def test_cancel_against_return(world):
    loan = lend(world, (world.grinder, 2)).loans[0]
    done, errors = _split(_together(
        lambda: tool_loans.cancel_loan(user=world.central_keeper, loan_id=loan.pk, reason='x'),
        lambda: give_back(world, (loan, 1)),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], (tool_loans.LoanClosed, tool_loans.LoanHasReturns)), repr(errors[0])
    assert_invariants()


def test_opposite_item_order_does_not_deadlock(world):
    done, errors = _split(_together(
        lambda: lend(world, (world.grinder, 1), (world.cable, 1)),
        lambda: lend(world, (world.cable, 1), (world.grinder, 1)),
    ))
    assert not errors, errors
    assert_invariants()
