"""
Where what the Central hands out for a request goes (SYSPCC-048), and what a request shows of it.

:func:`delivery_destination_for` is the ONLY place that decides between consumption and a transfer
to the warehouse of the project. It never changes the request nor its workflow.
"""
from decimal import Decimal

from django.db.models import F, Sum

from apps.core.enums import RQFlowChoices, TransferStatusChoices, WarehouseKindChoices
from apps.warehouse.models import InventoryStock, Warehouse, WarehouseTransfer
from apps.warehouse.serializers_warehouses import warehouse_ref
from apps.warehouse.services.availability import available_sum
from apps.warehouse.services.scope import lock_warehouse_shared, stock_rows_q

CONSUMPTION = 'CONSUMPTION'
TRANSFER = 'TRANSFER'


def _project_store(project_id):
    """The active warehouse of the project, or ``None``."""
    if not project_id:
        return None
    return Warehouse.objects.filter(
        kind=WarehouseKindChoices.PROJECT, project_id=project_id, is_active=True,
    ).first()


def delivery_destination_for(request, *, lock: bool = False, hold: bool = False):
    """
    The project warehouse a delivery of ``request`` travels to, or ``None`` for consumption:
    only an OPERATIONS request whose project has an active warehouse with the switch on.

    ``lock`` (writes, inside a transaction and BEFORE any stock row): holds the warehouse row
    shared and reads it again, so a deactivation or a switch-off waits for the delivery, or the
    delivery waits for it and sees the result. ``hold`` also holds it when the switch is off: the
    user confirmed a mode, so it must not change before the commit.
    """
    if request.flow != RQFlowChoices.OPERATIONS:
        return None
    store = _project_store(request.project_id)
    if store is None:
        return None
    if lock and (hold or store.receives_request_deliveries):
        lock_warehouse_shared(store)
        store = Warehouse.objects.filter(pk=store.pk, is_active=True).first()
    return store if store is not None and store.receives_request_deliveries else None


def destination_mode(store) -> str:
    return CONSUMPTION if store is None else TRANSFER


def destination_data(store) -> dict:
    """``{'mode': 'CONSUMPTION'}`` or ``{'mode': 'TRANSFER', 'warehouse': {...}}``."""
    if store is None:
        return {'mode': CONSUMPTION}
    return {'mode': TRANSFER, 'warehouse': warehouse_ref(store)}


def delivery_destination_data(request) -> dict:
    """
    What a screen warns about before delivering (the delivery decides again, under lock).
    No stock data.
    """
    return destination_data(delivery_destination_for(request))


def project_stock(project_id, inventory_ids):
    """
    ``{inventory_id: Decimal}`` AVAILABLE in the warehouse of the project (items without stock are
    absent), or ``None`` when the project has no active warehouse. Informative only.
    """
    store = _project_store(project_id)
    if store is None:
        return None
    rows = (
        InventoryStock.objects
        .filter(stock_rows_q([store]), inventory_id__in=list(inventory_ids))
        .order_by().values('inventory_id').annotate(total=available_sum())
    )
    return {row['inventory_id']: row['total'] or Decimal('0') for row in rows}


def site_transfers(request) -> list:
    """Transfers that serve ``request``, oldest first. No stock nor quantities."""
    transfers = (
        WarehouseTransfer.objects
        .filter(request=request)
        .select_related('destination', 'out_group')
        .annotate(missing=Sum(F('items__quantity_sent') - F('items__quantity_received')))
        .order_by('pk')
    )
    return [
        {
            'id': transfer.pk,
            'transfer_number': transfer.transfer_number,
            'guide_number': transfer.out_group.internal_guide_number,
            'status': transfer.status,
            'status_display': transfer.get_status_display(),
            'destination_name': transfer.destination.name,
            'sent_at': transfer.created_at,
            'received_at': transfer.received_at,
            'has_difference': transfer.status == TransferStatusChoices.RECEIVED_WITH_DIFFERENCE,
            'resolution': transfer.resolution or None,
            'missing_units': (
                f'{transfer.missing:.3f}'
                if transfer.status == TransferStatusChoices.RECEIVED_WITH_DIFFERENCE else None
            ),
        }
        for transfer in transfers
    ]
