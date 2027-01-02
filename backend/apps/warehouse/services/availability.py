"""
Available stock (SYSPCC-051): what can be taken out of a warehouse.

``InventoryStock.quantity`` is what BELONGS to the warehouse, on the shelf or in someone's hands.
Lent and unserviceable units are still part of it, so every question "how much can leave?" or "how
much usable stock is there?" is answered here, and this is the only place that writes the
subtraction. Guarded by ``tests/test_available_stock_guard.py``.

The check constraints of ``InventoryStock`` keep ``available >= 0``; the services still compare
against it before writing, so the user gets a message instead of an ``IntegrityError``.
"""
from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum

_ZERO = Decimal('0')


def available_of(row) -> Decimal:
    """Available quantity of one stock row (``InventoryStock.available_quantity``)."""
    return row.quantity - row.loaned_quantity - row.unserviceable_quantity


def available_expression(prefix: str = '') -> ExpressionWrapper:
    """Per-row database expression. ``prefix`` is the relation path to ``InventoryStock``."""
    return ExpressionWrapper(
        F(f'{prefix}quantity') - F(f'{prefix}loaned_quantity') - F(f'{prefix}unserviceable_quantity'),
        output_field=DecimalField(),
    )


def available_sum(stock_q: Q | None = None, *, prefix: str = '') -> Sum:
    """
    ``SUM`` of the available quantity, restricted to ``stock_q``. NULL without rows (wrap it in
    ``Coalesce`` to get 0). Use ``prefix='stocks__'`` on an ``Inventory`` queryset.
    """
    return Sum(available_expression(prefix), filter=stock_q, output_field=DecimalField())


def held_text(loaned: Decimal = _ZERO, unserviceable: Decimal = _ZERO) -> str:
    """
    ``'prestado: 2, inoperativo: 1'`` for a stock error message; only what is not zero, so it is
    ``''`` when nothing is held.
    """
    from apps.warehouse.services.movements import format_quantity    # movements imports this module

    parts = []
    if loaned:
        parts.append(f'prestado: {format_quantity(loaned)}')
    if unserviceable:
        parts.append(f'inoperativo: {format_quantity(unserviceable)}')
    return ', '.join(parts)


def held_suffix(row) -> str:
    """``' (prestado: 2)'`` for a stock row, ``''`` when nothing of it is held."""
    text = held_text(row.loaned_quantity, row.unserviceable_quantity)
    return f' ({text})' if text else ''
