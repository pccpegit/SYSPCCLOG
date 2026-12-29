"""World shared by the transfer tests (SYSPCC-047). All names are invented."""
from decimal import Decimal
from types import SimpleNamespace

from apps.core.enums import RoleChoices, WarehouseOriginChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, InventoryStock
from apps.warehouse.services import movements
from apps.warehouse.services.scope import (
    get_central_warehouse,
    resolve_legacy_warehouse,
    stock_rows_q,
)

from .conftest import make_user

BASE = '/api/v1/warehouse/'
URL = f'{BASE}transfers/'


def build_world() -> SimpleNamespace:
    project_a = Project.objects.create(code='TR-A', name='Proyecto Alfa')
    project_b = Project.objects.create(code='TR-B', name='Proyecto Beta')
    stores = {
        'central': get_central_warehouse(),
        'a': resolve_legacy_warehouse(WarehouseOriginChoices.SITE, project_a),
        'b': resolve_legacy_warehouse(WarehouseOriginChoices.SITE, project_b),
        'legacy': resolve_legacy_warehouse(WarehouseOriginChoices.SITE),
        'office': resolve_legacy_warehouse(WarehouseOriginChoices.OFFICE),
    }
    users = {
        'chief': make_user('t_chief', RoleChoices.LOGISTICS_CHIEF),
        'supervisor': make_user('t_sup', RoleChoices.LOGISTICS_SUPERVISOR),
        'coordinator': make_user('t_coord', RoleChoices.LOGISTICS_COORDINATOR),
        'central_keeper': make_user('t_central', RoleChoices.CENTRAL_WAREHOUSE),
        'keeper_a': make_user('t_keeper_a', RoleChoices.SITE_WAREHOUSE, project_a),
        'keeper_b': make_user('t_keeper_b', RoleChoices.SITE_WAREHOUSE, project_b),
        'requester': make_user('t_requester', RoleChoices.REQUESTER),
    }
    helmet = Inventory.objects.create(product_code='TRF-001', description='CASCO DE PRUEBA', unit='UND')
    cable = Inventory.objects.create(product_code='TRF-002', description='CABLE DE PRUEBA', unit='M')
    return SimpleNamespace(
        project_a=project_a, project_b=project_b, helmet=helmet, cable=cable, **stores, **users,
    )


def load(world, warehouse, item, quantity):
    """Stock with its movement behind it, so the kardex and the stock agree."""
    movements.register_entry_batch(
        [{'inventory_id': item.pk, 'quantity': Decimal(str(quantity))}],
        warehouse, None, 'PURCHASE', '', '', '', world.chief,
    )


def stock(warehouse, item) -> Decimal:
    rows = InventoryStock.objects.filter(stock_rows_q([warehouse]), inventory=item)
    return sum((row.quantity for row in rows), Decimal('0'))


def payload(origin, destination, *lines, **extra) -> dict:
    return {
        'origin': origin.pk, 'destination': destination.pk,
        'items': [{'inventory': item.pk, 'quantity': str(quantity)} for item, quantity in lines],
        **extra,
    }


def reception(*lines, **extra) -> dict:
    return {
        'items': [{'inventory': item.pk, 'quantity_received': str(q)} for item, q in lines], **extra,
    }
