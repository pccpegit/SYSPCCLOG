"""
Hands the historical site pool (warehouse ``SITE``, stock without project) to the warehouse of a
project (SYSPCC-045). Foreign keys are re-pointed: no movement is created, the kardex is the same.
"""
import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import Q

from apps.core.enums import TransferStatusChoices, WarehouseKindChoices, WarehouseOriginChoices
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    ToolLoan,
    ToolOutOfService,
    Warehouse,
    WarehouseDispatch,
    WarehouseTransfer,
)
from apps.warehouse.models.inventory import MAX_STOCK_QUANTITY
from apps.warehouse.services.scope import (
    LEGACY_SITE_CODE,
    document_rows_q,
    legacy_stock_key,
    lock_stock_rows,
    stock_rows_q,
)

logger = logging.getLogger(__name__)


class AssignmentError(Exception):
    """The assignment cannot run; the message is for the operator."""


@transaction.atomic
def assign_legacy_site_warehouse(project_code: str, *, dry_run: bool = False) -> dict:
    """
    Move stock, movements, vales, dispatches, loans and unserviceable records of the historical
    pool to the warehouse of ``project_code``. Idempotent: a second run finds nothing. Returns the counters.
    """
    # Lock order, the one of the movements: warehouses, then stock (by item), then documents.
    # ``no_key``: inserting a movement (FOR KEY SHARE on its warehouse) is not blocked by itself;
    # writers to these warehouses take FOR SHARE and wait, so none runs in the middle.
    wanted = Q(kind=WarehouseKindChoices.PROJECT, project__code=project_code) | Q(code=LEGACY_SITE_CODE)
    locked = list(
        Warehouse.objects.select_for_update(no_key=True, of=('self',)).filter(wanted).order_by('pk')
    )
    target = next((w for w in locked if w.kind == WarehouseKindChoices.PROJECT), None)
    legacy = next((w for w in locked if w.code == LEGACY_SITE_CODE), None)
    if target is None:
        raise AssignmentError(
            f'El proyecto {project_code} no existe o no tiene almacén de obra. Créelo primero en '
            'Administración de almacenes.'
        )
    if not target.is_active:
        raise AssignmentError(f'El almacén {target.code} está desactivado.')

    result = {
        'stock_rows': 0, 'stock_merged': 0, 'quantity': Decimal('0'),
        'movement_groups': 0, 'movements': 0, 'dispatches': 0,
        'tool_loans': 0, 'out_of_service': 0, 'target': target.code,
    }
    if legacy is None:
        return result
    # An open transfer of the historical pool would give its material back to the pool after it
    # was handed over (SYSPCC-047).
    open_q = Q(status=TransferStatusChoices.IN_TRANSIT) | Q(
        status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, resolution='',
    )
    if WarehouseTransfer.objects.filter(open_q, Q(origin=legacy) | Q(destination=legacy)).exists():
        raise AssignmentError(
            'El almacén histórico tiene traslados en tránsito o con diferencias por conciliar. '
            'Ciérrelos antes de asignarlo.'
        )

    items = sorted(set(
        InventoryStock.objects.filter(stock_rows_q([legacy])).values_list('inventory_id', flat=True)
    ))
    groups = MovementGroup.objects.filter(document_rows_q([legacy]))
    movements = InventoryMovement.objects.filter(document_rows_q([legacy]))
    dispatches = WarehouseDispatch.objects.filter(
        Q(origin_warehouse=legacy) | Q(movement_group__in=groups.values('pk'))
    )
    result['movement_groups'] = groups.count()
    result['movements'] = movements.count()
    result['dispatches'] = dispatches.count()

    source_rows = lock_stock_rows(legacy, items)
    target_rows = lock_stock_rows(target, items)
    for inventory_id in items:
        row = source_rows[inventory_id]
        existing = target_rows.get(inventory_id)
        result['stock_rows'] += 1
        result['quantity'] += row.quantity
        if existing is None:
            row.warehouse = target
            for name, value in legacy_stock_key(target).items():
                setattr(row, name, value)
            row.save()
            continue
        total = existing.quantity + row.quantity
        if total > MAX_STOCK_QUANTITY:
            raise AssignmentError(
                f'La suma de stock del ítem {inventory_id} supera la cantidad máxima permitida.'
            )
        result['stock_merged'] += 1
        # In the message: the deleted row survives only in this log line.
        logger.warning(
            'warehouse.assign_legacy.stock_merged item=%s removed_row=%s removed_quantity=%s '
            'row=%s previous_quantity=%s total=%s target=%s dry_run=%s',
            inventory_id, row.pk, row.quantity, existing.pk, existing.quantity, total,
            target.code, dry_run,
        )
        existing.quantity = total
        # SYSPCC-051: what is lent or unserviceable moves with its units.
        existing.loaned_quantity += row.loaned_quantity
        existing.unserviceable_quantity += row.unserviceable_quantity
        existing.site_location = existing.site_location or row.site_location
        row.delete()
        existing.save(update_fields=[
            'quantity', 'loaned_quantity', 'unserviceable_quantity', 'site_location', 'last_updated',
        ])

    # SYSPCC-052: they follow the units counted in the two columns moved above (after the stock
    # rows, which is also the lock order of a loan or a return).
    result['tool_loans'] = ToolLoan.objects.filter(warehouse=legacy).update(warehouse=target)
    result['out_of_service'] = (
        ToolOutOfService.objects.filter(warehouse=legacy).update(warehouse=target)
    )

    # Dispatches first: their filter reads the vales that are re-pointed below.
    dispatches.update(origin_warehouse=target)
    for queryset in (movements, groups):
        ids = list(queryset.values_list('pk', flat=True))
        for start in range(0, len(ids), 500):
            chunk = queryset.model.objects.filter(pk__in=ids[start:start + 500])
            chunk.filter(project__isnull=True).update(project=target.project_id)
            chunk.update(warehouse_obj=target, warehouse=WarehouseOriginChoices.SITE)

    if dry_run:
        transaction.set_rollback(True)
    else:
        logger.warning(
            'warehouse.assign_legacy.done target=%s stock_rows=%s merged=%s quantity=%s '
            'movement_groups=%s movements=%s dispatches=%s tool_loans=%s out_of_service=%s',
            target.code, result['stock_rows'], result['stock_merged'], result['quantity'],
            result['movement_groups'], result['movements'], result['dispatches'],
            result['tool_loans'], result['out_of_service'],
        )
    return result
