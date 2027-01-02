"""
SYSPCC-054: REAL concurrency (threads, separate connections) on unserviceable units. Only
PostgreSQL: ``select_for_update()`` is a no-op in SQLite.
"""
import pytest
from django.db import connection

from apps.core.enums import RoleChoices
from apps.warehouse.models import InventoryMovement, ToolOutOfService
from apps.warehouse.services import movements, tool_loans

from .conftest import make_user
from .test_out_of_service_service import mark, repair, write_off
from .test_tool_loans_concurrency import _fresh, _split, _together
from .tool_loan_world import D, assert_invariants, figures, lend, loan_world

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


def _adjustments():
    return InventoryMovement.objects.filter(movement_type='ADJUSTMENT').count()


@pytest.mark.parametrize('attempt', range(3))
def test_two_write_offs_of_the_same_record(world, attempt):
    record = mark(world, quantity=3)
    other = make_user('t_chief_2', RoleChoices.LOGISTICS_CHIEF)
    done, errors = _split(_together(
        lambda: write_off(world, record, user=world.chief),
        lambda: write_off(world, record, user=other),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.OutOfServiceResolved), repr(errors[0])
    assert figures(world.central, world.grinder) == (7, 0, 0) and _adjustments() == 1
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_double_click_on_a_partial_write_off(world, real_exit_guards, attempt):
    record = mark(world, quantity=4)
    done, errors = _split(_together(*[lambda: write_off(world, record, 2)] * 2))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.DuplicateResolution), repr(errors[0])
    assert figures(world.central, world.grinder) == (8, 0, 2) and _adjustments() == 1
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_repair_against_write_off(world, attempt):
    record = mark(world, quantity=3)
    done, errors = _split(_together(
        lambda: repair(world, record), lambda: write_off(world, record),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.OutOfServiceResolved), repr(errors[0])
    assert figures(world.central, world.grinder) in ((10, 0, 0), (7, 0, 0))
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_write_offs_of_different_items_get_their_own_movement_number(world, attempt):
    """Different stock rows: only the adjustment numbering is shared."""
    seed = mark(world, quantity=1)
    write_off(world, seed)                       # so there is a number to collide on
    first = mark(world, quantity=1)
    second = mark(world, world.cable, 1)
    third = mark(world, world.drill, 1)
    done, errors = _split(_together(
        *[lambda r=r: write_off(world, r) for r in (first, second, third)]
    ))
    assert not errors, errors
    assert len({d.resolved.adjustment.movement_number for d in done}) == 3
    assert ToolOutOfService.objects.filter(resolution='').count() == 0
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_mark_against_a_loan(world, attempt):
    done, errors = _split(_together(
        lambda: mark(world, quantity=7, warehouse=_fresh(world.central)),
        lambda: lend(world, (world.grinder, 7)),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.InsufficientAvailableStock), repr(errors[0])
    assert figures(world.central, world.grinder) in ((10, 7, 0), (10, 0, 7))
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_mark_against_an_exit(world, attempt):
    done, errors = _split(_together(
        lambda: mark(world, quantity=7),
        lambda: movements.register_exit_batch(
            [{'inventory_id': world.grinder.pk, 'quantity': D(7)}], _fresh(world.central), None,
            'EMPLOYEE', 'X', None, None, '', world.central_keeper,
        ),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], (tool_loans.InsufficientAvailableStock, ValueError)), repr(errors[0])
    assert figures(world.central, world.grinder) in ((10, 0, 7), (3, 0, 0))
    assert_invariants()


@pytest.mark.parametrize('attempt', range(3))
def test_two_marks_that_together_exceed_the_available(world, attempt):
    done, errors = _split(_together(
        lambda: mark(world, quantity=6), lambda: mark(world, quantity=6, user=world.chief),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.InsufficientAvailableStock), repr(errors[0])
    assert figures(world.central, world.grinder) == (10, 0, 6)
    assert_invariants()


def test_double_mark_at_once(world, real_exit_guards):
    done, errors = _split(_together(*[lambda: mark(world, quantity=2)] * 2))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.DuplicateOutOfService), repr(errors[0])
    assert figures(world.central, world.grinder) == (10, 0, 2)
    assert_invariants()
