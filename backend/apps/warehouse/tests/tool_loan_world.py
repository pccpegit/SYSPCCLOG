"""Shared world of the tool loan tests (SYSPCC-052). All names, DNI and badges are invented."""
import uuid
from decimal import Decimal

from django.db.models import Sum

from apps.core.models import Personal
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    ToolLoan,
    ToolOutOfService,
    ToolReturn,
)
from apps.warehouse.services import tool_loans

from .transfer_world import build_world, load

ZERO = Decimal('0')


def D(value) -> Decimal:
    return Decimal(str(value))


def loan_world():
    """``build_world`` plus a drill (serial), a grinder (units), and two workers."""
    world = build_world()
    world.grinder = Inventory.objects.create(
        product_code='TL-001', description='AMOLADORA DE PRUEBA', unit='UND',
    )
    world.drill = Inventory.objects.create(
        product_code='TL-002', description='TALADRO DE PRUEBA', unit='UND', serial_number='ZZ-991',
    )
    for warehouse in (world.central, world.a):
        load(world, warehouse, world.grinder, 10)
    load(world, world.central, world.drill, 1)
    load(world, world.central, world.cable, '20.5')
    world.worker = Personal.objects.create(
        dni='90000001', apellidos_nombres='ZUTANO PRUEBA, Fulano', puesto='Soldador',
        numero_fotocheck='FK-7001',
    )
    world.ceased = Personal.objects.create(
        dni='90000002', apellidos_nombres='MENGANO CESADO, Prueba', estado='CESADO',
    )
    return world


def lend(world, *lines, user=None, warehouse=None, request_key=None, **kwargs):
    """``lines``: ``(item, quantity)``. Lends to ``world.worker`` unless a name is given."""
    if 'worker_name' not in kwargs:
        kwargs.setdefault('personal_id', world.worker.pk)
    return tool_loans.create_loans(
        user=user or world.central_keeper, warehouse=warehouse or world.central,
        items=[{'inventory_id': item.pk, 'quantity': D(q)} for item, q in lines],
        request_key=request_key or uuid.uuid4(), **kwargs,
    )


def give_back(world, *lines, user=None, warehouse=None, **kwargs):
    """``lines``: ``(loan, quantity)`` or ``(loan, quantity, condition, note)``."""
    items = []
    for line in lines:
        loan, quantity, *rest = line
        condition, note = rest if rest else ('OK', '')
        items.append({'loan_id': loan.pk, 'quantity': D(quantity), 'condition': condition, 'note': note})
    return tool_loans.return_loans(
        user=user or world.central_keeper, warehouse=warehouse or world.central, items=items,
        **kwargs,
    )


def figures(warehouse, item) -> tuple:
    """``(existences, loaned, unserviceable)``."""
    row = InventoryStock.objects.get(warehouse=warehouse, inventory=item)
    return row.quantity, row.loaned_quantity, row.unserviceable_quantity


def snapshot() -> tuple:
    """Everything the service could write; equal before and after a refusal."""
    return (
        list(InventoryStock.objects.order_by('pk').values_list(
            'pk', 'quantity', 'loaned_quantity', 'unserviceable_quantity')),
        list(ToolLoan.objects.order_by('pk').values_list('pk', 'closed_quantity', 'closed_at')),
        ToolReturn.objects.count(), ToolOutOfService.objects.count(),
        InventoryMovement.objects.count(), MovementGroup.objects.count(),
    )


def assert_invariants():
    """Per stock row: lent = what the open loans miss; unserviceable = the pending records."""
    for row in InventoryStock.objects.all():
        scope = {'warehouse_id': row.warehouse_id, 'inventory_id': row.inventory_id}
        loaned = sum(
            (l.quantity - l.closed_quantity
             for l in ToolLoan.objects.filter(closed_at__isnull=True, **scope)), ZERO,
        )
        broken = ToolOutOfService.objects.filter(resolution='', **scope).aggregate(
            t=Sum('quantity'))['t'] or ZERO
        assert (row.loaned_quantity, row.unserviceable_quantity) == (loaned, broken), scope
    for loan in ToolLoan.objects.filter(cancelled_at__isnull=True):
        returned = loan.returns.aggregate(t=Sum('quantity'))['t'] or ZERO
        assert loan.closed_quantity == returned
