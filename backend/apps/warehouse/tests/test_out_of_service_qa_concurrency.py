"""
SYSPCC-054 (QA): races of the write-off and of the partial resolutions with REAL threads. Only
PostgreSQL. ``slow_checks`` widens the window between reading the locked rows and writing them, so
a missing lock fails every time instead of now and then.
"""
import time

import pytest
from django.db import connection

from apps.core.enums import RoleChoices
from apps.warehouse.models import InventoryMovement, ToolOutOfService
from apps.warehouse.services import movements, tool_loans, transfers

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


@pytest.fixture
def slow_checks(monkeypatch):
    """Both the record rules and the adjustment pause after having read the rows."""
    real_integer = tool_loans.requires_integer_quantity
    real_number = movements._generate_movement_number

    def integer(unit):
        time.sleep(0.3)
        return real_integer(unit)

    def number(kind):
        time.sleep(0.3)
        return real_number(kind)

    monkeypatch.setattr(tool_loans, 'requires_integer_quantity', integer)
    monkeypatch.setattr(movements, '_generate_movement_number', number)


def _balance(world):
    return figures(world.central, world.grinder)


@pytest.mark.parametrize('attempt', range(2))
def test_two_partial_write_offs_of_one_record(world, slow_checks, attempt):
    record = mark(world, quantity=4)
    other = make_user('t_chief_2', RoleChoices.LOGISTICS_CHIEF)
    done, errors = _split(_together(
        lambda: write_off(world, record, 1, user=world.chief),
        lambda: write_off(world, record, 2, user=other),
    ))
    assert not errors, errors
    assert _balance(world) == (7, 0, 1)
    assert InventoryMovement.objects.filter(movement_type='ADJUSTMENT').count() == 2
    assert_invariants()


@pytest.mark.parametrize('attempt', range(2))
def test_two_partial_write_offs_that_exceed_the_record(world, slow_checks, attempt):
    record = mark(world, quantity=4)
    done, errors = _split(_together(
        lambda: write_off(world, record, 2, user=world.chief),
        lambda: write_off(world, record, 3, user=world.supervisor),
    ))
    assert len(done) == 1 and len(errors) == 1, errors
    assert isinstance(errors[0], tool_loans.QuantityExceedsRecord), repr(errors[0])
    assert _balance(world) in ((8, 0, 2), (7, 0, 1))
    assert_invariants()


@pytest.mark.parametrize('attempt', range(2))
def test_partial_repair_against_partial_write_off_of_two_records_of_an_item(
    world, slow_checks, attempt,
):
    first = mark(world, quantity=3)
    second = mark(world, quantity=4, note='otra')
    done, errors = _split(_together(
        lambda: repair(world, first, 1), lambda: write_off(world, second, 2),
    ))
    assert not errors, errors
    assert _balance(world) == (8, 0, 4)
    assert_invariants()


@pytest.mark.parametrize('taken, expected', [(7, 'both'), (8, 'adjustment refused')])
def test_write_off_against_a_manual_adjustment(world, slow_checks, taken, expected):
    record = mark(world, quantity=3)
    done, errors = _split(_together(
        lambda: write_off(world, record),
        lambda: movements.register_adjustment(
            world.grinder, D(-taken), _fresh(world.central), None, 'conteo', world.supervisor),
    ))
    if expected == 'both':
        assert not errors, errors
        assert _balance(world) == (0, 0, 0)
    else:
        assert len(errors) == 1 and isinstance(errors[0], ValueError), errors
        assert _balance(world) == (7, 0, 0)
    assert_invariants()


def test_write_off_against_an_exit_and_a_loan(world, slow_checks):
    record = mark(world, quantity=3)
    done, errors = _split(_together(
        lambda: write_off(world, record),
        lambda: movements.register_exit_batch(
            [{'inventory_id': world.grinder.pk, 'quantity': D(4)}], _fresh(world.central), None,
            'EMPLOYEE', 'X', None, None, '', world.central_keeper,
        ),
        lambda: lend(world, (world.grinder, 3), warehouse=_fresh(world.central)),
    ))
    assert not errors, errors
    assert _balance(world) == (3, 3, 0)
    assert_invariants()


def test_write_off_against_a_transfer(world, slow_checks):
    record = mark(world, quantity=3)
    done, errors = _split(_together(
        lambda: write_off(world, record),
        lambda: transfers.create_transfer(
            user=world.central_keeper, origin=_fresh(world.central), destination=world.a.pk,
            items=[{'inventory': world.grinder, 'quantity': D(7)}],
        ),
    ))
    assert not errors, errors
    assert _balance(world) == (0, 0, 0)
    assert_invariants()


def test_the_first_adjustments_of_the_year_do_not_end_in_an_error(world, slow_checks):
    """No AJU row to lock yet: the numbering collides and the write-off retries."""
    first = mark(world, quantity=1)
    second = mark(world, world.cable, 1)
    done, errors = _split(_together(
        lambda: write_off(world, first), lambda: write_off(world, second),
    ))
    assert not errors, errors
    numbers = InventoryMovement.objects.filter(movement_type='ADJUSTMENT').values_list(
        'movement_number', flat=True)
    assert len(set(numbers)) == 2
    assert ToolOutOfService.objects.filter(resolution='').count() == 0
    assert_invariants()
