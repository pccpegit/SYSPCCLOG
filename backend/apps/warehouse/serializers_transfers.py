"""Serializers of the transfers between warehouses (SYSPCC-047)."""
import unicodedata
from decimal import Decimal

from rest_framework import serializers

from apps.core.enums import TransferResolutionChoices, TransferStatusChoices
from apps.warehouse.models import Inventory
from apps.warehouse.serializers import (
    MAX_BATCH_ITEMS,
    MAX_BIGINT,
    MAX_NOTES_LENGTH,
    WarehouseRefField,
    validate_integer_quantity,
    validate_not_future,
)
from apps.warehouse.serializers_warehouses import warehouse_ref
from apps.warehouse.services import site_locations
from apps.warehouse.services import transfers as transfers_svc

_datetime = serializers.DateTimeField()


_LINE_BREAKS = frozenset('\n\r\t')
_REJECTED_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Cn'})     # control, invisible, unassigned


def _visible_text(value: str):
    if any(
        unicodedata.category(char) in _REJECTED_CATEGORIES and char not in _LINE_BREAKS
        for char in value or ''
    ):
        raise serializers.ValidationError('El texto contiene caracteres no válidos.')


def _text(max_length: int = MAX_NOTES_LENGTH):
    """Optional free text; the services decide when it is mandatory (each with its own code)."""
    return serializers.CharField(
        validators=[_visible_text], max_length=max_length, required=False, allow_blank=True, allow_null=True, default='',
        error_messages={'max_length': 'Este texto admite como máximo {max_length} caracteres.'},
    )


def _quantity():
    # No minimum here: zero and negative answer TRANSFER_EMPTY / a validation on reception.
    return serializers.DecimalField(max_digits=12, decimal_places=3)


class TransferLineSerializer(serializers.Serializer):
    inventory = serializers.PrimaryKeyRelatedField(
        queryset=Inventory.objects.all(),
        error_messages={'does_not_exist': 'El ítem seleccionado no existe.'},
    )
    quantity = _quantity()

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


class TransferCreateSerializer(serializers.Serializer):
    origin = WarehouseRefField()
    destination = serializers.CharField(
        max_length=40,
        error_messages={
            'required': 'Seleccione el almacén de destino.',
            'null': 'Seleccione el almacén de destino.',
            'blank': 'Seleccione el almacén de destino.',
        },
    )
    items = TransferLineSerializer(many=True, required=False, default=list, max_length=MAX_BATCH_ITEMS)
    notes = _text()
    movement_date = serializers.DateField(
        required=False, allow_null=True, validators=[validate_not_future],
    )


class ReceptionLineSerializer(serializers.Serializer):
    inventory = serializers.IntegerField(min_value=1, max_value=MAX_BIGINT)
    quantity_received = serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0'),
        error_messages={'min_value': 'La cantidad recibida no puede ser negativa.'},
    )
    line_note = _text(500)


class TransferReceiveSerializer(serializers.Serializer):
    items = ReceptionLineSerializer(many=True, required=False, default=list, max_length=MAX_BATCH_ITEMS)
    note = _text()
    reception_date = serializers.DateField(
        required=False, allow_null=True, validators=[validate_not_future],
    )

    def validate(self, attrs):
        units = dict(Inventory.objects.filter(
            pk__in=[line['inventory'] for line in attrs['items']],
        ).values_list('pk', 'unit'))
        transfer = self.context.get('transfer')
        sent = {}
        if transfer is not None and transfer.request_id:
            # A request delivery may carry fractions of a whole-piece unit: what was sent must
            # always be receivable.
            sent = dict(transfer.items.values_list('inventory_id', 'quantity_sent'))
        for line in attrs['items']:
            if line['inventory'] in units and line['quantity_received'] != sent.get(line['inventory']):
                validate_integer_quantity(
                    Inventory(unit=units[line['inventory']]), line['quantity_received'],
                )
        return attrs


class TransferCancelSerializer(serializers.Serializer):
    reason = _text(500)


class TransferResolveSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=TransferResolutionChoices.choices)
    note = _text()


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _user_ref(user) -> dict | None:
    if user is None:
        return None
    return {'id': user.pk, 'full_name': user.get_full_name() or user.username}


def _moment(value):
    return _datetime.to_representation(value) if value else None


def _quantity_text(value):
    return None if value is None else f'{value:.3f}'


def transfer_data(transfer, *, capabilities: dict, items_count: int, total_sent) -> dict:
    """List element; ``capabilities`` are the ``can_*`` flags of the reader."""
    has_difference = transfer.status == TransferStatusChoices.RECEIVED_WITH_DIFFERENCE
    return {
        'id': transfer.pk,
        'transfer_number': transfer.transfer_number,
        'status': transfer.status,
        'status_display': transfer.get_status_display(),
        'origin': warehouse_ref(transfer.origin),
        'destination': warehouse_ref(transfer.destination),
        'guide_number': transfer.out_group.internal_guide_number,
        'movement_date': transfer.out_group.movement_date.isoformat(),
        'notes': transfer.notes,
        'created_by': _user_ref(transfer.created_by),
        'created_at': _moment(transfer.created_at),
        'received_by': _user_ref(transfer.received_by),
        'received_at': _moment(transfer.received_at),
        'reception_date': transfer.reception_date.isoformat() if transfer.reception_date else None,
        'difference_note': transfer.difference_note,
        'request': (
            {'id': transfer.request_id, 'request_number': transfer.request.rq_number}
            if transfer.request_id else None
        ),
        'cancelled_by': _user_ref(transfer.cancelled_by),
        'cancelled_at': _moment(transfer.cancelled_at),
        'cancel_reason': transfer.cancel_reason,
        'difference': {
            'has_difference': has_difference,
            'resolved': bool(transfer.resolution),
            'resolution': transfer.resolution or None,
            'resolution_note': transfer.resolution_note,
            'resolved_by': _user_ref(transfer.resolved_by),
            'resolved_at': _moment(transfer.resolved_at),
        },
        'items_count': items_count,
        'total_sent': _quantity_text(total_sent),
        'out_group_id': transfer.out_group_id,
        'in_group_id': transfer.in_group_id,
        **capabilities,
    }


def _origin_locations(transfer, lines) -> dict:
    """``{inventory_id: text}`` of where each item is in the origin (same rule as the inventory)."""
    source = site_locations.location_source([transfer.origin])
    texts = {}
    if source == site_locations.SOURCE_SITE:
        texts = site_locations.site_locations_by_key(
            [transfer.origin], [line.inventory_id for line in lines],
        )
    return {
        line.inventory_id: site_locations.shown_location(
            source, line.inventory,
            site_text=texts.get((line.inventory_id, transfer.origin_id), ''),
        )
        for line in lines
    }


def transfer_detail_data(transfer, *, capabilities: dict, reaches_origin: bool) -> dict:
    lines = list(transfer.items.select_related('inventory').order_by('pk'))
    locations = _origin_locations(transfer, lines) if reaches_origin else {}
    data = transfer_data(
        transfer, capabilities=capabilities, items_count=len(lines),
        total_sent=sum(line.quantity_sent for line in lines),
    )
    if transfer.request_id and transfer.resolution:
        data.update(transfers_svc.request_delivery_outcome(transfer))
    data['items'] = [
        {
            'inventory': {
                'id': line.inventory_id,
                'product_code': line.inventory.product_code,
                'description': line.inventory.description,
                'unit': line.inventory.unit,
            },
            'quantity_sent': _quantity_text(line.quantity_sent),
            'quantity_received': _quantity_text(line.quantity_received),
            'difference': (
                None if line.quantity_received is None
                else _quantity_text(line.quantity_sent - line.quantity_received)
            ),
            'line_note': line.line_note,
            'origin_location': locations.get(line.inventory_id) or None,
        }
        for line in lines
    ]
    return data
