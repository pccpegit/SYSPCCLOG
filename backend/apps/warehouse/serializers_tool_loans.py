"""Serializers of the tool and equipment loans (SYSPCC-052). Never DNI nor badge numbers."""
from rest_framework import serializers

from apps.core.enums import ToolLoanKindChoices, ToolReturnConditionChoices
from apps.warehouse.serializers import (
    MAX_BATCH_ITEMS,
    MAX_BIGINT,
    WarehouseRefField,
    validate_not_future,
)
from apps.warehouse.serializers_transfers import _text
from apps.warehouse.serializers_warehouses import warehouse_ref
from apps.warehouse.services import tool_loans

NOTE_LENGTH = 300
_FORM_NOT_SENT = 'No se pudo enviar el formulario. Actualice la pantalla e intente nuevamente.'
_datetime = serializers.DateTimeField()


def _id_field(**kwargs):
    return serializers.IntegerField(min_value=1, max_value=MAX_BIGINT, **kwargs)


def _quantity_field():
    # No minimum here: zero and negative answer TOOL_LOAN_EMPTY (the service).
    return serializers.DecimalField(max_digits=12, decimal_places=3)


class _OneLineField(serializers.CharField):
    """A name or position: visible text on one line."""

    def __init__(self, max_length: int, **kwargs):
        super().__init__(
            max_length=max_length, required=False, allow_blank=True, allow_null=True, default='',
            error_messages={'max_length': 'Este texto admite como máximo {max_length} caracteres.'},
            **kwargs,
        )

    def to_internal_value(self, data):
        value = ' '.join(super().to_internal_value(data).split())
        _text(self.max_length).run_validators(value)
        return value


class LoanLineSerializer(serializers.Serializer):
    inventory_id = _id_field()
    quantity = _quantity_field()
    note = _text(NOTE_LENGTH)


class LoanCreateSerializer(serializers.Serializer):
    warehouse = WarehouseRefField()
    personal = _id_field(required=False, allow_null=True)
    worker_name = _OneLineField(255)
    worker_position = _OneLineField(200)
    kind = serializers.ChoiceField(
        choices=ToolLoanKindChoices.choices, required=False, default=ToolLoanKindChoices.REGULAR,
    )
    loan_date = serializers.DateField(required=False, allow_null=True, validators=[validate_not_future])
    due_date = serializers.DateField(required=False, allow_null=True)
    request_key = serializers.UUIDField(
        error_messages=dict.fromkeys(('invalid', 'required', 'null'), _FORM_NOT_SENT),
    )
    items = LoanLineSerializer(many=True, required=False, default=list, max_length=MAX_BATCH_ITEMS)


class ReturnLineSerializer(serializers.Serializer):
    loan_id = _id_field()
    quantity = _quantity_field()
    condition = serializers.ChoiceField(
        choices=ToolReturnConditionChoices.choices, required=False, allow_blank=True,
        default=ToolReturnConditionChoices.OK,
    )
    note = _text(NOTE_LENGTH)


class LoanReturnSerializer(serializers.Serializer):
    warehouse = WarehouseRefField()
    returned_on = serializers.DateField(required=False, allow_null=True, validators=[validate_not_future])
    items = ReturnLineSerializer(many=True, required=False, default=list, max_length=MAX_BATCH_ITEMS)


class LoanCancelSerializer(serializers.Serializer):
    reason = _text(NOTE_LENGTH)


class OutOfServiceCreateSerializer(serializers.Serializer):
    warehouse = WarehouseRefField()
    inventory_id = _id_field()
    quantity = _quantity_field()
    # Free text here: the service validates the reason and demands the note, each with its error.
    reason = serializers.CharField(required=False, allow_blank=True, allow_null=True, default='')
    note = _text(NOTE_LENGTH)
    reported_on = serializers.DateField(required=False, allow_null=True)


class OutOfServiceResolveSerializer(serializers.Serializer):
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=3, required=False, allow_null=True, default=None,
    )
    note = _text(NOTE_LENGTH)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _quantity(value) -> str:
    return f'{value:.3f}'


def _date(value):
    return value.isoformat() if value else None


def _moment(value):
    return _datetime.to_representation(value) if value else None


def _user_ref(user) -> dict:
    return {'id': user.pk, 'full_name': user.get_full_name() or user.username}


def inventory_ref(inventory) -> dict:
    return {
        'id': inventory.pk,
        'product_code': inventory.product_code,
        'description': inventory.description,
        'unit': inventory.unit,
        'item_type': inventory.item_type,
        'serial_number': inventory.serial_number,
    }


def loan_data(loan) -> dict:
    return {
        'id': loan.pk,
        'warehouse': warehouse_ref(loan.warehouse),
        'inventory': inventory_ref(loan.inventory),
        'quantity': _quantity(loan.quantity),
        'closed_quantity': _quantity(loan.closed_quantity),
        'pending_quantity': _quantity(loan.pending_quantity),
        'worker': {
            'personal_id': loan.personal_id,
            'name': loan.worker_name,
            'position': loan.worker_position,
            'key': loan.worker_key,
            'is_active': tool_loans.worker_is_active(loan),
        },
        'kind': loan.kind,
        'kind_display': loan.get_kind_display(),
        'loan_date': _date(loan.loan_date),
        'due_date': _date(loan.due_date),
        'is_overdue': tool_loans.is_overdue(loan),
        'status': tool_loans.loan_status(loan),
        'note': loan.note,
        'closed_at': _moment(loan.closed_at),
        'cancelled_at': _moment(loan.cancelled_at),
        'cancel_reason': loan.cancel_reason,
        'registered_by': _user_ref(loan.registered_by),
        'created_at': _moment(loan.created_at),
    }


def return_data(event) -> dict:
    return {
        'id': event.pk,
        'loan_id': event.loan_id,
        'quantity': _quantity(event.quantity),
        'condition': event.condition,
        'condition_display': event.get_condition_display(),
        'returned_on': _date(event.returned_on),
        'note': event.note,
        'received_by': _user_ref(event.received_by),
        'created_at': _moment(event.created_at),
    }


def loan_detail_data(loan) -> dict:
    return {**loan_data(loan), 'returns': [return_data(event) for event in loan.returns.all()]}


def out_of_service_data(record, permissions: tool_loans.OutOfServicePermissions) -> dict:
    """
    ``record`` hydrated by the service (no query per record). ``permissions``: one per request,
    of who is asking.
    """
    loan = tool_loans.record_loan(record)
    adjustment = record.adjustment
    return {
        'id': record.pk,
        'loan_id': loan.pk if loan else None,
        'warehouse': warehouse_ref(record.warehouse),
        'inventory': inventory_ref(record.inventory),
        'quantity': _quantity(record.quantity),
        'reason': record.reason,
        'reason_display': record.get_reason_display(),
        'note': record.note,
        'reported_on': _date(record.reported_on),
        'reported_by': _user_ref(record.reported_by),
        'source': tool_loans.record_source(record),
        'worker': {'name': loan.worker_name, 'position': loan.worker_position} if loan else None,
        'status': tool_loans.record_status(record),
        'resolution': record.resolution,
        'resolution_display': tool_loans.resolution_label(record),
        'resolved_on': _date(record.resolved_on),
        'resolved_by': _user_ref(record.resolved_by) if record.resolved_by else None,
        'resolution_note': record.resolution_note,
        'adjustment': (
            {'id': adjustment.pk, 'movement_number': adjustment.movement_number}
            if adjustment else None
        ),
        'can_repair': permissions.can_repair(record),
        'can_write_off': permissions.can_write_off(record),
    }


def worker_row_data(row: dict) -> dict:
    return {**row, 'oldest_loan_date': _date(row['oldest_loan_date'])}
