"""
Free-text location of an item in a warehouse other than the Central (SYSPCC-046), stored in
``InventoryStock.site_location``. The Central keeps ``Inventory.location`` / ``floor`` and its
pavilion layout (``services/locations.py``): nothing here touches them.
"""
import logging
import unicodedata

from django.db import transaction
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.core.enums import WarehouseKindChoices
from apps.warehouse.models import InventoryStock
from apps.warehouse.services.access import WarehouseInactive, ensure_can_operate
from apps.warehouse.services.scope import (
    get_or_create_stock,
    lock_stock_rows,
    lock_warehouse_shared,
    stock_rows_q,
)

logger = logging.getLogger(__name__)

SITE_LOCATION_MAX_LENGTH = InventoryStock._meta.get_field('site_location').max_length


# Control, format (invisible or text-reversing, e.g. U+202E), surrogate and unassigned characters.
_REJECTED_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Cn'})

INACTIVE_MESSAGE = (
    'Este almacén está desactivado: no se puede cambiar la ubicación. Logística puede reactivarlo '
    'en «Almacenes».'
)


class UseAssignLocations(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = (
        'En el Almacén Central la ubicación se registra por pabellón, sección y nivel. '
        'Use «Asignar ubicación».'
    )
    default_code = 'USE_ASSIGN_LOCATIONS'


def normalize_site_location(value: str) -> str:
    """One line of visible text; ``ValueError`` if it carries control or format characters."""
    text = ' '.join(str(value or '').split())
    if any(unicodedata.category(char) in _REJECTED_CATEGORIES for char in text):
        raise ValueError('La ubicación contiene caracteres no válidos.')
    return text


def require_site_warehouse(warehouse) -> None:
    if warehouse.kind == WarehouseKindChoices.CENTRAL:
        raise UseAssignLocations()


@transaction.atomic
def set_site_location(*, user, inventory, warehouse, location: str) -> str:
    """
    Store (or, with ``''``, clear) where ``inventory`` is in ``warehouse``. A text creates the
    stock row with quantity 0 if there is none; clearing never creates one. Same lock order as the
    movements: warehouse, then stock row.
    """
    try:
        ensure_can_operate(user, warehouse)
    except WarehouseInactive:
        raise WarehouseInactive(INACTIVE_MESSAGE) from None
    require_site_warehouse(warehouse)
    if not lock_warehouse_shared(warehouse):
        raise WarehouseInactive(INACTIVE_MESSAGE)
    if location:
        row = get_or_create_stock(inventory, warehouse)[0]
    else:
        row = lock_stock_rows(warehouse, [inventory.pk]).get(inventory.pk)
    if row is not None:
        # ``update``: the quantity and ``last_updated`` (a stock figure) stay as they are.
        InventoryStock.objects.filter(pk=row.pk).update(site_location=location)
    # The text is free input: it is never logged.
    logger.info(
        'warehouse.location.site_set user_id=%s warehouse_id=%s inventory_id=%s cleared=%s',
        user.pk, warehouse.pk, inventory.pk, not location,
    )
    return location


# ---------------------------------------------------------------------------
# Which location a read shows
# ---------------------------------------------------------------------------

SOURCE_CENTRAL = 'central'      # Inventory.location / floor
SOURCE_SITE = 'site'            # site_location of the only store in scope
SOURCE_NONE = 'none'            # several stores, or none: there is no single answer


def location_source(warehouses) -> str:
    """``warehouses``: a read scope as ``access.read_scope`` gives it (``None``: everything)."""
    if warehouses is None or any(w.kind == WarehouseKindChoices.CENTRAL for w in warehouses):
        return SOURCE_CENTRAL
    return SOURCE_SITE if len(warehouses) == 1 else SOURCE_NONE


def shown_location(source: str, item, *, site_text: str = '', show_central: bool = True) -> str:
    """
    THE rule of which location of ``item`` a read shows (API and Excel alike). ``source`` is
    :func:`location_source` of the scope, ``site_text`` the free text of the only store in it and
    ``show_central`` whether the reader may see positions of the Central.
    """
    if source == SOURCE_SITE:
        return site_text
    if source == SOURCE_CENTRAL and show_central:
        # 'PISO n' when only the floor is known; legacy free text is shown as it was typed.
        return item.location_display or item.location
    return ''


def first_site_location(stock_rows) -> str:
    """Of the (already scoped) stock rows of one item."""
    return next((row.site_location for row in stock_rows if row.site_location), '')


def site_locations_by_key(warehouses, inventory_ids) -> dict:
    """``{(inventory_id, warehouse_id): text}`` of ``warehouses``, in one query."""
    if not warehouses:
        return {}
    rows = (
        InventoryStock.objects
        .filter(stock_rows_q(warehouses), inventory_id__in=list(inventory_ids))
        .exclude(site_location='')
        .values_list('inventory_id', 'warehouse_id', 'site_location')
    )
    return {(inventory_id, warehouse_id): text for inventory_id, warehouse_id, text in rows}
