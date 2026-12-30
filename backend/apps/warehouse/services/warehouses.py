"""
Administration of warehouses (SYSPCC-045). A warehouse is born here (or in migration 0016):
a ``project`` sent with a movement never creates one.
"""
import logging

from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError

from apps.core.enums import TransferStatusChoices, WarehouseKindChoices
from apps.core.models import Project
from apps.warehouse.models import InventoryStock, Warehouse, WarehouseTransfer
from apps.warehouse.services.scope import get_central_warehouse, stock_rows_q

logger = logging.getLogger(__name__)


class WarehouseProjectExists(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Este proyecto ya tiene un almacén de obra.'
    default_code = 'WAREHOUSE_PROJECT_EXISTS'


class WarehouseHasStock(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = (
        'No se puede desactivar: el almacén todavía tiene stock. Primero debe quedar en cero; '
        'puede enviarlo a otro almacén desde el menú «Traslados».'
    )
    default_code = 'WAREHOUSE_HAS_STOCK'


class WarehouseHasOpenTransfers(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = (
        'No se puede desactivar: el almacén tiene traslados en tránsito. Confirme su recepción '
        'o anúlelos primero.'
    )
    default_code = 'WAREHOUSE_HAS_OPEN_TRANSFERS'


class WarehouseProtected(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'El Almacén Central no se puede desactivar.'
    default_code = 'WAREHOUSE_PROTECTED'


class RequestDeliveriesProjectOnly(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = (
        'Solo un almacén de obra puede recibir los despachos de requerimientos. Active esta '
        'opción en el almacén de obra del proyecto.'
    )
    default_code = 'REQUEST_DELIVERIES_PROJECT_ONLY'


def _with_stock(warehouse: Warehouse):
    return InventoryStock.objects.filter(stock_rows_q([warehouse]), quantity__gt=0)


def items_with_stock(warehouses: list) -> dict:
    """``{warehouse_id: items with quantity > 0}``, in one query for the whole page."""
    if not warehouses:
        return {}
    counts = InventoryStock.objects.filter(quantity__gt=0).aggregate(**{
        f'w{w.pk}': Count('inventory_id', filter=stock_rows_q([w]), distinct=True) for w in warehouses
    })
    return {w.pk: counts[f'w{w.pk}'] for w in warehouses}


def transfer_destinations():
    """Active Central and project warehouses: where a transfer can go (SYSPCC-047)."""
    get_central_warehouse()
    return (
        Warehouse.objects
        .filter(is_active=True, kind__in=(WarehouseKindChoices.CENTRAL, WarehouseKindChoices.PROJECT))
        .order_by(
            Case(When(kind=WarehouseKindChoices.CENTRAL, then=Value(0)), default=Value(1),
                 output_field=IntegerField()),
            'name', 'pk',
        )
    )


def available_projects():
    """Active projects without a warehouse."""
    taken = Warehouse.objects.filter(kind=WarehouseKindChoices.PROJECT).values('project_id')
    return Project.objects.filter(is_active=True).exclude(pk__in=taken).order_by('name', 'pk')


def create_project_warehouse(*, project: Project, name: str, user) -> Warehouse:
    if Warehouse.objects.filter(kind=WarehouseKindChoices.PROJECT, project=project).exists():
        raise WarehouseProjectExists()
    code = f'OBRA-{project.code}'
    if Warehouse.objects.filter(code=code).exists():    # a project code reused after a rename
        raise ValidationError({'project': f'Ya existe un almacén con el código {code}.'})
    try:
        with transaction.atomic():
            warehouse = Warehouse.objects.create(
                code=code,
                name=(name or '').strip() or f'Almacén de Obra – {project.name}'[:200],
                kind=WarehouseKindChoices.PROJECT,
                project=project,
                created_by=user,
            )
    except IntegrityError:      # two concurrent creations of the same project
        logger.warning('warehouse.create.conflict project_id=%s user_id=%s', project.pk, user.pk)
        raise WarehouseProjectExists() from None
    logger.info(
        'warehouse.created warehouse_id=%s code=%s project_id=%s user_id=%s',
        warehouse.pk, warehouse.code, project.pk, user.pk,
    )
    return warehouse


@transaction.atomic
def update_warehouse(
    warehouse: Warehouse, *, user, name=None, is_active=None, receives_request_deliveries=None,
) -> Warehouse:
    """
    Rename, (de)activate and/or switch the reception of request deliveries (SYSPCC-048). The row is locked so the stock check and the change are one: stock
    writes hold it shared (``lock_warehouse_shared``). ``no_key`` does not block foreign keys.
    """
    warehouse = Warehouse.objects.select_for_update(no_key=True).get(pk=warehouse.pk)
    changed = []
    if receives_request_deliveries is not None:
        if warehouse.kind != WarehouseKindChoices.PROJECT:
            raise RequestDeliveriesProjectOnly()
        if receives_request_deliveries != warehouse.receives_request_deliveries:
            warehouse.receives_request_deliveries = receives_request_deliveries
            changed.append('receives_request_deliveries')
    if is_active is not None and is_active != warehouse.is_active:
        if not is_active:
            if warehouse.kind == WarehouseKindChoices.CENTRAL:
                raise WarehouseProtected()
            # Transfers hold the row shared while they are created (SYSPCC-047).
            if WarehouseTransfer.objects.filter(
                Q(origin=warehouse) | Q(destination=warehouse),
                status=TransferStatusChoices.IN_TRANSIT,
            ).exists():
                raise WarehouseHasOpenTransfers()
            if _with_stock(warehouse).exists():
                raise WarehouseHasStock()
        warehouse.is_active = is_active
        changed.append('is_active')
    if name is not None and name != warehouse.name:
        warehouse.name = name
        changed.append('name')
    if changed:
        warehouse.save(update_fields=changed + ['updated_at'])
        logger.info(
            'warehouse.updated warehouse_id=%s fields=%s is_active=%s receives_request_deliveries=%s '
            'user_id=%s',
            warehouse.pk, ','.join(changed), warehouse.is_active,
            warehouse.receives_request_deliveries, user.pk,
        )
    return warehouse
