"""
Serial number of a catalog item (SYSPCC-051). An item with a serial is ONE physical piece of
equipment: there is at most one unit of it, and it is whole.

The units of an item are everything that belongs to some warehouse or can still come back to one:
the existences of every stock row, what travels in a transfer, and the difference of a received
transfer that Logistics has not settled yet (``RETURN_TO_ORIGIN`` would bring it back).

Only what ADDS units is checked (entry, positive adjustment, import) plus setting the serial.
Exits, new transfers and reservations never raise the count.

Concurrency (PostgreSQL). The stock rows of an item are different per warehouse, so the item row
serializes them. Global lock order::

    Request -> RequestItem -> WarehouseTransfer -> Warehouse (shared) -> Inventory
        -> MovementGroup numbering -> InventoryStock -> GuideSequence

* whoever adds units takes ``FOR KEY SHARE`` on the item (what the foreign key of the movement
  takes anyway at commit) and, only for an item with serial, ``FOR NO KEY UPDATE``: entries of
  the same equipment queue up, entries of items without serial never wait for each other;
* setting or changing a serial takes ``FOR UPDATE``, which waits for every writer in flight.
"""
import logging
import unicodedata
from decimal import Decimal

from django.db import connection
from django.db.models import DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.core.enums import TransferStatusChoices
from apps.warehouse.models import Inventory, InventoryStock, WarehouseTransferItem
from apps.warehouse.services.site_locations import normalize_site_location

logger = logging.getLogger(__name__)

SERIAL_NUMBER_MAX_LENGTH = Inventory._meta.get_field('serial_number').max_length

_ZERO = Decimal('0')
_ONE = Decimal('1')

# Characters that show nothing but are letters, symbols or marks for Unicode (the control and
# format ones are already refused by ``normalize_site_location``).
_BLANK_CHARACTERS = frozenset('\u115f\u1160\u2800\u3164\uffa0')
# Private use, and combining marks left alone after composing (U+034F, variation selectors...).
_REJECTED_SERIAL_CATEGORIES = frozenset({'Co', 'Mn', 'Me'})


class SerializedItemSingleUnit(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Un ítem con número de serie admite como máximo 1 unidad.'
    default_code = 'SERIALIZED_ITEM_SINGLE_UNIT'


def normalize_serial_number(value) -> str:
    """
    One trimmed line of visible text (``''`` = no serial), composed (NFC); ``ValueError``
    otherwise. Stricter than the other free texts: two serials that look alike must be equal, or
    the repeated-serial warning is dodged.
    """
    invalid = 'El número de serie contiene caracteres no válidos.'
    try:
        # Same cleaning rule as the other one-line free texts of the warehouse.
        text = unicodedata.normalize('NFC', normalize_site_location(value))
    except ValueError:
        raise ValueError(invalid) from None
    if any(
        char in _BLANK_CHARACTERS or unicodedata.category(char) in _REJECTED_SERIAL_CATEGORIES
        for char in text
    ):
        raise ValueError(invalid)
    return text


# ---------------------------------------------------------------------------
# How many units there are
# ---------------------------------------------------------------------------

def _total(queryset, expression):
    """Correlated SUM per item, 0 without rows."""
    return Coalesce(
        Subquery(
            queryset.filter(inventory_id=OuterRef('pk')).order_by()
            .values('inventory_id').annotate(total=Sum(expression)).values('total'),
        ),
        Value(_ZERO), output_field=DecimalField(max_digits=14, decimal_places=3),
    )


def units_of(inventory_ids, *, arriving_transfer_id=None) -> dict:
    """
    ``{inventory_id: (existences, outside_any_warehouse)}``. ``arriving_transfer_id``: the
    transfer whose pending units are the ones being entered now (reception, cancellation,
    settlement, reversal of a delivery), so they are not counted twice.

    One statement, hence one snapshot: a transfer committed meanwhile cannot be missed by both sums.
    """
    pending = WarehouseTransferItem.objects.filter(
        Q(transfer__status=TransferStatusChoices.IN_TRANSIT)
        | Q(transfer__status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, transfer__resolution='')
    )
    if arriving_transfer_id is not None:
        pending = pending.exclude(transfer_id=arriving_transfer_id)
    rows = (
        Inventory.objects.filter(pk__in=list(inventory_ids))
        .annotate(
            existences=_total(InventoryStock.objects.all(), F('quantity')),
            away=_total(
                pending, F('quantity_sent') - Coalesce('quantity_received', Value(_ZERO)),
            ),
        )
        .values_list('pk', 'existences', 'away')
    )
    return {pk: (existences, away) for pk, existences, away in rows}


def exceeds_single_unit(total, added=_ZERO) -> bool:
    """More than one unit, or a fraction of the equipment."""
    total = total + added
    return total > _ONE or total != total.to_integral_value()


def _quantity_text(value) -> str:
    return format(Decimal(value).normalize(), 'f')


def _detail(existences, away) -> str:
    text = f'en almacenes: {_quantity_text(existences)}'
    if away:
        text += f'; en traslado o con diferencia por conciliar: {_quantity_text(away)}'
    return text


# ---------------------------------------------------------------------------
# Adding units
# ---------------------------------------------------------------------------

def lock_for_new_units(inventory_ids) -> list:
    """
    Lock the items that are about to receive units and return the ids of those with serial.
    Call it inside the transaction, BEFORE any stock row.
    """
    ids = sorted(set(inventory_ids))
    if not ids:
        return []
    sql = (
        f'SELECT id, serial_number FROM {Inventory._meta.db_table} '
        f'WHERE id IN ({", ".join(["%s"] * len(ids))}) ORDER BY id'
    )
    if connection.vendor == 'postgresql':
        sql += ' FOR KEY SHARE'      # the ORM has no such clause; SQLite has no row locks
    with connection.cursor() as cursor:
        cursor.execute(sql, ids)
        serialised = [pk for pk, serial in cursor.fetchall() if serial]
    if not serialised:
        return []
    return [
        pk for pk, serial in
        Inventory.objects.select_for_update(no_key=True).filter(pk__in=serialised)
        .order_by('pk').values_list('pk', 'serial_number')
        if serial
    ]


def positions_without_room(lines, serialised_ids) -> set:
    """
    Query twin of :func:`ensure_room_for` for a caller that leaves lines out instead of failing.
    ``lines``: ``[(inventory_id, quantity)]``, served in order; ``serialised_ids``: what
    :func:`lock_for_new_units` returned for them. Returns the positions that do not fit.
    """
    if not serialised_ids:
        return set()
    taken = {
        pk: existences + away for pk, (existences, away) in units_of(serialised_ids).items()
    }
    left_out = set()
    for position, (inventory_id, quantity) in enumerate(lines):
        if inventory_id not in taken:
            continue
        if exceeds_single_unit(taken[inventory_id], quantity):
            left_out.add(position)
        else:
            taken[inventory_id] += quantity
    return left_out


def ensure_room_for(incoming: dict, *, arriving_transfer_id=None, show_figures=False) -> None:
    """
    ``incoming``: ``{inventory_id: Decimal}`` of items WITH serial, already locked by
    :func:`lock_for_new_units`. Raises :class:`SerializedItemSingleUnit`.

    ``show_figures``: the totals cover EVERY warehouse, so they are only written for who may
    read them all (``access.can_view_all``); without a user, never.
    """
    if not incoming:
        return
    totals = units_of(incoming, arriving_transfer_id=arriving_transfer_id)
    for inventory_id in sorted(incoming):
        existences, away = totals[inventory_id]
        if not exceeds_single_unit(existences + away, incoming[inventory_id]):
            continue
        code = Inventory.objects.values_list('product_code', flat=True).get(pk=inventory_id)
        logger.warning('warehouse.serial.units_rejected inventory_id=%s', inventory_id)
        if show_figures:
            reason = (
                'admite como máximo 1 unidad entre todos los almacenes '
                f'({_detail(existences, away)}).'
            )
        elif existences + away > 0:
            reason = 'su unidad ya existe (en un almacén o en traslado) y no se puede sumar otra.'
        else:
            reason = 'solo puede ingresar 1 unidad entera.'
        raise SerializedItemSingleUnit(
            f'{code} tiene número de serie (es un solo equipo): {reason} Registre cada equipo como '
            'un ítem aparte.'
        )


# ---------------------------------------------------------------------------
# Setting the serial
# ---------------------------------------------------------------------------

def lock_item(inventory_id):
    """The item locked against every writer of its units (``None`` if it no longer exists)."""
    return Inventory.objects.select_for_update().filter(pk=inventory_id).first()


def ensure_serial_allowed(item, serial: str, *, show_figures=False) -> None:
    """
    ``item`` comes from :func:`lock_item` and still carries its previous serial. Re-sending the
    same one, or removing it, is always fine. ``show_figures``: see :func:`ensure_room_for`.
    """
    if not serial or serial == item.serial_number:
        return
    existences, away = units_of([item.pk])[item.pk]
    if not exceeds_single_unit(existences + away):
        return
    logger.warning('warehouse.serial.assignment_rejected inventory_id=%s', item.pk)
    head = f'No se puede poner número de serie a {item.product_code}'
    if show_figures:
        raise SerializedItemSingleUnit(
            f'{head}: un ítem con serie es un solo equipo y admite como máximo 1 unidad '
            f'({_detail(existences, away)}). Deje 1 unidad en este ítem y registre los demás equipos '
            'como ítems aparte.'
        )
    state = 'ya tiene más de una unidad' if existences + away > _ONE else 'su cantidad no es entera'
    raise SerializedItemSingleUnit(
        f'{head}: {state} (contando todos los almacenes) y un ítem con serie es un solo equipo. '
        'Pida a Logística que lo revise.'
    )
