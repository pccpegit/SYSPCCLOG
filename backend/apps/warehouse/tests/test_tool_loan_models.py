"""
SYSPCC-052: database constraints of loans, returns and unserviceable units.

All person names are INVENTED.
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.warehouse.models import (
    InventoryMovement,
    ToolLoan,
    ToolOutOfService,
    ToolReturn,
)

pytestmark = pytest.mark.django_db

TODAY = date(2027, 1, 4)


@pytest.fixture
def item(make_item):
    return make_item('HER000001', 'TALADRO PERCUTOR', 'UND', stock=10)


@pytest.fixture
def make_loan(central_warehouse, central_store, item):
    def _make(**fields):
        values = {
            'warehouse': central_store, 'inventory': item, 'quantity': Decimal('2'),
            'worker_name': 'Prueba Inventada, Ana', 'worker_key': 'ana inventada prueba',
            'loan_date': TODAY, 'request_key': uuid.uuid4(),
            'registered_by': central_warehouse, **fields,
        }
        return ToolLoan.objects.create(**values)
    return _make


@pytest.fixture
def make_return(central_warehouse, make_loan):
    def _make(loan=None, **fields):
        values = {
            'loan': loan or make_loan(), 'quantity': Decimal('1'), 'returned_on': TODAY,
            'received_by': central_warehouse, **fields,
        }
        return ToolReturn.objects.create(**values)
    return _make


@pytest.fixture
def make_record(central_warehouse, central_store, item):
    def _make(**fields):
        values = {
            'warehouse': central_store, 'inventory': item, 'quantity': Decimal('1'),
            'reason': 'DAMAGED', 'note': 'Cable roto', 'reported_on': TODAY,
            'reported_by': central_warehouse, **fields,
        }
        return ToolOutOfService.objects.create(**values)
    return _make


def _rejected(constraint, call, **kwargs):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        call(**kwargs)
    # SQLite names CHECKs but reports a unique violation by its columns.
    if connection.vendor == 'postgresql' or not constraint.startswith('uniq_'):
        assert constraint in str(error.value)


def _cancelled(user, **extra):
    now = timezone.now()
    return {
        'closed_at': now, 'cancelled_at': now, 'cancelled_by': user,
        'cancel_reason': 'Registro equivocado', **extra,
    }


# -- ToolLoan -----------------------------------------------------------------

def test_loan_defaults(make_loan):
    loan = make_loan()
    loan.refresh_from_db()

    assert (loan.closed_quantity, loan.kind, loan.note, loan.worker_position) == (0, 'REGULAR', '', '')
    assert loan.personal is None and loan.due_date is None
    assert loan.closed_at is None and loan.cancelled_at is None and loan.cancel_reason == ''
    assert loan.is_open and loan.pending_quantity == 2


@pytest.mark.parametrize('quantity', ['0', '-1'])
def test_loan_quantity_must_be_positive(make_loan, quantity):
    # A negative quantity also breaks the closed range: either name is right.
    with pytest.raises(IntegrityError), transaction.atomic():
        make_loan(quantity=Decimal(quantity))


@pytest.mark.parametrize('closed', ['-0.001', '2.001'])
def test_closed_quantity_out_of_range(make_loan, closed):
    loan = make_loan()

    with pytest.raises(IntegrityError) as error, transaction.atomic():
        ToolLoan.objects.filter(pk=loan.pk).update(closed_quantity=Decimal(closed))
    assert 'chk_toolloan_' in str(error.value)


def test_partial_return_stays_open(make_loan):
    loan = make_loan(closed_quantity=Decimal('1.999'))

    assert loan.is_open and loan.pending_quantity == Decimal('0.001')


def test_fully_returned_loan_is_closed(make_loan):
    loan = make_loan(closed_quantity=Decimal('2'), closed_at=timezone.now())

    assert not loan.is_open and loan.pending_quantity == 0


@pytest.mark.parametrize('closed, is_closed', [
    ('2', False),  # everything back but still open
    ('1', True),   # closed with units out
    ('0', True),   # closed without being cancelled
])
def test_state_must_match_returned_quantity(make_loan, closed, is_closed):
    _rejected(
        'chk_toolloan_state', make_loan,
        closed_quantity=Decimal(closed), closed_at=timezone.now() if is_closed else None,
    )


def test_cancelled_loan(make_loan, central_warehouse):
    loan = make_loan(**_cancelled(central_warehouse))

    assert not loan.is_open and loan.pending_quantity == 0


@pytest.mark.parametrize('override', [
    {'closed_at': None},                   # cancelled but still open
    {'closed_quantity': Decimal('1')},     # cancelled with returns
    {'closed_quantity': Decimal('2')},
])
def test_cancelled_loan_must_be_closed_with_nothing_returned(make_loan, central_warehouse, override):
    _rejected('chk_toolloan_state', make_loan, **_cancelled(central_warehouse, **override))


@pytest.mark.parametrize('override', [{'cancelled_by': None}, {'cancel_reason': ''}])
def test_cancellation_needs_who_and_why(make_loan, central_warehouse, override):
    _rejected('chk_toolloan_cancel_data', make_loan, **_cancelled(central_warehouse, **override))


@pytest.mark.parametrize('field', ['cancelled_by', 'cancel_reason'])
def test_cancel_data_without_cancellation_date(make_loan, central_warehouse, field):
    value = central_warehouse if field == 'cancelled_by' else 'Sin fecha'

    _rejected('chk_toolloan_cancel_data', make_loan, **{field: value})


def test_due_date(make_loan):
    make_loan(due_date=TODAY)

    _rejected('chk_toolloan_due_date', make_loan, due_date=TODAY - timedelta(days=1))


@pytest.mark.parametrize('field, value, constraint', [
    ('worker_name', '', 'chk_toolloan_worker_name'),
    ('worker_key', '', 'chk_toolloan_worker_key'),
    ('kind', 'WEEKLY', 'chk_toolloan_kind_valid'),
])
def test_loan_required_and_valid_values(make_loan, field, value, constraint):
    _rejected(constraint, make_loan, **{field: value})


def test_request_key_is_unique_per_item(make_loan, make_item):
    key = uuid.uuid4()
    make_loan(request_key=key)
    make_loan(request_key=key, inventory=make_item('HER000002'))  # another line, same form

    _rejected('uniq_toolloan_request_item', make_loan, request_key=key)


def test_deleting_personal_keeps_the_snapshot(make_loan, make_personal):
    person = make_personal('Prueba Inventada, Luis')
    loan = make_loan(personal=person, worker_key=f'p:{person.pk}', worker_name=person.apellidos_nombres)

    person.delete()

    loan.refresh_from_db()
    assert loan.personal is None
    assert loan.worker_name == 'Prueba Inventada, Luis'
    assert loan.worker_key.startswith('p:')


@pytest.mark.parametrize('attribute', ['warehouse', 'inventory', 'registered_by'])
def test_loan_protects_its_references(make_loan, attribute):
    target = getattr(make_loan(), attribute)

    with pytest.raises(ProtectedError), transaction.atomic():
        target.delete()


# -- ToolReturn ---------------------------------------------------------------

def test_return_defaults(make_return):
    event = make_return()

    assert (event.condition, event.note) == ('OK', '')
    assert list(event.loan.returns.all()) == [event]


@pytest.mark.parametrize('fields, constraint', [
    ({'quantity': Decimal('0')}, 'chk_toolreturn_quantity_positive'),
    ({'quantity': Decimal('-1')}, 'chk_toolreturn_quantity_positive'),
    ({'condition': 'BROKEN', 'note': 'x'}, 'chk_toolreturn_condition_valid'),
    ({'condition': 'DAMAGED'}, 'chk_toolreturn_note_required'),
    ({'condition': 'LOST'}, 'chk_toolreturn_note_required'),
])
def test_return_constraints(make_return, fields, constraint):
    _rejected(constraint, make_return, **fields)


def test_damaged_return_with_note(make_return):
    assert make_return(condition='DAMAGED', note='Cable roto').pk


def test_loan_with_returns_cannot_be_deleted(make_return):
    loan = make_return().loan

    with pytest.raises(ProtectedError), transaction.atomic():
        loan.delete()


# -- ToolOutOfService ---------------------------------------------------------

def test_record_defaults(make_record):
    record = make_record()

    assert (record.resolution, record.resolution_note) == ('', '')
    assert record.resolved_by is None and record.resolved_on is None
    assert record.source_return is None and record.adjustment is None


@pytest.mark.parametrize('fields, constraint', [
    ({'quantity': Decimal('0')}, 'chk_toolout_quantity_positive'),
    ({'note': ''}, 'chk_toolout_note_required'),
    ({'reason': 'STOLEN'}, 'chk_toolout_reason_valid'),
    ({'resolved_on': TODAY}, 'chk_toolout_resolution_data'),
    ({'resolution_note': 'Sin resolver'}, 'chk_toolout_resolution_data'),
    ({'resolution': 'REPAIRED'}, 'chk_toolout_resolution_data'),
    ({'resolution': 'REPAIRED', 'resolved_on': TODAY}, 'chk_toolout_resolution_data'),
])
def test_record_constraints(make_record, fields, constraint):
    _rejected(constraint, make_record, **fields)


def test_resolution_data_while_pending_or_incomplete(make_record, central_warehouse):
    _rejected('chk_toolout_resolution_data', make_record, resolved_by=central_warehouse)
    _rejected(
        'chk_toolout_resolution_data', make_record,
        resolution='WRITTEN_OFF', resolved_by=central_warehouse,
    )
    _rejected(
        'chk_toolout_resolution_valid', make_record,
        resolution='SOLD', resolved_by=central_warehouse, resolved_on=TODAY,
    )


@pytest.mark.parametrize('resolution', ['REPAIRED', 'WRITTEN_OFF'])
def test_resolved_record(make_record, central_warehouse, resolution):
    record = make_record(resolution=resolution, resolved_by=central_warehouse, resolved_on=TODAY)

    assert record.pk


def test_adjustment_only_on_write_off(make_record, central_warehouse, item):
    movement = InventoryMovement.objects.create(
        movement_number='MOV-TEST-1', inventory=item, movement_type='ADJUSTMENT',
        quantity=Decimal('-1'), warehouse='CENTRAL', registered_by=central_warehouse,
    )
    resolved = {'resolved_by': central_warehouse, 'resolved_on': TODAY, 'adjustment': movement}

    _rejected('chk_toolout_adjustment', make_record, adjustment=movement)
    _rejected('chk_toolout_adjustment', make_record, resolution='REPAIRED', **resolved)
    assert make_record(resolution='WRITTEN_OFF', **resolved).pk
    with pytest.raises(ProtectedError), transaction.atomic():
        movement.delete()


def test_split_records_share_the_return_which_is_protected(make_record, make_return):
    event = make_return(condition='DAMAGED', note='Cable roto')
    make_record(source_return=event)
    make_record(source_return=event)

    assert event.out_of_service.count() == 2
    with pytest.raises(ProtectedError), transaction.atomic():
        event.delete()
