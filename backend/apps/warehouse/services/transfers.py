"""
Transfers between warehouses (SYSPCC-047): create, receive, cancel, settle the difference.

Stock only moves through ``register_exit_batch`` / ``register_entry_batch``; this module adds the
state of the transfer around them, in the same transaction.

Lock order (extends the one of the movements, see ``services/guides.py``)::

    Request -> RequestItem -> WarehouseTransfer -> Warehouse (shared, by id)
        -> InventoryStock (by inventory id) -> GuideSequence

Receive, cancel and settle lock the transfer row first: they are serialized, and the second one
finds the new state. An entry voucher leaves the lock of its stock rows to
``register_entry_batch`` (it takes the voucher number first, like any entry).
"""
import logging
from decimal import Decimal
from functools import wraps

from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.core.enums import (
    MovementDestinationChoices,
    RoleChoices,
    TransferResolutionChoices,
    TransferStatusChoices,
    WarehouseKindChoices,
)
from apps.warehouse.models import Warehouse, WarehouseTransfer, WarehouseTransferItem
from apps.warehouse.services import access, movements
from apps.warehouse.services.availability import held_suffix
from apps.warehouse.services.scope import (
    get_central_warehouse,
    get_or_create_stock,
    lock_warehouse_shared,
)

logger = logging.getLogger(__name__)

DESTINATION_KINDS = (WarehouseKindChoices.CENTRAL, WarehouseKindChoices.PROJECT)
RESOLVER_ROLES = frozenset({RoleChoices.LOGISTICS_CHIEF, RoleChoices.LOGISTICS_SUPERVISOR})
_NUMBERING_ATTEMPTS = 3
_NUMBER_COLUMNS = ('group_number', 'movement_number')
# Free-text action of the request history (not a workflow action).
DIFFERENCE_SETTLED_ACTION = 'TRANSFER_DIFFERENCE_SETTLED'
_ZERO = Decimal('0')


# ---------------------------------------------------------------------------
# Errors (code = the stable value of the API contract)
# ---------------------------------------------------------------------------

class _BadRequest(APIException):
    status_code = status.HTTP_400_BAD_REQUEST


class _Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT


class TransferSameWarehouse(_BadRequest):
    default_detail = 'El almacén de destino debe ser distinto del almacén de origen.'
    default_code = 'TRANSFER_SAME_WAREHOUSE'


class TransferDestinationInvalid(_BadRequest):
    default_detail = 'Solo puede trasladar material al Almacén Central o a un almacén de obra.'
    default_code = 'TRANSFER_DESTINATION_INVALID'


class TransferEmpty(_BadRequest):
    default_detail = 'Agregue al menos un ítem e indique una cantidad mayor que cero en cada línea.'
    default_code = 'TRANSFER_EMPTY'


class TransferDuplicateItem(_BadRequest):
    default_detail = 'Hay un ítem repetido. Deje una sola línea por ítem con la cantidad total.'
    default_code = 'TRANSFER_DUPLICATE_ITEM'


class TransferLinesMismatch(_BadRequest):
    default_detail = (
        'La recepción debe incluir todas las líneas del traslado, una vez cada una. '
        'Actualice la pantalla e intente nuevamente.'
    )
    default_code = 'TRANSFER_LINES_MISMATCH'


class QuantityExceedsSent(_BadRequest):
    default_detail = 'La cantidad recibida no puede ser mayor que la enviada.'
    default_code = 'QUANTITY_EXCEEDS_SENT'


class DifferenceNoteRequired(_BadRequest):
    default_detail = 'Recibió menos de lo enviado: escriba una nota que explique la diferencia.'
    default_code = 'DIFFERENCE_NOTE_REQUIRED'


class CancelReasonRequired(_BadRequest):
    default_detail = 'Escriba el motivo de la anulación.'
    default_code = 'CANCEL_REASON_REQUIRED'


class ResolutionNoteRequired(_BadRequest):
    default_detail = 'Escriba una nota que sustente la conciliación.'
    default_code = 'RESOLUTION_NOTE_REQUIRED'


class ReceptionDateInvalid(_BadRequest):
    default_detail = {'reception_date': 'La fecha de recepción no puede ser anterior a la del envío.'}
    default_code = 'invalid'


class StockLimitExceeded(_BadRequest):
    default_code = 'STOCK_LIMIT_EXCEEDED'


class ResolutionRequiresOtherPerson(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = (
        'No puede conciliar la diferencia de un traslado que usted envió o recibió. Pida a otro '
        'Jefe o Supervisor Logístico que la concilie.'
    )
    default_code = 'RESOLUTION_REQUIRES_OTHER_PERSON'


class DuplicateTransfer(_Conflict):
    default_detail = (
        'Este traslado ya se registró hace unos segundos con los mismos ítems y destino. Revise '
        'la lista de traslados enviados. Si es un segundo envío intencional, espere unos segundos '
        'y vuelva a registrarlo.'
    )
    default_code = 'DUPLICATE_TRANSFER'


class TransferNotInTransit(_Conflict):
    default_detail = 'Este traslado ya no está en tránsito. Actualice la pantalla para ver su estado.'
    default_code = 'TRANSFER_NOT_IN_TRANSIT'


class TransferLinkedToRequest(_Conflict):
    default_detail = (
        'Este traslado es la entrega de un requerimiento y no se anula desde «Traslados». Anule '
        'la entrega en «Picking y entrega»; si el requerimiento ya no lo admite, el almacén de '
        'obra debe recibir el traslado indicando lo que llegó (aunque sea cero) y Logística '
        'conciliará la diferencia.'
    )
    default_code = 'TRANSFER_LINKED_TO_REQUEST'


class TransferHasNoDifference(_Conflict):
    default_detail = 'Este traslado no tiene ninguna diferencia por conciliar.'
    default_code = 'TRANSFER_HAS_NO_DIFFERENCE'


class DifferenceAlreadyResolved(_Conflict):
    default_detail = 'La diferencia de este traslado ya fue conciliada.'
    default_code = 'DIFFERENCE_ALREADY_RESOLVED'


class TransferRetry(_Conflict):
    default_detail = 'No se registró porque hubo otro registro al mismo tiempo. Intente nuevamente.'
    default_code = 'TRANSFER_RETRY'


class InsufficientStock(_Conflict):
    """``items``: one entry per item that does not have enough, for the screen to mark the line."""

    default_code = 'INSUFFICIENT_STOCK'

    def __init__(self, shortages: list):
        self.items = [
            {
                'inventory': inventory.pk,
                'product_code': inventory.product_code,
                'available': f'{row.available_quantity:.3f}',
                'requested': f'{requested:.3f}',
            }
            for inventory, row, requested in shortages
        ]
        super().__init__(' '.join(
            f'Stock insuficiente para {inventory.product_code}. '
            f'Disponible: {movements.format_quantity(row.available_quantity)}{held_suffix(row)}, '
            f'solicitado: {movements.format_quantity(requested)}.'
            for inventory, row, requested in shortages
        ))


# ---------------------------------------------------------------------------
# What a user may do
# ---------------------------------------------------------------------------

def roles_of(user) -> set:
    return set(user.user_roles.values_list('role', flat=True))


def visible_transfers(user):
    """Transfers whose origin or destination the user reaches (Logistics: all)."""
    queryset = WarehouseTransfer.objects.all()
    warehouses = access.read_scope(user)
    if warehouses is None:
        return queryset
    ids = [w.pk for w in warehouses]
    return queryset.filter(origin_id__in=ids) | queryset.filter(destination_id__in=ids)


def _took_part(transfer, user_id) -> bool:
    """Separation of duties: who sent or received the material cannot settle its difference."""
    return user_id in (transfer.created_by_id, transfer.received_by_id)


def capabilities(transfer, *, user_id: int, operable_ids: set, roles: set) -> dict:
    in_transit = transfer.status == TransferStatusChoices.IN_TRANSIT
    return {
        'can_receive': in_transit and transfer.destination_id in operable_ids,
        'can_cancel': in_transit and transfer.request_id is None and (
            transfer.origin_id in operable_ids or RoleChoices.LOGISTICS_CHIEF in roles
        ),
        'can_resolve': (
            transfer.status == TransferStatusChoices.RECEIVED_WITH_DIFFERENCE
            and not transfer.resolution
            and bool(roles & RESOLVER_ROLES)
            and not _took_part(transfer, user_id)
        ),
    }


def _deny(user, transfer, action: str, message: str):
    logger.warning(
        'warehouse.transfer.denied user_id=%s transfer_id=%s action=%s',
        user.pk, getattr(transfer, 'pk', None), action,
    )
    raise access.WarehouseForbidden(message)


def _operates(user, warehouse_id) -> bool:
    return access.operable_warehouses(user).filter(pk=warehouse_id).exists()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _retry_numbering(function):
    """
    Two entry vouchers registered at the same moment can compute the same number (unique
    constraint). The whole operation rolled back, so it is safe to run it again.
    """
    @wraps(function)
    def wrapper(*args, **kwargs):
        for attempt in range(1, _NUMBERING_ATTEMPTS + 1):
            try:
                return function(*args, **kwargs)
            except IntegrityError as exc:
                numbering = any(column in str(exc) for column in _NUMBER_COLUMNS)
                logger.warning(
                    'warehouse.transfer.integrity_error operation=%s attempt=%s numbering=%s',
                    function.__name__, attempt, numbering, exc_info=True,
                )
                if not numbering:       # a broken invariant, not a collision: do not disguise it
                    logger.exception('warehouse.transfer.failed operation=%s', function.__name__)
                    raise
                if attempt == _NUMBERING_ATTEMPTS:
                    logger.exception('warehouse.transfer.failed operation=%s', function.__name__)
                    raise TransferRetry() from None
    return wrapper


def _lock_warehouses(*warehouses) -> dict:
    """``{id: is_active}``, shared lock in id order. The Central cannot be deactivated."""
    return {
        w.pk: True if w.kind == WarehouseKindChoices.CENTRAL else lock_warehouse_shared(w)
        for w in sorted(warehouses, key=lambda w: w.pk)
    }


def _locked_transfer(transfer_id) -> WarehouseTransfer:
    # No select_related: only the transfer row is locked.
    return WarehouseTransfer.objects.select_for_update().get(pk=transfer_id)


def _commit_state(transfer, *, expected: dict, conflict, **values):
    """
    Second barrier besides the row lock: the state changes only if it is still the expected one.
    Raising rolls back the voucher and the stock of the same transaction.
    """
    if not WarehouseTransfer.objects.filter(pk=transfer.pk, **expected).update(**values):
        logger.warning('warehouse.transfer.stale_state transfer_id=%s', transfer.pk)
        raise conflict()
    for name, value in values.items():
        setattr(transfer, name, value)


def _require_in_transit(transfer):
    if transfer.status != TransferStatusChoices.IN_TRANSIT:
        raise TransferNotInTransit()


def _entry(*, user, transfer, warehouse, lines: list, source_type: str, movement_date, notes: str):
    """Entry voucher of ``lines`` (``[(inventory_id, quantity)]``), or ``None`` without lines."""
    if not lines:
        return None
    try:
        return movements.register_entry_batch(
            items_data=[
                {'inventory_id': inventory_id, 'quantity': quantity, 'line': line}
                for line, (inventory_id, quantity) in enumerate(lines, start=1)
            ],
            warehouse=warehouse,
            project_id=None,
            source_type=source_type,
            supplier_name='',
            invoice_number='',
            notes=notes,
            registered_by=user,
            movement_date=movement_date,
            from_transfer=True,
            arriving_transfer_id=transfer.pk,
        )
    except ValueError as exc:       # the stock of the item would overflow its column
        raise StockLimitExceeded(str(exc)) from None


def _voucher_reference(transfer) -> str:
    """``Guía GR-… .`` of the vouchers of a transfer, plus the request it serves."""
    text = f'Guía {transfer.out_group.internal_guide_number}.'
    if transfer.request_id:
        text += f' RQ {transfer.request.rq_number}.'
    return text


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def _resolve_destination(raw, origin) -> Warehouse:
    text = str(raw).strip()
    get_central_warehouse()
    found = None
    if text.isascii() and text.isdigit() and len(text) <= 18:
        found = Warehouse.objects.filter(pk=int(text)).first()
    elif 0 < len(text) <= access.MAX_REFERENCE_LENGTH and '\x00' not in text:
        found = Warehouse.objects.filter(code=text).first()
    if found is None:
        raise access.WarehouseNotFound('El almacén de destino ya no existe. Elija otro destino.')
    if found.pk == origin.pk:
        raise TransferSameWarehouse()
    if found.kind not in DESTINATION_KINDS:
        raise TransferDestinationInvalid()
    return found


def _wanted(items: list) -> dict:
    """``{inventory_id: (Inventory, quantity)}`` of the lines of a new transfer."""
    if not items or any(line['quantity'] <= 0 for line in items):
        raise TransferEmpty()
    wanted = {}
    for line in items:
        inventory = line['inventory']
        if inventory.pk in wanted:
            raise TransferDuplicateItem()
        wanted[inventory.pk] = (inventory, line['quantity'])
    return wanted


def _recent_duplicate_exists(user, origin, destination, wanted: dict) -> bool:
    """Same user, origin, destination and lines less than 15 s ago (double click / retry)."""
    recent = (
        WarehouseTransfer.objects
        .filter(
            created_by=user, origin=origin, destination=destination,
            created_at__gte=timezone.now() - movements.DUPLICATE_EXIT_WINDOW,
            request__isnull=True,   # a request delivery has its own double-submit rule
        )
        .exclude(status=TransferStatusChoices.CANCELLED)
    )
    quantities = {pk: quantity for pk, (_inventory, quantity) in wanted.items()}
    return any(
        dict(transfer.items.values_list('inventory_id', 'quantity_sent')) == quantities
        for transfer in recent
    )


@_retry_numbering
@transaction.atomic
def create_transfer(
    *, user, origin: Warehouse, destination, items: list, notes: str = '', movement_date=None,
) -> WarehouseTransfer:
    """
    ``origin`` already resolved; ``destination`` is the raw value sent; ``items`` is
    ``[{'inventory': Inventory, 'quantity': Decimal}]``. Discounts the origin and issues the guide.
    """
    access.ensure_can_operate(user, origin)
    destination = _resolve_destination(destination, origin)
    wanted = _wanted(items)

    active = _lock_warehouses(origin, destination)
    if not active[origin.pk]:
        raise access.WarehouseInactive()
    if not active[destination.pk] or not destination.is_active:
        raise access.WarehouseInactive(
            'El almacén de destino está desactivado: no puede recibir traslados. Elija otro destino '
            'o pida a Logística que lo reactive en «Almacenes».'
        )

    # Stock rows first: a concurrent identical request waits here and then sees this one.
    stocks = {
        pk: get_or_create_stock(wanted[pk][0], origin)[0] for pk in sorted(wanted)
    }
    if _recent_duplicate_exists(user, origin, destination, wanted):
        raise DuplicateTransfer()
    shortages = [
        (inventory, stocks[pk], quantity)
        for pk, (inventory, quantity) in sorted(wanted.items())
        if stocks[pk].available_quantity < quantity
    ]
    if shortages:
        raise InsufficientStock(shortages)

    out_group = movements.register_exit_batch(
        items_data=[
            {'inventory_id': line['inventory'].pk, 'quantity': line['quantity'], 'line': number}
            for number, line in enumerate(items, start=1)
        ],
        warehouse=origin,
        project_id=None,
        destination_type=MovementDestinationChoices.WAREHOUSE,
        destination_detail=destination.name,
        requested_by_id=None,
        authorized_by_id=None,
        notes=notes,
        registered_by=user,
        movement_date=movement_date,
        from_transfer=True,
    )
    transfer = WarehouseTransfer.objects.create(
        origin=origin, destination=destination, out_group=out_group, notes=notes, created_by=user,
    )
    WarehouseTransferItem.objects.bulk_create([
        WarehouseTransferItem(
            transfer=transfer, inventory=line['inventory'], quantity_sent=line['quantity'],
        )
        for line in items
    ])
    logger.info(
        'warehouse.transfer.created transfer_id=%s origin_id=%s destination_id=%s guide=%s '
        'lines=%s user_id=%s',
        transfer.pk, origin.pk, destination.pk, out_group.internal_guide_number, len(items), user.pk,
    )
    return transfer


@_retry_numbering
@transaction.atomic
def receive_transfer(
    *, user, transfer_id: int, items: list, note: str = '', reception_date=None,
) -> WarehouseTransfer:
    """
    The single reception of a transfer. ``items``: ``[{'inventory': pk, 'quantity_received':
    Decimal, 'line_note': str}]`` with every line. Receiving less needs a note.
    """
    transfer = _locked_transfer(transfer_id)
    if not _operates(user, transfer.destination_id):
        _deny(user, transfer, 'receive', 'Solo quien opera el almacén de destino puede confirmar la recepción.')
    _require_in_transit(transfer)

    lines = {line.inventory_id: line for line in transfer.items.select_related('inventory')}
    sent_ids = [line['inventory'] for line in items]
    if len(sent_ids) != len(set(sent_ids)) or set(sent_ids) != set(lines):
        raise TransferLinesMismatch()

    note = (note or '').strip()
    has_difference = False
    for data in items:
        line, received = lines[data['inventory']], data['quantity_received']
        if received > line.quantity_sent:
            raise QuantityExceedsSent(
                f'La cantidad recibida de {line.inventory.product_code} no puede ser mayor que la '
                f'enviada ({movements.format_quantity(line.quantity_sent)}).'
            )
        line.quantity_received = received
        line.line_note = data.get('line_note') or ''
        has_difference = has_difference or received < line.quantity_sent
    if has_difference and not note:
        raise DifferenceNoteRequired()

    reception_date = reception_date or timezone.localdate()
    if reception_date < transfer.out_group.movement_date:
        raise ReceptionDateInvalid()

    in_group = _entry(
        user=user, transfer=transfer, warehouse=transfer.destination,
        lines=[
            (line.inventory_id, line.quantity_received)
            for line in lines.values() if line.quantity_received > 0
        ],
        source_type='TRANSFER_IN', movement_date=reception_date,
        # The transfer number is not repeated: screens and exports already name it.
        notes=_voucher_reference(transfer) + (f' {note}' if note else ''),
    )
    WarehouseTransferItem.objects.bulk_update(lines.values(), ['quantity_received', 'line_note'])
    _commit_state(
        transfer,
        expected={'status': TransferStatusChoices.IN_TRANSIT},
        conflict=TransferNotInTransit,
        status=(
            TransferStatusChoices.RECEIVED_WITH_DIFFERENCE if has_difference
            else TransferStatusChoices.RECEIVED
        ),
        in_group=in_group,
        received_by=user,
        received_at=timezone.now(),
        reception_date=reception_date,
        difference_note=note if has_difference else '',
    )
    logger.info(
        'warehouse.transfer.received transfer_id=%s destination_id=%s difference=%s user_id=%s',
        transfer.pk, transfer.destination_id, has_difference, user.pk,
    )
    return transfer


@_retry_numbering
@transaction.atomic
def cancel_transfer(*, user, transfer_id: int, reason: str) -> WarehouseTransfer:
    """Only while in transit: everything sent goes back to the origin with a counter-entry."""
    transfer = _locked_transfer(transfer_id)
    if not (_operates(user, transfer.origin_id) or RoleChoices.LOGISTICS_CHIEF in roles_of(user)):
        _deny(
            user, transfer, 'cancel',
            'Solo quien opera el almacén de origen o el Jefe Logístico pueden anular el traslado.',
        )
    if transfer.request_id:     # only the reversal of the delivery cancels it
        raise TransferLinkedToRequest()
    _require_in_transit(transfer)
    reason = (reason or '').strip()
    if not reason:
        raise CancelReasonRequired()

    cancel_group = _entry(
        user=user, transfer=transfer, warehouse=transfer.origin,
        lines=list(transfer.items.values_list('inventory_id', 'quantity_sent')),
        source_type='RETURN', movement_date=timezone.localdate(),
        notes=f'{_voucher_reference(transfer)} {reason}',
    )
    _commit_state(
        transfer,
        expected={'status': TransferStatusChoices.IN_TRANSIT},
        conflict=TransferNotInTransit,
        status=TransferStatusChoices.CANCELLED,
        cancel_group=cancel_group,
        cancelled_by=user,
        cancelled_at=timezone.now(),
        cancel_reason=reason,
    )
    logger.info(
        'warehouse.transfer.cancelled transfer_id=%s origin_id=%s user_id=%s',
        transfer.pk, transfer.origin_id, user.pk,
    )
    return transfer


@_retry_numbering
@transaction.atomic
def resolve_difference(*, user, transfer_id: int, action: str, note: str) -> WarehouseTransfer:
    """
    Logistics settles the missing quantity: ``RETURN_TO_ORIGIN`` enters it back in the origin,
    ``WRITE_OFF`` leaves it as a loss without any stock movement.
    """
    # A linked transfer touches its request: lock order Request -> lines -> transfer.
    request = None
    request_id = (
        WarehouseTransfer.objects.filter(pk=transfer_id).values_list('request_id', flat=True).first()
    )
    if request_id:
        from apps.warehouse.services import rq_fulfillment

        request = rq_fulfillment.lock_request_of_transfer(request_id)
    transfer = _locked_transfer(transfer_id)
    if not roles_of(user) & RESOLVER_ROLES:
        _deny(user, transfer, 'resolve', 'Solo el Jefe o el Supervisor Logístico pueden conciliar diferencias.')
    if transfer.status != TransferStatusChoices.RECEIVED_WITH_DIFFERENCE:
        raise TransferHasNoDifference()
    if transfer.resolution:
        raise DifferenceAlreadyResolved()
    if _took_part(transfer, user.pk):
        logger.warning(
            'warehouse.transfer.denied user_id=%s transfer_id=%s action=resolve_own', user.pk, transfer.pk,
        )
        raise ResolutionRequiresOtherPerson()
    note = (note or '').strip()
    if not note:
        raise ResolutionNoteRequired()

    missing = {
        line.inventory_id: line.quantity_sent - line.quantity_received
        for line in transfer.items.all() if line.quantity_sent > line.quantity_received
    }
    return_group = None
    if action == TransferResolutionChoices.RETURN_TO_ORIGIN:
        if not transfer.origin.is_active:
            raise access.WarehouseInactive(
                'El almacén de origen está desactivado. Logística puede reactivarlo en «Almacenes» '
                'para devolver el material; si no, dé de baja la diferencia.'
            )
        return_group = _entry(
            user=user, transfer=transfer, warehouse=transfer.origin,
            lines=list(missing.items()),
            source_type='RETURN', movement_date=timezone.localdate(),
            notes=f'{_voucher_reference(transfer)} {note}',
        )
    _commit_state(
        transfer,
        expected={'status': TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, 'resolution': ''},
        conflict=DifferenceAlreadyResolved,
        return_group=return_group,
        resolution=action,
        resolution_note=note,
        resolved_by=user,
        resolved_at=timezone.now(),
    )
    adjusted = False
    if request is not None:
        adjusted = _settle_in_request(
            user=user, request=request, transfer=transfer, missing=missing,
        )
    logger.info(
        'warehouse.transfer.resolved transfer_id=%s action=%s user_id=%s request_adjusted=%s',
        transfer.pk, action, user.pk, adjusted,
    )
    return transfer


# ---------------------------------------------------------------------------
# Deliveries of a request (SYSPCC-048)
#
# The exit, its stock discount and its guide belong to ``services/rq_fulfillment.py``: these only
# add or close the transfer around them, inside the caller's transaction.
# ---------------------------------------------------------------------------

def register_request_transfer(
    *, user, request, destination: Warehouse, out_group, lines: list, notes: str = '',
) -> WarehouseTransfer:
    """
    The exit ``out_group`` of a delivery travels to ``destination``. ``lines`` is
    ``[(inventory_id, quantity)]``; repeated items are added up (one line per item).
    """
    quantities: dict = {}
    for inventory_id, quantity in lines:
        quantities[inventory_id] = quantities.get(inventory_id, _ZERO) + quantity
    transfer = WarehouseTransfer.objects.create(
        origin=out_group.warehouse_obj, destination=destination, out_group=out_group,
        request=request, notes=notes, created_by=user,
    )
    WarehouseTransferItem.objects.bulk_create([
        WarehouseTransferItem(transfer=transfer, inventory_id=inventory_id, quantity_sent=quantity)
        for inventory_id, quantity in quantities.items()
    ])
    logger.info(
        'warehouse.transfer.created transfer_id=%s origin_id=%s destination_id=%s guide=%s '
        'lines=%s user_id=%s request_id=%s',
        transfer.pk, transfer.origin_id, destination.pk, out_group.internal_guide_number,
        len(quantities), user.pk, request.pk,
    )
    return transfer


def lock_delivery_transfer(out_group):
    """The locked transfer whose exit is ``out_group``, or ``None`` (consumption)."""
    return WarehouseTransfer.objects.select_for_update().filter(out_group=out_group).first()


def cancel_with_delivery(*, user, transfer, entry_group, reason: str) -> None:
    """
    The reversal of a delivery cancels its transfer: ``entry_group`` (the reversal entry, which
    already returned the stock to the origin) is its cancellation voucher.
    """
    _commit_state(
        transfer,
        expected={'status': TransferStatusChoices.IN_TRANSIT},
        conflict=TransferNotInTransit,
        status=TransferStatusChoices.CANCELLED,
        cancel_group=entry_group,
        cancelled_by=user,
        cancelled_at=timezone.now(),
        cancel_reason=reason,
    )
    logger.info(
        'warehouse.transfer.cancelled transfer_id=%s origin_id=%s user_id=%s request_id=%s',
        transfer.pk, transfer.origin_id, user.pk, transfer.request_id,
    )


def _settle_in_request(*, user, request, transfer, missing: dict) -> bool:
    """
    What settling a difference means for the request the transfer serves. The delivered
    quantities only change when the material came back AND the request still admits reversals
    (the status and the workflow never change). Every settlement is written in its history.
    """
    from apps.rq.models import ActivityLog
    from apps.warehouse.services import rq_fulfillment

    returned = transfer.resolution == TransferResolutionChoices.RETURN_TO_ORIGIN
    adjusted = (
        returned
        and request.status in rq_fulfillment.DELIVERABLE_STATUSES
        and rq_fulfillment.register_partial_reversal(
            request=request, transfer=transfer, entry=transfer.return_group,
            missing=missing, user=user,
        )
    )
    lines = '; '.join(
        f'{line.inventory.product_code}: faltó {movements.format_quantity(missing[line.inventory_id])} '
        f'{line.inventory.unit}'
        for line in transfer.items.select_related('inventory').order_by('pk')
        if line.inventory_id in missing
    )
    outcome = 'devuelta al Almacén Central' if returned else 'dada de baja'
    effect = (
        'Lo entregado del requerimiento se redujo y puede volver a entregarse.' if adjusted
        else 'Las cantidades entregadas del requerimiento no cambian.'
    )
    ActivityLog.objects.create(
        request=request, user=user, action=DIFFERENCE_SETTLED_ACTION,
        detail=(
            f'Traslado {transfer.transfer_number}: diferencia {outcome} por '
            f'{user.get_full_name() or user.username} el {timezone.localtime():%d/%m/%Y %H:%M}. '
            f'{lines}. {effect} Nota: {transfer.resolution_note}'
        ),
    )
    return adjusted


def request_delivery_outcome(transfer) -> dict:
    """``request_delivery_adjusted`` / ``_message`` of a settled transfer of a request."""
    from apps.warehouse.models import WarehouseDispatch

    if transfer.resolution != TransferResolutionChoices.RETURN_TO_ORIGIN:
        adjusted, message = False, (
            'La diferencia se dio de baja: el requerimiento sigue contando lo entregado porque '
            'el Almacén Central sí lo entregó.'
        )
    elif WarehouseDispatch.objects.filter(
        movement_group_id=transfer.return_group_id, reverses__isnull=False,
    ).exists():
        adjusted, message = True, (
            'Lo faltante volvió al Almacén Central y se descontó de lo entregado del '
            'requerimiento: puede volver a entregarse.'
        )
    else:
        adjusted, message = False, (
            'Lo faltante volvió al Almacén Central, pero el requerimiento ya no admite cambios '
            'en sus entregas: sigue figurando como entregado.'
        )
    return {'request_delivery_adjusted': adjusted, 'request_delivery_message': message}


def delivery_transfer_of(request, dispatch_id):
    """The transfer of delivery ``dispatch_id`` of ``request``, or ``None``. Read only."""
    return WarehouseTransfer.objects.filter(
        request=request, out_group__warehouse_dispatch__pk=dispatch_id,
    ).first()


# ---------------------------------------------------------------------------
# In transit
# ---------------------------------------------------------------------------

def units_in_transit(warehouses) -> dict:
    """
    ``{'incoming': Decimal, 'outgoing': Decimal}`` sent and not yet received towards / from the
    read scope ``warehouses`` (``None``: everything).
    """
    base = WarehouseTransferItem.objects.filter(transfer__status=TransferStatusChoices.IN_TRANSIT)
    totals = {}
    for key, side in (('incoming', 'destination'), ('outgoing', 'origin')):
        rows = base
        if warehouses is not None:
            rows = rows.filter(**{f'transfer__{side}_id__in': [w.pk for w in warehouses]})
        totals[key] = rows.aggregate(total=Sum('quantity_sent'))['total'] or _ZERO
    return totals


def units_pending_resolution(warehouses) -> Decimal:
    """
    Units sent and never received that Logistics has not settled yet, of the transfers from or
    to the read scope ``warehouses`` (``None``: everything). They are in no warehouse.
    """
    rows = WarehouseTransferItem.objects.filter(
        transfer__status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, transfer__resolution='',
    )
    if warehouses is not None:
        ids = [w.pk for w in warehouses]
        rows = rows.filter(Q(transfer__origin_id__in=ids) | Q(transfer__destination_id__in=ids))
    return rows.aggregate(total=Sum(F('quantity_sent') - F('quantity_received')))['total'] or _ZERO
