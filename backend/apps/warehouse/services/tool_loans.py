"""
Loans of tools and equipment (SYSPCC-052): the ONLY place that changes loans, returns and
unserviceable records.

A loan is custody, not consumption: lending, returning, marking and repairing create no movement,
voucher nor guide, and leave ``InventoryStock.quantity`` alone. Lending raises ``loaned_quantity``;
returning lowers it and, for damaged or lost units, raises ``unserviceable_quantity``. Units on the
shelf can also be marked unserviceable, and repairing them makes them available again.

The ONLY change of existences is the definitive write-off of unserviceable units (SYSPCC-054),
recorded as a normal negative adjustment (``movements.register_adjustment``).

Who: only the keeper of the warehouse lends, returns and cancels (Logistics reads every
warehouse but does not hand material to people). Whoever operates the warehouse marks and repairs.
Only the Logistics chief or supervisor writes off, never the one who reported it. No superuser
bypass.

Global lock order::

    request_key (only when lending) -> Warehouse (shared, not the Central)
        -> InventoryStock (by inventory id) -> ToolLoan / ToolOutOfService (by id)
        -> adjustment numbering (write-off only)

How much can move: lending follows the unit of the item (whole units where it says so) and an item
with serial is lent as exactly 1. Returning follows :func:`_ensure_returnable`.

Logs carry ids and counts only: never names, DNI or badge numbers.
"""
import datetime
import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, connection, transaction
from django.db.models import CharField, Count, Exists, Max, Min, OuterRef, Prefetch, Q, Value
from django.db.models.functions import Cast, Concat, LPad, Substr
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.core.enums import (
    OutOfServiceReasonChoices,
    OutOfServiceResolutionChoices,
    RoleChoices,
    ToolLoanKindChoices,
    ToolReturnConditionChoices,
    WarehouseKindChoices,
)
from apps.core.models import Personal
from apps.warehouse.models import Inventory, ToolLoan, ToolOutOfService, ToolReturn, Warehouse
from apps.warehouse.models.inventory import MAX_STOCK_QUANTITY
from apps.warehouse.services import access, movements
from apps.warehouse.services.availability import held_suffix
from apps.warehouse.services.dates import MIN_OPERATIONAL_DATE
from apps.warehouse.services.epp import requires_integer_quantity
from apps.warehouse.services.personal_matching import document_q, normalize_name
from apps.warehouse.services.scope import lock_stock_rows, lock_warehouse_shared
from apps.warehouse.services.serial_numbers import SerializedItemSingleUnit

logger = logging.getLogger(__name__)

_ZERO = Decimal('0')
_ONE = Decimal('1')
_STEP = Decimal('0.001')
_ISO_DAY = re.compile(r'\d{4}-\d{2}-\d{2}', re.ASCII)
_DOCUMENT_LIKE = re.compile(r'\d{4,}')     # a DNI or badge number inside a typed name
_NOTE_LENGTH = ToolLoan._meta.get_field('note').max_length
_NAME_LENGTH = ToolLoan._meta.get_field('worker_name').max_length
_POSITION_LENGTH = ToolLoan._meta.get_field('worker_position').max_length
_KEY_LENGTH = ToolLoan._meta.get_field('worker_key').max_length
_RECORD_NOTE_LENGTH = ToolOutOfService._meta.get_field('note').max_length
_RESOLUTION_NOTE_LENGTH = ToolOutOfService._meta.get_field('resolution_note').max_length
# Two write-offs at once may compute the same adjustment number (see ``register_adjustment``).
_NUMBERING_ATTEMPTS = 5

WRITE_OFF_ROLES = frozenset({RoleChoices.LOGISTICS_CHIEF, RoleChoices.LOGISTICS_SUPERVISOR})

RECORD_OPEN = 'open'
RECORD_RESOLVED = 'resolved'      # filter only: repaired or written off
RECORD_ALL = 'all'
RECORD_FILTERS = (RECORD_OPEN, RECORD_RESOLVED, RECORD_ALL)
SOURCE_RETURN = 'RETURN'
SOURCE_SHELF = 'SHELF'

STATUS_OPEN = 'open'
STATUS_CLOSED = 'closed'          # everything came back; a cancelled loan is not "closed"
STATUS_CANCELLED = 'cancelled'
STATUS_OVERDUE = 'overdue'
STATUS_ALL = 'all'
STATUS_FILTERS = (STATUS_OPEN, STATUS_CLOSED, STATUS_CANCELLED, STATUS_OVERDUE, STATUS_ALL)


# ---------------------------------------------------------------------------
# Errors (code = the stable value of the API contract)
# ---------------------------------------------------------------------------

class _BadRequest(APIException):
    status_code = status.HTTP_400_BAD_REQUEST


class _NotFound(APIException):
    status_code = status.HTTP_404_NOT_FOUND


class _Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT


class InvalidValue(_BadRequest):
    """``detail`` is ``{field: [message]}``, like a serializer error."""

    default_code = 'invalid'

    def __init__(self, errors: dict):
        super().__init__({field_name: [message] for field_name, message in errors.items()})


class LoanEmpty(_BadRequest):
    default_detail = 'Agregue al menos un ítem e indique una cantidad mayor que cero en cada línea.'
    default_code = 'TOOL_LOAN_EMPTY'


class ItemNotFound(_BadRequest):
    default_detail = 'Uno de los ítems ya no existe. Actualice la pantalla e intente nuevamente.'
    default_code = 'ITEM_NOT_FOUND'


class IntegerQuantityRequired(_BadRequest):
    default_code = 'QUANTITY_MUST_BE_INTEGER'


class WorkerRequired(_BadRequest):
    default_detail = 'Indique el trabajador: elíjalo de la lista o escriba su nombre (solo una opción).'
    default_code = 'WORKER_REQUIRED'


class WorkerNotFound(_BadRequest):
    default_detail = 'El trabajador seleccionado ya no existe. Elíjalo nuevamente.'
    default_code = 'WORKER_NOT_FOUND'


class WorkerInactive(_BadRequest):
    default_detail = (
        'El trabajador no figura como activo (está cesado, de vacaciones o con licencia): no se '
        'le puede prestar material.'
    )
    default_code = 'WORKER_INACTIVE'


class InsufficientAvailableStock(_BadRequest):
    """``items``: one entry per item that does not have enough, for the screen to mark the line."""

    default_code = 'INSUFFICIENT_AVAILABLE_STOCK'

    def __init__(self, shortages: list):
        """``shortages``: ``[(Inventory, InventoryStock or None, requested)]``."""
        self.items = []
        sentences = []
        for inventory, row, requested in shortages:
            existences = row.quantity if row else _ZERO
            loaned = row.loaned_quantity if row else _ZERO
            unserviceable = row.unserviceable_quantity if row else _ZERO
            available = row.available_quantity if row else _ZERO
            self.items.append({
                'inventory': inventory.pk,
                'product_code': inventory.product_code,
                'quantity': f'{existences:.3f}',
                'loaned': f'{loaned:.3f}',
                'unserviceable': f'{unserviceable:.3f}',
                'available': f'{available:.3f}',
                'requested': f'{requested:.3f}',
            })
            sentences.append(
                f'Stock insuficiente para {inventory.product_code}. Disponible: '
                f'{movements.format_quantity(available)}{held_suffix(row) if row else ""}, '
                f'solicitado: {movements.format_quantity(requested)}.'
            )
        super().__init__(' '.join(sentences))


class RequestKeyReused(_Conflict):
    default_detail = (
        'Este formulario ya registró un préstamo con otros datos. Revise los préstamos vigentes y '
        'actualice la pantalla antes de volver a registrar.'
    )
    default_code = 'REQUEST_KEY_REUSED'


class LoanNotFound(_NotFound):
    default_detail = 'No se encontró el préstamo. Actualice la pantalla.'
    default_code = 'LOAN_NOT_FOUND'


class LoanClosed(_Conflict):
    default_detail = 'Este préstamo ya está devuelto o anulado. Actualice la pantalla.'
    default_code = 'LOAN_CLOSED'


class LoanHasReturns(_Conflict):
    default_detail = (
        'No se puede anular un préstamo que ya tiene devoluciones. Registre la devolución de lo '
        'pendiente.'
    )
    default_code = 'LOAN_HAS_RETURNS'


class ReturnExceedsPending(_BadRequest):
    default_code = 'RETURN_EXCEEDS_PENDING'


class ReturnNoteRequired(_BadRequest):
    default_detail = 'Explique en la nota qué se dañó o se perdió.'
    default_code = 'RETURN_NOTE_REQUIRED'


class DuplicateReturnLine(_BadRequest):
    default_detail = (
        'Hay una línea repetida. Deje una sola línea por préstamo y condición con la cantidad total.'
    )
    default_code = 'DUPLICATE_RETURN_LINE'


class DuplicateReturn(_Conflict):
    default_detail = (
        'Esta devolución ya se registró hace unos segundos. Revise el préstamo. Si es una segunda '
        'devolución igual, espere unos segundos y vuelva a registrarla.'
    )
    default_code = 'DUPLICATE_RETURN'


class CancelReasonRequired(_BadRequest):
    default_detail = 'Escriba el motivo de la anulación.'
    default_code = 'CANCEL_REASON_REQUIRED'


class LoanStockMismatch(_Conflict):
    default_detail = (
        'El stock del ítem no coincide con lo prestado. No se registró nada; avise a Sistemas.'
    )
    default_code = 'LOAN_STOCK_MISMATCH'


class OutOfServiceNotFound(_NotFound):
    default_detail = 'No se encontró el registro de inoperativo. Actualice la pantalla.'
    default_code = 'OUT_OF_SERVICE_NOT_FOUND'


class OutOfServiceResolved(_Conflict):
    default_detail = 'Este registro ya está cerrado. Actualice la pantalla.'
    default_code = 'OUT_OF_SERVICE_RESOLVED'


class OutOfServiceNoteRequired(_BadRequest):
    default_detail = 'La nota es obligatoria.'
    default_code = 'OUT_OF_SERVICE_NOTE_REQUIRED'


class QuantityExceedsRecord(_BadRequest):
    default_code = 'QUANTITY_EXCEEDS_RECORD'


class DuplicateOutOfService(_Conflict):
    default_detail = (
        'Este equipo ya se marcó como inoperativo hace unos segundos. Revise «Pendientes». Si '
        'son otras unidades iguales, espere unos segundos y vuelva a registrarlas.'
    )
    default_code = 'DUPLICATE_OUT_OF_SERVICE'


class DuplicateResolution(_Conflict):
    default_detail = (
        'Esta operación ya se registró hace unos segundos. Revise el registro. Si quiere resolver '
        'otra parte igual, espere unos segundos y vuelva a intentarlo.'
    )
    default_code = 'DUPLICATE_RESOLUTION'


class WriteOffForbidden(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = 'Solo el Jefe o el Supervisor Logístico pueden dar de baja.'
    default_code = 'WRITE_OFF_FORBIDDEN'


class WriteOffRequiresOtherPerson(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = (
        'No puede dar de baja lo que usted mismo reportó. Pida a otro Jefe o Supervisor Logístico '
        'que lo haga.'
    )
    default_code = 'WRITE_OFF_REQUIRES_OTHER_PERSON'


class OutOfServiceStockMismatch(_Conflict):
    default_detail = (
        'Las existencias del ítem no coinciden con lo inoperativo. No se registró nada; avise a '
        'Sistemas.'
    )
    default_code = 'OUT_OF_SERVICE_STOCK_MISMATCH'


class WriteOffBusy(_Conflict):
    default_detail = (
        'No se registró la baja porque en ese momento se estaba guardando otro ajuste de '
        'inventario. Vuelva a intentarlo en unos segundos.'
    )
    default_code = 'WRITE_OFF_BUSY'


@dataclass
class Resolution:
    resolved: ToolOutOfService
    remaining: ToolOutOfService | None      # what is still pending, ``None`` if nothing


@dataclass
class LoanBatch:
    request_key: uuid.UUID
    loans: list
    created: bool                   # False: the same ``request_key`` had already been registered


@dataclass
class ReturnBatch:
    returns: list = field(default_factory=list)
    loans: list = field(default_factory=list)
    out_of_service: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# Reading values
# ---------------------------------------------------------------------------

def today() -> datetime.date:
    """Today in America/Lima."""
    return timezone.localdate()


def loan_status(loan) -> str:
    if loan.closed_at is None:
        return STATUS_OPEN
    return STATUS_CANCELLED if loan.cancelled_at else STATUS_CLOSED


def is_overdue(loan, on: datetime.date | None = None) -> bool:
    return loan.closed_at is None and loan.due_date is not None and loan.due_date < (on or today())


def worker_is_active(loan) -> bool:
    """
    False for a ceased worker or a removed record (they are only flagged: returning is never
    blocked). A worker typed by name has nothing to check. Needs ``select_related('personal')``.
    """
    if loan.personal_id is None:
        return not loan.worker_key.startswith('p:')
    return loan.personal.estado != 'CESADO'


def _text(value, *, field_name: str, length: int) -> str:
    text = str(value or '').strip()
    if '\x00' in text:
        raise InvalidValue({field_name: 'El texto contiene caracteres no válidos.'})
    if len(text) > length:
        raise InvalidValue({field_name: f'Este texto admite como máximo {length} caracteres.'})
    return text


def _ensure_operational(value: datetime.date, field_name: str) -> None:
    """Same lower bound as every operational date of the module (the views only check the future)."""
    if value < MIN_OPERATIONAL_DATE:
        raise InvalidValue(
            {field_name: f'La fecha no puede ser anterior al {MIN_OPERATIONAL_DATE:%d/%m/%Y}.'}
        )


def _quantity(value) -> Decimal:
    try:
        quantity = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise InvalidValue({'quantity': 'La cantidad no es válida.'}) from None
    if not quantity.is_finite() or quantity > MAX_STOCK_QUANTITY:
        raise InvalidValue({'quantity': 'La cantidad no es válida.'})
    if quantity <= 0:
        raise LoanEmpty()
    if quantity != quantity.quantize(_STEP):
        raise InvalidValue({'quantity': 'Use como máximo 3 decimales.'})
    return quantity


def _lock_warehouse(warehouse: Warehouse) -> None:
    """Shared lock against a deactivation or a reassignment (the Central admits neither)."""
    if warehouse.kind != WarehouseKindChoices.CENTRAL and not lock_warehouse_shared(warehouse):
        raise access.WarehouseInactive()


def _lock_request_key(request_key: uuid.UUID) -> None:
    """
    One submission per key at a time, until the transaction ends: two concurrent ones with
    different items lock different stock rows and would both pass. PostgreSQL only; SQLite has a
    single writer. Taken before any row lock, and only by lending.
    """
    if connection.vendor != 'postgresql':
        return
    digest = hashlib.sha256(b'warehouse.tool_loan:' + request_key.bytes).digest()
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT pg_advisory_xact_lock(%s)', [int.from_bytes(digest[:8], 'big', signed=True)],
        )


def _ensure_keeper(user, warehouse: Warehouse) -> None:
    access.ensure_can_hand_to_person(user, warehouse)
    access.ensure_can_operate(user, warehouse)


def _loan_rows():
    return ToolLoan.objects.select_related(
        'warehouse', 'warehouse__project', 'inventory', 'personal', 'registered_by', 'cancelled_by',
    )


def _hydrate(ids: list) -> list:
    """The loans of ``ids`` ready to serialize, in that order."""
    found = _loan_rows().in_bulk(ids)
    return [found[pk] for pk in ids]


# ---------------------------------------------------------------------------
# Lend
# ---------------------------------------------------------------------------

def _wanted(items: list) -> dict:
    """``{inventory_id: (quantity, note)}``; repeated lines of an item are added up."""
    if not items:
        raise LoanEmpty()
    wanted: dict = {}
    for line in items:
        pk = line['inventory_id']
        quantity = _quantity(line['quantity'])
        note = _text(line.get('note'), field_name='note', length=_NOTE_LENGTH)
        total, notes = wanted.get(pk, (_ZERO, []))
        if note and note not in notes:
            notes = [*notes, note]
        wanted[pk] = (total + quantity, notes)
    return {
        pk: (total, _text('; '.join(notes), field_name='note', length=_NOTE_LENGTH))
        for pk, (total, notes) in wanted.items()
    }


def _worker(personal_id, name: str, position: str) -> dict:
    """The snapshot of who receives the loan."""
    name = _text(name, field_name='worker_name', length=_NAME_LENGTH)
    position = _text(position, field_name='worker_position', length=_POSITION_LENGTH)
    if (personal_id is None) == (not name):
        raise WorkerRequired()
    if personal_id is not None:
        person = Personal.objects.filter(pk=personal_id).only(
            'pk', 'apellidos_nombres', 'puesto', 'estado',
        ).first()
        if person is None:
            raise WorkerNotFound()
        if person.estado != 'ACTIVO':
            raise WorkerInactive()
        return {
            'personal_id': person.pk,
            'worker_name': person.apellidos_nombres.strip()[:_NAME_LENGTH] or f'#{person.pk}',
            'worker_position': person.puesto.strip()[:_POSITION_LENGTH],
            'worker_key': f'p:{person.pk}',
        }
    key = normalize_name(name)[:_KEY_LENGTH]
    if not key:         # only punctuation
        raise WorkerRequired('Escriba el nombre del trabajador.')
    # Same rule as the screen: a name has letters and no run of digits (never store documents).
    if not any(char.isalpha() for char in name) or _DOCUMENT_LIKE.search(name):
        raise InvalidValue(
            {'worker_name': 'Escriba el nombre del trabajador, no su DNI ni su fotocheck.'}
        )
    return {'personal_id': None, 'worker_name': name, 'worker_position': position, 'worker_key': key}


def _dates(kind: str, loan_date, due_date) -> tuple:
    now = today()
    loan_date = loan_date or now
    if loan_date > now:
        raise InvalidValue({'loan_date': 'La fecha de préstamo no puede ser futura.'})
    _ensure_operational(loan_date, 'loan_date')
    if due_date is None and kind == ToolLoanKindChoices.DAILY:
        due_date = loan_date
    if due_date is not None:
        _ensure_operational(due_date, 'due_date')
    if due_date is not None and due_date < loan_date:
        raise InvalidValue(
            {'due_date': 'La devolución prevista no puede ser anterior al préstamo.'}
        )
    return loan_date, due_date


def _replay(request_key, *, user, warehouse, wanted: dict, worker_key: str):
    """
    The batch already registered with ``request_key``, ``None`` if there is none, or
    :class:`RequestKeyReused` if it is not the same submission.
    """
    loans = list(_loan_rows().filter(request_key=request_key).order_by('pk'))
    if not loans:
        return None
    same = (
        all(l.registered_by_id == user.pk and l.warehouse_id == warehouse.pk for l in loans)
        and {l.inventory_id: l.quantity for l in loans}
        == {pk: quantity for pk, (quantity, _note) in wanted.items()}
        and all(l.worker_key == worker_key for l in loans)
    )
    if not same:
        logger.warning(
            'warehouse.tool_loan.request_key_reused user_id=%s warehouse_id=%s',
            user.pk, warehouse.pk,
        )
        raise RequestKeyReused()
    return LoanBatch(request_key=request_key, loans=loans, created=False)


def _submitted_worker_key(personal_id, name: str) -> str:
    """The ``worker_key`` of what was sent, without reading the worker (he may have ceased)."""
    if personal_id is not None:
        return f'p:{personal_id}'
    return normalize_name(str(name or '').strip())[:_KEY_LENGTH]


def create_loans(
    *, user, warehouse: Warehouse, items: list, request_key, personal_id: int | None = None,
    worker_name: str = '', worker_position: str = '', kind: str = ToolLoanKindChoices.REGULAR,
    loan_date: datetime.date | None = None, due_date: datetime.date | None = None,
) -> LoanBatch:
    """
    Lend several items to one worker, all or nothing. ``warehouse`` comes resolved;
    ``items`` is ``[{'inventory_id': int, 'quantity': Decimal, 'note': str}]``.
    Re-sending ``request_key`` returns what was created (``created=False``).
    """
    access.ensure_can_hand_to_person(user, warehouse)
    if not isinstance(request_key, uuid.UUID):
        try:
            request_key = uuid.UUID(str(request_key))
        except (ValueError, AttributeError):
            raise InvalidValue({
                'request_key': 'No se pudo enviar el formulario. Actualice la pantalla e intente '
                               'nuevamente.',
            }) from None
    wanted = _wanted(items)
    replay_args = {
        'user': user, 'warehouse': warehouse, 'wanted': wanted,
        'worker_key': _submitted_worker_key(personal_id, worker_name),
    }
    # Before any validation: a retry must answer the same although the stock, the worker or the
    # warehouse changed since.
    replay = _replay(request_key, **replay_args)
    if replay:
        return replay
    access.ensure_can_operate(user, warehouse)
    if kind not in ToolLoanKindChoices.values:
        raise InvalidValue({'kind': 'Tipo de préstamo no válido.'})
    worker = _worker(personal_id, worker_name, worker_position)
    loan_date, due_date = _dates(kind, loan_date, due_date)
    try:
        return _lend(
            user=user, warehouse=warehouse, wanted=wanted, request_key=request_key,
            replay_args=replay_args,
            fields={**worker, 'kind': kind, 'loan_date': loan_date, 'due_date': due_date},
        )
    except IntegrityError:      # the same key committed meanwhile by another submission
        replay = _replay(request_key, **replay_args)
        if replay:
            return replay
        raise


@transaction.atomic
def _lend(*, user, warehouse, wanted, request_key, replay_args, fields) -> LoanBatch:
    _lock_request_key(request_key)
    # A concurrent submission of this key waited above: it now sees what the first one created.
    replay = _replay(request_key, **replay_args)
    if replay:
        return replay
    _lock_warehouse(warehouse)
    inventories = Inventory.objects.in_bulk(list(wanted))
    if len(inventories) != len(wanted):
        raise ItemNotFound()
    for pk, (quantity, _note) in wanted.items():
        inventory = inventories[pk]
        if inventory.serial_number and quantity != _ONE:
            raise SerializedItemSingleUnit(
                f'{inventory.product_code} tiene número de serie (es un solo equipo): preste '
                'exactamente 1.'
            )
        if requires_integer_quantity(inventory.unit) and quantity != quantity.to_integral_value():
            raise IntegerQuantityRequired(
                f'{inventory.product_code} se presta por unidades enteras. Indique un número '
                'entero.'
            )

    rows = lock_stock_rows(warehouse, list(wanted))

    shortages = [
        (inventories[pk], rows.get(pk), quantity)
        for pk, (quantity, _note) in sorted(wanted.items())
        if pk not in rows or rows[pk].available_quantity < quantity
    ]
    if shortages:
        raise InsufficientAvailableStock(shortages)

    created = []
    for pk, (quantity, note) in wanted.items():
        created.append(ToolLoan.objects.create(
            warehouse=warehouse, inventory=inventories[pk], quantity=quantity, note=note,
            request_key=request_key, registered_by=user, **fields,
        ))
        row = rows[pk]
        row.loaned_quantity += quantity
        row.save(update_fields=['loaned_quantity', 'last_updated'])

    logger.info(
        'warehouse.tool_loan.created warehouse_id=%s loan_ids=%s lines=%s user_id=%s',
        warehouse.pk, ','.join(str(loan.pk) for loan in created), len(created), user.pk,
    )
    return LoanBatch(
        request_key=request_key, loans=_hydrate([loan.pk for loan in created]), created=True,
    )


# ---------------------------------------------------------------------------
# Return
# ---------------------------------------------------------------------------

def _return_lines(items: list) -> list:
    if not items:
        raise LoanEmpty()
    lines, seen = [], set()
    for data in items:
        condition = data.get('condition') or ToolReturnConditionChoices.OK
        if condition not in ToolReturnConditionChoices.values:
            raise InvalidValue({'condition': 'Condición de devolución no válida.'})
        quantity = _quantity(data['quantity'])
        note = _text(data.get('note'), field_name='note', length=_NOTE_LENGTH)
        if condition != ToolReturnConditionChoices.OK and not note:
            raise ReturnNoteRequired()
        key = (data['loan_id'], condition)
        if key in seen:
            raise DuplicateReturnLine()
        seen.add(key)
        lines.append({
            'loan_id': data['loan_id'], 'quantity': quantity, 'condition': condition, 'note': note,
        })
    return lines


def _ensure_returnable(inventory, quantity: Decimal, *, pending: Decimal) -> None:
    """
    THE rule for the quantity of a return line: taking back exactly what is pending is always
    allowed (the unit or the serial of the item may have changed since it was lent); a part of it
    only if the item can be split today: no serial, and whole where its unit says so.
    """
    if quantity == pending:
        return
    if inventory.serial_number:
        raise SerializedItemSingleUnit(
            f'{inventory.product_code} tiene número de serie (es un solo equipo): devuélvalo '
            'entero, en una sola línea.'
        )
    if requires_integer_quantity(inventory.unit) and quantity != quantity.to_integral_value():
        raise IntegerQuantityRequired(
            f'{inventory.product_code} se devuelve por unidades enteras. Solo se admite una '
            f'fracción al devolver todo lo pendiente ({movements.format_quantity(pending)}).'
        )


def _recently_registered(user, lines: list, returned_on) -> bool:
    """One of these exact events, by this user, less than 15 s ago (same window as the exits)."""
    events = Q(pk__in=[])
    for line in lines:
        events |= Q(loan_id=line['loan_id'], quantity=line['quantity'], condition=line['condition'])
    return ToolReturn.objects.filter(
        events, returned_on=returned_on, received_by=user,
        created_at__gte=timezone.now() - movements.DUPLICATE_EXIT_WINDOW,
    ).exists()


@transaction.atomic
def return_loans(
    *, user, warehouse: Warehouse, items: list, returned_on: datetime.date | None = None,
) -> ReturnBatch:
    """
    Take back several lines, all or nothing. ``items`` is
    ``[{'loan_id', 'quantity', 'condition', 'note'}]``. One loan may appear once per condition
    (2 fine and 1 broken are two lines).
    """
    _ensure_keeper(user, warehouse)
    lines = _return_lines(items)
    now = today()
    returned_on = returned_on or now
    if returned_on > now:
        raise InvalidValue({'returned_on': 'La fecha de devolución no puede ser futura.'})
    _ensure_operational(returned_on, 'returned_on')

    ids = sorted({line['loan_id'] for line in lines})
    of_warehouse = ToolLoan.objects.filter(pk__in=ids, warehouse=warehouse)
    inventory_ids = list(of_warehouse.values_list('pk', 'inventory_id'))     # no lock yet
    if len(inventory_ids) != len(ids):
        raise LoanNotFound()
    _lock_warehouse(warehouse)
    rows = lock_stock_rows(warehouse, [inventory_id for _pk, inventory_id in inventory_ids])
    loans = {loan.pk: loan for loan in of_warehouse.select_for_update().order_by('pk')}
    if len(loans) != len(ids):      # re-pointed to another warehouse while waiting
        raise LoanNotFound()

    # First: a double click on a complete return should not read as "already closed".
    if _recently_registered(user, lines, returned_on):
        raise DuplicateReturn()
    totals: dict = {}
    for line in lines:
        totals[line['loan_id']] = totals.get(line['loan_id'], _ZERO) + line['quantity']
    inventories = Inventory.objects.in_bulk([loan.inventory_id for loan in loans.values()])
    for pk, total in totals.items():
        loan = loans[pk]
        if not loan.is_open:
            raise LoanClosed()
        if returned_on < loan.loan_date:
            raise InvalidValue(
                {'returned_on': 'La devolución no puede ser anterior al préstamo.'}
            )
        if total > loan.pending_quantity:
            pending = movements.format_quantity(loan.pending_quantity)
            raise ReturnExceedsPending(
                f'La cantidad de {inventories[loan.inventory_id].product_code} supera lo pendiente '
                f'de devolver ({pending}). Indique {pending} o menos.'
            )
    for line in lines:
        loan = loans[line['loan_id']]
        _ensure_returnable(
            inventories[loan.inventory_id], line['quantity'], pending=loan.pending_quantity,
        )

    result = ReturnBatch()
    stock_changes: dict = {}
    for line in lines:
        loan = loans[line['loan_id']]
        event = ToolReturn.objects.create(
            loan=loan, quantity=line['quantity'], condition=line['condition'],
            returned_on=returned_on, note=line['note'], received_by=user,
        )
        result.returns.append(event)
        returned, broken = stock_changes.get(loan.inventory_id, (_ZERO, _ZERO))
        returned += line['quantity']
        if line['condition'] != ToolReturnConditionChoices.OK:
            broken += line['quantity']
            result.out_of_service.append(ToolOutOfService.objects.create(
                warehouse=warehouse, inventory_id=loan.inventory_id, quantity=line['quantity'],
                reason=OutOfServiceReasonChoices(line['condition']), note=line['note'],
                reported_on=returned_on, reported_by=user, source_return=event,
            ))
        stock_changes[loan.inventory_id] = (returned, broken)

    for pk, total in totals.items():
        loan = loans[pk]
        loan.closed_quantity += total
        # One UPDATE: the check constraint ties both columns.
        if loan.closed_quantity == loan.quantity:
            loan.closed_at = timezone.now()
        loan.save(update_fields=['closed_quantity', 'closed_at'])

    for inventory_id, (returned, broken) in stock_changes.items():
        row = rows.get(inventory_id)
        if row is None or row.loaned_quantity < returned:
            logger.error(
                'warehouse.tool_loan.stock_mismatch warehouse_id=%s inventory_id=%s',
                warehouse.pk, inventory_id,
            )
            raise LoanStockMismatch()
        row.loaned_quantity -= returned
        row.unserviceable_quantity += broken
        row.save(update_fields=['loaned_quantity', 'unserviceable_quantity', 'last_updated'])

    result.loans = _hydrate(ids)
    result.out_of_service = _hydrate_records([record.pk for record in result.out_of_service])
    logger.info(
        'warehouse.tool_loan.returned warehouse_id=%s loan_ids=%s events=%s out_of_service=%s '
        'user_id=%s',
        warehouse.pk, ','.join(map(str, ids)), len(result.returns), len(result.out_of_service),
        user.pk,
    )
    return result


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------

@transaction.atomic
def cancel_loan(*, user, loan_id: int, reason: str) -> ToolLoan:
    """Undo a loan registered by mistake: only while open and without any return."""
    found = (
        visible_loans(user).filter(pk=loan_id)
        .only('pk', 'warehouse', 'inventory').select_related(None).first()
    )
    if found is None:
        raise LoanNotFound()
    warehouse = Warehouse.objects.get(pk=found.warehouse_id)
    _ensure_keeper(user, warehouse)
    reason = _text(
        reason, field_name='reason', length=ToolLoan._meta.get_field('cancel_reason').max_length,
    )
    if not reason:
        raise CancelReasonRequired()
    _lock_warehouse(warehouse)
    rows = lock_stock_rows(warehouse, [found.inventory_id])
    loan = ToolLoan.objects.select_for_update().filter(pk=loan_id, warehouse=warehouse).first()
    if loan is None:
        raise LoanNotFound()
    if not loan.is_open:
        raise LoanClosed()
    if loan.returns.exists():
        raise LoanHasReturns()
    row = rows.get(loan.inventory_id)
    if row is None or row.loaned_quantity < loan.quantity:
        logger.error(
            'warehouse.tool_loan.stock_mismatch warehouse_id=%s inventory_id=%s',
            warehouse.pk, loan.inventory_id,
        )
        raise LoanStockMismatch()

    loan.closed_at = loan.cancelled_at = timezone.now()
    loan.cancelled_by = user
    loan.cancel_reason = reason
    loan.save(update_fields=['closed_at', 'cancelled_at', 'cancelled_by', 'cancel_reason'])
    row.loaned_quantity -= loan.quantity
    row.save(update_fields=['loaned_quantity', 'last_updated'])

    logger.info(
        'warehouse.tool_loan.cancelled warehouse_id=%s loan_id=%s user_id=%s',
        warehouse.pk, loan.pk, user.pk,
    )
    return _hydrate([loan.pk])[0]


# ---------------------------------------------------------------------------
# Unserviceable: mark, repair, write off
# ---------------------------------------------------------------------------

def _record_rows():
    return ToolOutOfService.objects.select_related(
        'warehouse', 'warehouse__project', 'inventory', 'reported_by', 'resolved_by',
        'source_return', 'source_return__loan', 'adjustment',
    )


def _hydrate_records(ids: list) -> list:
    found = _record_rows().in_bulk(ids) if ids else {}
    return [found[pk] for pk in ids]


def _record_quantity(value) -> Decimal:
    try:
        return _quantity(value)
    except LoanEmpty:
        raise InvalidValue({'quantity': 'Indique una cantidad mayor que cero.'}) from None


def _required_note(value, length: int) -> str:
    note = _text(value, field_name='note', length=length)
    if not note:
        raise OutOfServiceNoteRequired()
    return note


@transaction.atomic
def mark_out_of_service(
    *, user, warehouse: Warehouse, inventory_id: int, quantity, reason: str, note: str,
    reported_on: datetime.date | None = None,
) -> ToolOutOfService:
    """Set aside units that are on the shelf. ``warehouse`` comes resolved."""
    access.ensure_can_operate(user, warehouse)
    if reason not in OutOfServiceReasonChoices.values:
        raise InvalidValue({'reason': 'Motivo no válido.'})
    quantity = _record_quantity(quantity)
    note = _required_note(note, _RECORD_NOTE_LENGTH)
    now = today()
    reported_on = reported_on or now
    if reported_on > now:
        raise InvalidValue({'reported_on': 'La fecha del reporte no puede ser futura.'})
    _ensure_operational(reported_on, 'reported_on')

    _lock_warehouse(warehouse)
    inventory = Inventory.objects.filter(pk=inventory_id).first()
    if inventory is None:
        raise ItemNotFound()
    if inventory.serial_number and quantity != _ONE:
        raise SerializedItemSingleUnit(
            f'{inventory.product_code} tiene número de serie (es un solo equipo): marque '
            'exactamente 1.'
        )
    if requires_integer_quantity(inventory.unit) and quantity != quantity.to_integral_value():
        raise IntegerQuantityRequired(
            f'{inventory.product_code} se cuenta por unidades enteras. Indique un número entero.'
        )
    stock = lock_stock_rows(warehouse, [inventory.pk]).get(inventory.pk)

    # Before the available check: a double click on "mark everything" should not read as
    # "not enough stock". Only pending records: the resolved half of a split is not a new mark.
    if ToolOutOfService.objects.filter(
        warehouse=warehouse, inventory=inventory, quantity=quantity, reason=reason,
        note=note, reported_on=reported_on, reported_by=user, source_return__isnull=True,
        resolution='',
        created_at__gte=timezone.now() - movements.DUPLICATE_EXIT_WINDOW,
    ).exists():
        raise DuplicateOutOfService()
    if stock is None or stock.available_quantity < quantity:
        raise InsufficientAvailableStock([(inventory, stock, quantity)])

    record = ToolOutOfService.objects.create(
        warehouse=warehouse, inventory=inventory, quantity=quantity, reason=reason, note=note,
        reported_on=reported_on, reported_by=user,
    )
    stock.unserviceable_quantity += quantity
    stock.save(update_fields=['unserviceable_quantity', 'last_updated'])

    logger.info(
        'warehouse.out_of_service.marked warehouse_id=%s record_id=%s inventory_id=%s user_id=%s',
        warehouse.pk, record.pk, inventory.pk, user.pk,
    )
    return _hydrate_records([record.pk])[0]


class OutOfServicePermissions:
    """
    What ``user`` may do with each record: the SAME test the operations apply (who and state; the
    quantity and the note are inputs). Build one per request, then ask per record without queries.
    """

    def __init__(self, user):
        self.user_id = getattr(user, 'pk', None)
        self.operable = set(access.operable_warehouses(user).values_list('pk', flat=True))
        self.writes_off = bool(self.operable) and user.user_roles.filter(
            role__in=WRITE_OFF_ROLES,
        ).exists()

    def can_repair(self, record) -> bool:
        return not record.resolution and record.warehouse_id in self.operable

    def can_write_off(self, record) -> bool:
        return (
            self.can_repair(record) and self.writes_off and record.reported_by_id != self.user_id
        )


def _find_record(user, record_id) -> ToolOutOfService:
    """The record within the user's scope, without lock."""
    record = visible_out_of_service(user).filter(pk=record_id).first()
    if record is None:
        raise OutOfServiceNotFound()
    return record


def _ensure_may_write_off(user, record) -> None:
    if not user.user_roles.filter(role__in=WRITE_OFF_ROLES).exists():
        logger.warning(
            'warehouse.out_of_service.denied user_id=%s record_id=%s reason=role',
            user.pk, record.pk,
        )
        raise WriteOffForbidden()
    access.ensure_can_operate(user, record.warehouse)
    if record.reported_by_id == user.pk:
        logger.warning(
            'warehouse.out_of_service.denied user_id=%s record_id=%s reason=own_report',
            user.pk, record.pk,
        )
        raise WriteOffRequiresOtherPerson()


def _history_entry(record, *, quantity: Decimal, resolution: str, note: str) -> str:
    """One partial resolution, as it reads in the history of the record (and as it is compared)."""
    label = resolution_label(ToolOutOfService(reason=record.reason, resolution=resolution))
    return f'Resolución parcial «{label}», cantidad {quantity:.3f}. Nota: {note}'


def _record_history(user, record):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(ToolOutOfService),
        object_id=str(record.pk), user_id=user.pk,
    )


def _remember_partial(user, record, **operation) -> None:
    """
    The half that a split resolves is a new row with nothing pointing back, so the operation is
    written on the record it was made on (which keeps its id), in Django's history of the object
    (``LogEntry``): same transaction, seen by every process, and no migration. Not the cache: an
    entry written before the commit would survive a rollback (the numbering retry of a write-off
    would trip on itself), one written after it lets a waiting double click through. The message,
    note included, shows in the history of the record in the admin panel.
    """
    LogEntry.objects.create(
        user_id=user.pk, content_type=ContentType.objects.get_for_model(ToolOutOfService),
        object_id=str(record.pk), object_repr=f'Inoperativo {record.pk}', action_flag=CHANGE,
        change_message=_history_entry(record, **operation), action_time=timezone.now(),
    )


def _recently_resolved(user, record, **operation) -> bool:
    """This very operation on THIS record, by this user, less than 15 s ago."""
    return _record_history(user, record).filter(
        change_message=_history_entry(record, **operation),
        action_time__gte=timezone.now() - movements.DUPLICATE_EXIT_WINDOW,
    ).exists()


def _lock_for_resolution(user, found, *, resolution: str, quantity, note: str) -> tuple:
    """
    Locks Warehouse -> InventoryStock -> record, revalidates and returns
    ``(record, stock, quantity to resolve)``.
    """
    warehouse = found.warehouse
    _lock_warehouse(warehouse)
    stock = lock_stock_rows(warehouse, [found.inventory_id]).get(found.inventory_id)
    record = (
        ToolOutOfService.objects.select_for_update()
        .filter(pk=found.pk, warehouse=warehouse).first()
    )
    if record is None:              # re-pointed to another warehouse while waiting
        raise OutOfServiceNotFound()
    # A repeated partial resolution would silently take a second part.
    if quantity is not None and _recently_resolved(
        user, record, resolution=resolution, quantity=quantity, note=note,
    ):
        raise DuplicateResolution()
    if record.resolution:
        raise OutOfServiceResolved(
            f'Este registro ya figura como «{resolution_label(record)}». Actualice la pantalla.'
        )
    inventory = found.inventory
    if quantity is None:
        quantity = record.quantity
    if quantity > record.quantity:
        pending = movements.format_quantity(record.quantity)
        raise QuantityExceedsRecord(
            f'La cantidad de {inventory.product_code} supera lo pendiente en este registro '
            f'({pending}). Indique {pending} o menos.'
        )
    # Same rule as a return: everything is always allowed, a part only if the item splits today.
    if quantity != record.quantity:
        if inventory.serial_number:
            raise SerializedItemSingleUnit(
                f'{inventory.product_code} tiene número de serie (es un solo equipo): resuelva el '
                'registro completo.'
            )
        if requires_integer_quantity(inventory.unit) and quantity != quantity.to_integral_value():
            raise IntegerQuantityRequired(
                f'{inventory.product_code} se cuenta por unidades enteras. Solo se admite una '
                'fracción al resolver el registro completo '
                f'({movements.format_quantity(record.quantity)}).'
            )
    if stock is None or stock.unserviceable_quantity < quantity:
        logger.error(
            'warehouse.out_of_service.stock_mismatch warehouse_id=%s inventory_id=%s record_id=%s',
            warehouse.pk, record.inventory_id, record.pk,
        )
        raise OutOfServiceStockMismatch()
    return record, stock, quantity


def _close(record, quantity: Decimal, *, user, resolution: str, note: str) -> tuple:
    """
    ``(resolved id, remaining id or None)``. In a partial resolution the ORIGINAL record stays
    pending with what is left, and the resolved part is a new record with the same data of origin:
    whoever has that row on screen still finds it pending, with less.
    """
    outcome = {
        'resolution': resolution, 'resolved_on': today(), 'resolved_by': user,
        'resolution_note': note,
    }
    if quantity == record.quantity:
        for name, value in outcome.items():
            setattr(record, name, value)
        record.save(update_fields=list(outcome))
        return record.pk, None
    _remember_partial(user, record, quantity=quantity, resolution=resolution, note=note)
    part = ToolOutOfService.objects.create(
        warehouse_id=record.warehouse_id, inventory_id=record.inventory_id, quantity=quantity,
        reason=record.reason, note=record.note, reported_on=record.reported_on,
        reported_by_id=record.reported_by_id, source_return_id=record.source_return_id, **outcome,
    )
    record.quantity -= quantity
    record.save(update_fields=['quantity'])
    return part.pk, record.pk


def _resolution(resolved_id: int, remaining_id: int | None) -> Resolution:
    records = _hydrate_records([pk for pk in (resolved_id, remaining_id) if pk is not None])
    return Resolution(resolved=records[0], remaining=records[1] if remaining_id else None)


@transaction.atomic
def repair_out_of_service(*, user, record_id: int, note: str, quantity=None) -> Resolution:
    """The units (all by default) are usable again."""
    found = _find_record(user, record_id)
    access.ensure_can_operate(user, found.warehouse)
    note = _required_note(note, _RESOLUTION_NOTE_LENGTH)
    quantity = None if quantity is None else _record_quantity(quantity)
    resolution = OutOfServiceResolutionChoices.REPAIRED
    record, stock, quantity = _lock_for_resolution(
        user, found, resolution=resolution, quantity=quantity, note=note,
    )
    stock.unserviceable_quantity -= quantity
    stock.save(update_fields=['unserviceable_quantity', 'last_updated'])
    resolved_id, remaining_id = _close(
        record, quantity, user=user, resolution=resolution, note=note,
    )
    logger.info(
        'warehouse.out_of_service.repaired warehouse_id=%s record_id=%s resolved_id=%s '
        'remaining_id=%s reason=%s user_id=%s',
        record.warehouse_id, record.pk, resolved_id, remaining_id, record.reason, user.pk,
    )
    return _resolution(resolved_id, remaining_id)


def write_off_out_of_service(*, user, record_id: int, note: str, quantity=None) -> Resolution:
    """
    The units (all by default) stop belonging to the warehouse: a negative adjustment, visible in
    the kardex. The only operation of this module that changes the existences.
    """
    for _attempt in range(_NUMBERING_ATTEMPTS):
        try:
            return _write_off(user=user, record_id=record_id, note=note, quantity=quantity)
        except IntegrityError as error:
            if 'movement_number' not in str(error):
                raise
            logger.warning(
                'warehouse.out_of_service.numbering_collision record_id=%s user_id=%s',
                record_id, user.pk,
            )
    raise WriteOffBusy()


@transaction.atomic
def _write_off(*, user, record_id, note, quantity) -> Resolution:
    found = _find_record(user, record_id)
    _ensure_may_write_off(user, found)
    note = _required_note(note, _RESOLUTION_NOTE_LENGTH)
    quantity = None if quantity is None else _record_quantity(quantity)
    resolution = OutOfServiceResolutionChoices.WRITTEN_OFF
    record, stock, quantity = _lock_for_resolution(
        user, found, resolution=resolution, quantity=quantity, note=note,
    )
    # This order: once they stop being unserviceable the units are available, which is what the
    # adjustment asks for, and "held <= quantity" holds at every step.
    stock.unserviceable_quantity -= quantity
    stock.save(update_fields=['unserviceable_quantity', 'last_updated'])
    # Closed first: in a partial write-off the record that ends up written off is a new one, and
    # the note of the kardex must name it.
    resolved_id, remaining_id = _close(record, quantity, user=user, resolution=resolution, note=note)
    subject = f'inoperativo {resolved_id}'
    if resolved_id != record.pk:
        subject += f', parte del registro {record.pk}'
    warehouse = found.warehouse
    movement = movements.register_adjustment(
        found.inventory, -quantity, warehouse, warehouse.project_id,
        f'Baja definitiva de {subject} (motivo: {record.get_reason_display()}): {note}',
        user,
    )
    ToolOutOfService.objects.filter(pk=resolved_id).update(adjustment=movement)
    logger.info(
        'warehouse.out_of_service.written_off warehouse_id=%s record_id=%s resolved_id=%s '
        'remaining_id=%s movement_id=%s user_id=%s',
        record.warehouse_id, record.pk, resolved_id, remaining_id, movement.pk, user.pk,
    )
    return _resolution(resolved_id, remaining_id)


def resolution_label(record) -> str:
    """
    How the resolution reads to the user (``''`` while pending). Closing a LOST record as
    ``REPAIRED`` means the equipment turned up: «Recuperado».
    """
    if not record.resolution:
        return ''
    if (
        record.reason == OutOfServiceReasonChoices.LOST
        and record.resolution == OutOfServiceResolutionChoices.REPAIRED
    ):
        return 'Recuperado'
    return str(record.get_resolution_display())


def record_status(record) -> str:
    """``open`` / ``repaired`` / ``written_off``."""
    return record.resolution.lower() or RECORD_OPEN


def record_source(record) -> str:
    return SOURCE_RETURN if record.source_return_id else SOURCE_SHELF


def record_loan(record) -> ToolLoan | None:
    """
    The loan whose return created the record (its ``worker_name`` / ``worker_position`` say who had
    it), ``None`` if it was marked from the shelf. No query on the querysets of this module.
    """
    return record.source_return.loan if record.source_return_id else None


# ---------------------------------------------------------------------------
# Reads (scoped: Logistics everything, a keeper its warehouses, anyone else nothing)
# ---------------------------------------------------------------------------

def _in_scope(queryset, user, warehouse=None):
    warehouses = access.read_scope(user, warehouse)
    if warehouses is None:
        return queryset
    return queryset.filter(warehouse_id__in=[w.pk for w in warehouses])


def visible_loans(user, warehouse: Warehouse | None = None):
    """Loans the user may read (of ``warehouse`` if given), newest first."""
    return _in_scope(_loan_rows(), user, warehouse).order_by('-loan_date', '-pk')


def prefetch_returns(queryset):
    """``loan.returns.all()`` ready to serialize, in one query for all the loans."""
    returns = ToolReturn.objects.select_related('received_by').order_by('pk')
    return queryset.prefetch_related(Prefetch('returns', queryset=returns))


def wants_returns(params) -> bool:
    """``with_returns`` of the list: absent or ``false`` / ``true``; anything else is a 400."""
    value = params.get('with_returns')
    if value is None or value == 'false':
        return False
    if value == 'true':
        return True
    raise InvalidValue({'with_returns': 'Valor no válido. Use true o false.'})


def get_loan(user, loan_id) -> ToolLoan:
    """One loan with its returns (``loan.returns.all()``); :class:`LoanNotFound` out of scope."""
    loan = prefetch_returns(visible_loans(user)).filter(pk=loan_id).first()
    if loan is None:
        raise LoanNotFound()
    return loan


def _number(value, field_name: str) -> int:
    text = str(value).strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        raise InvalidValue({field_name: 'Valor no válido.'})
    return int(text)


def _day_param(params, name: str) -> datetime.date | None:
    """A strict ``AAAA-MM-DD`` filter; empty or absent = no filter."""
    text = params.get(name)
    if not text:
        return None
    if _ISO_DAY.fullmatch(text):
        try:
            return datetime.date.fromisoformat(text)
        except ValueError:      # 2026-02-30
            pass
    raise InvalidValue({name: 'Escriba una fecha válida con el formato AAAA-MM-DD.'})


def filter_loans(queryset, params, *, on: datetime.date | None = None):
    """
    Filters of the list (all optional, combined with AND). ``params`` is any mapping with ``.get``:

    - ``status``: open / closed (cancelled ones left out) / cancelled / overdue / all (default).
    - ``kind``, ``personal``, ``worker_key``, ``inventory``.
    - ``date``: lent or returned that day, cancelled ones left out.
    - ``date_from`` / ``date_to``: range of ``loan_date``, both inclusive.
    - ``search``: worker name, product code, description or serial number.
    """
    on = on or today()
    state = params.get('status') or STATUS_ALL
    if state not in STATUS_FILTERS:
        raise InvalidValue({'status': 'Estado no válido.'})
    if state == STATUS_OPEN:
        queryset = queryset.filter(closed_at__isnull=True)
    elif state == STATUS_OVERDUE:
        queryset = queryset.filter(closed_at__isnull=True, due_date__lt=on)
    elif state == STATUS_CLOSED:
        queryset = queryset.filter(closed_at__isnull=False, cancelled_at__isnull=True)
    elif state == STATUS_CANCELLED:
        queryset = queryset.filter(cancelled_at__isnull=False)

    if params.get('kind'):
        if params.get('kind') not in ToolLoanKindChoices.values:
            raise InvalidValue({'kind': 'Tipo de préstamo no válido.'})
        queryset = queryset.filter(kind=params.get('kind'))
    if params.get('personal'):
        queryset = queryset.filter(personal_id=_number(params.get('personal'), 'personal'))
    if params.get('inventory'):
        queryset = queryset.filter(inventory_id=_number(params.get('inventory'), 'inventory'))
    worker_key = (params.get('worker_key') or '').strip()
    search = (params.get('search') or '').strip()
    if '\x00' in worker_key or '\x00' in search:
        return queryset.none()
    if worker_key:
        queryset = queryset.filter(worker_key=worker_key)
    if params.get('date'):
        try:
            day = datetime.date.fromisoformat(str(params.get('date')))
        except ValueError:
            raise InvalidValue(
                {'date': 'Escriba una fecha válida con el formato AAAA-MM-DD.'}
            ) from None
        returned = ToolReturn.objects.filter(loan_id=OuterRef('pk'), returned_on=day)
        queryset = queryset.filter(
            Q(loan_date=day) | Q(Exists(returned)), cancelled_at__isnull=True,
        )
    date_from, date_to = _day_param(params, 'date_from'), _day_param(params, 'date_to')
    if date_from and date_to and date_from > date_to:
        raise InvalidValue({
            'date_to': 'La fecha inicial no puede ser posterior a la final.',
        })
    if date_from:
        queryset = queryset.filter(loan_date__gte=date_from)
    if date_to:
        queryset = queryset.filter(loan_date__lte=date_to)
    if search:
        queryset = queryset.filter(
            Q(worker_name__icontains=search)
            | Q(inventory__product_code__icontains=search)
            | Q(inventory__description__icontains=search)
            | Q(inventory__serial_number__icontains=search)
        )
    return queryset


def workers_queryset(
    user, warehouse: Warehouse | None = None, *, search: str = '',
    on: datetime.date | None = None,
):
    """
    One row per ``worker_key`` with open loans, by name. A ``values()`` queryset: paginate it
    and pass the page to :func:`worker_rows`. ``search`` matches the name, or the whole DNI or
    badge number of a registered worker among those loans (:func:`document_q`).
    """
    on = on or today()
    loans = _in_scope(ToolLoan.objects.all(), user, warehouse).filter(closed_at__isnull=True)
    search = (search or '').strip()
    if '\x00' in search:
        loans = loans.none()
    elif search:
        # The search picks the workers; each one is then counted with everything he holds, also
        # the loans typed with another spelling.
        # A document only narrows the loans already in scope: it reveals nobody else.
        by_document = Personal.objects.filter(document_q(search)).values('pk')
        matching = loans.filter(
            Q(worker_name__icontains=search) | Q(personal_id__in=by_document),
        ).values('worker_key')
        loans = loans.filter(worker_key__in=matching)
    # The name shown is the one of the latest loan (see ``worker_rows``), so it is also the one to
    # sort by: the greatest "zero-padded id + name" of the group is that loan.
    id_width = 19
    latest_name = Substr(
        Max(Concat(
            LPad(Cast('pk', CharField()), id_width, Value('0')), 'worker_name',
            output_field=CharField(),
        )),
        id_width + 1,
    )
    return (
        loans.values('worker_key')
        .annotate(
            name=latest_name,
            open_loans=Count('pk'),
            overdue_loans=Count('pk', filter=Q(due_date__lt=on)),
            oldest_loan_date=Min('loan_date'),
            latest_id=Max('pk'),
        )
        .order_by('name', 'worker_key')
    )


def worker_rows(page) -> list:
    """The rows of :func:`workers_queryset` with the data of each worker's latest loan (1 query)."""
    page = list(page)
    latest = ToolLoan.objects.select_related('personal').in_bulk([row['latest_id'] for row in page])
    rows = []
    for row in page:
        loan = latest[row['latest_id']]
        rows.append({
            'worker': {
                'personal_id': loan.personal_id,
                'name': loan.worker_name,
                'position': loan.worker_position,
                'key': loan.worker_key,
                'is_active': worker_is_active(loan),
            },
            'open_loans': row['open_loans'],
            'overdue_loans': row['overdue_loans'],
            'oldest_loan_date': row['oldest_loan_date'],
        })
    return rows


def visible_out_of_service(user, warehouse: Warehouse | None = None):
    """Unserviceable records the user may read (of ``warehouse`` if given), newest first."""
    return _in_scope(_record_rows(), user, warehouse).order_by('-reported_on', '-pk')


def get_out_of_service(user, record_id) -> ToolOutOfService:
    """One record; :class:`OutOfServiceNotFound` if it does not exist or is out of scope."""
    return _find_record(user, record_id)


def filter_out_of_service(queryset, params):
    """
    Filters of the list (all optional, combined with AND):

    - ``status``: open (default) / resolved / all.
    - ``reason``, ``resolution``, ``inventory``. With ``resolution`` send ``status`` resolved or
      all: the default only lists pending ones.
    - ``search``: product code, description, serial number or note of the report.

    ``status=resolved`` lists the latest resolutions first (by date, then the newest record);
    otherwise the order of the queryset stays.
    """
    state = params.get('status') or RECORD_OPEN
    if state not in RECORD_FILTERS:
        raise InvalidValue({'status': 'Estado no válido.'})
    if state == RECORD_OPEN:
        queryset = queryset.filter(resolution='')
    elif state == RECORD_RESOLVED:
        queryset = queryset.exclude(resolution='').order_by('-resolved_on', '-pk')
    if params.get('reason'):
        if params.get('reason') not in OutOfServiceReasonChoices.values:
            raise InvalidValue({'reason': 'Motivo no válido.'})
        queryset = queryset.filter(reason=params.get('reason'))
    if params.get('resolution'):
        if params.get('resolution') not in OutOfServiceResolutionChoices.values:
            raise InvalidValue({'resolution': 'Resolución no válida.'})
        queryset = queryset.filter(resolution=params.get('resolution'))
    if params.get('inventory'):
        queryset = queryset.filter(inventory_id=_number(params.get('inventory'), 'inventory'))
    search = (params.get('search') or '').strip()
    if '\x00' in search:
        return queryset.none()
    if search:
        queryset = queryset.filter(
            Q(inventory__product_code__icontains=search)
            | Q(inventory__description__icontains=search)
            | Q(inventory__serial_number__icontains=search)
            | Q(note__icontains=search)
        )
    return queryset


def summary(user, warehouse: Warehouse | None = None, *, on: datetime.date | None = None) -> dict:
    """Counters of the screen. ``returned_today`` counts loans that had a return today."""
    on = on or today()
    loans = _in_scope(ToolLoan.objects.all(), user, warehouse)
    counts = loans.aggregate(
        open=Count('pk', filter=Q(closed_at__isnull=True)),
        overdue=Count('pk', filter=Q(closed_at__isnull=True, due_date__lt=on)),
        lent_today=Count('pk', filter=Q(loan_date=on, cancelled_at__isnull=True)),
    )
    counts['returned_today'] = (
        ToolReturn.objects.filter(returned_on=on, loan__in=loans.values('pk'))
        .order_by().values('loan_id').distinct().count()
    )
    counts['out_of_service_open'] = (
        _in_scope(ToolOutOfService.objects.all(), user, warehouse).filter(resolution='').count()
    )
    return counts
