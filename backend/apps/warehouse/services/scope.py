"""
Which warehouse a stock row, movement or document belongs to (SYSPCC-043).

At runtime, services translate between the legacy key ``(warehouse_type, project, department)``
and :class:`~apps.warehouse.models.Warehouse` here, and only this module knows what "the Central
pool" is. A query that filters the pool by hand
anywhere else silently stops seeing (or discounting) stock: ``test_warehouse_scope_guard``
fails the build on it.

Release A writes both: the new foreign key and the legacy columns that mirror it. While the
deployment is running, pods of the previous release still write rows without the foreign key;
readers keep counting those Central rows (:func:`central_pool_q`) and writers adopt them
(:func:`lock_stock_rows`). ``sync_warehouse_fk`` closes the rest.

Migration ``0016_backfill_warehouses`` (also run by ``sync_warehouse_fk``) carries its OWN copy
of the mapping: a migration must keep working against the historical models, whatever this module
becomes later. The admin mirrors only which columns each type uses. The codes and names below must
stay equal to the ones of 0016 (``test_matches_the_warehouses_of_the_backfill``).
"""
import logging
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import Q

from apps.core.enums import WarehouseKindChoices, WarehouseOriginChoices
from apps.core.models import Department, Project
from apps.warehouse.models import InventoryStock, Warehouse
from apps.warehouse.models.inventory import MAX_STOCK_QUANTITY

logger = logging.getLogger(__name__)

CENTRAL_CODE = 'CENTRAL'
LEGACY_SITE_CODE = 'SITE'
OFFICE_CODE = 'OFFICE'


# ---------------------------------------------------------------------------
# Warehouses
# ---------------------------------------------------------------------------

def get_central_warehouse() -> Warehouse:
    """
    The Central warehouse. Not cached on purpose: it is one indexed query, and a cached instance
    would outlive the row (tests with ``transaction=True`` flush the one the migration creates).
    """
    return Warehouse.objects.get_or_create(
        code=CENTRAL_CODE,
        defaults={'name': 'Almacén Central', 'kind': WarehouseKindChoices.CENTRAL},
    )[0]


def resolve_legacy_warehouse(warehouse_type: str, project=None, department=None) -> Warehouse:
    """
    The warehouse of a legacy key, creating it on first use.

    ``CENTRAL`` -> Central (whatever the project); ``SITE`` with project -> ``OBRA-<code>``;
    ``SITE`` without project -> ``SITE``; ``OFFICE`` -> ``OFFICE-<dept.code>`` or ``OFFICE``.
    ``project`` / ``department`` accept an instance or a primary key; an id that does not exist
    counts as "none", as the stock writes always did.
    """
    if warehouse_type == WarehouseOriginChoices.CENTRAL:
        return get_central_warehouse()
    lookup, defaults = _legacy_lookup(warehouse_type, project, department)
    return Warehouse.objects.get_or_create(defaults=defaults, **lookup)[0]


def find_legacy_warehouse(warehouse_type: str, project=None, department=None):
    """Like :func:`resolve_legacy_warehouse` but read-only: ``None`` when it does not exist yet."""
    if warehouse_type == WarehouseOriginChoices.CENTRAL:
        return Warehouse.objects.filter(code=CENTRAL_CODE).first()
    lookup, _defaults = _legacy_lookup(warehouse_type, project, department)
    return Warehouse.objects.filter(**lookup).first()


def _legacy_lookup(warehouse_type, project, department) -> tuple:
    """``(lookup, defaults)`` of the non-Central warehouse of a legacy key."""
    if warehouse_type == WarehouseOriginChoices.SITE:
        project = _instance(Project, project)
        if project is None:
            return {'code': LEGACY_SITE_CODE}, {
                'name': 'Almacén de Obra – histórico (sin proyecto)', 'kind': WarehouseKindChoices.LEGACY,
            }
        return {'kind': WarehouseKindChoices.PROJECT, 'project': project}, {
            'code': f'OBRA-{project.code}', 'name': f'Almacén de Obra – {project.name}'[:200],
        }

    if warehouse_type == WarehouseOriginChoices.OFFICE:
        department = _instance(Department, department)
        if department is None:
            return {'code': OFFICE_CODE}, {
                'name': 'Almacén de Oficina – histórico (sin departamento)', 'kind': WarehouseKindChoices.OFFICE,
            }
        return {'code': f'{OFFICE_CODE}-{department.code}'}, {
            'name': f'Almacén de Oficina – {department.name}'[:200],
            'kind': WarehouseKindChoices.OFFICE,
            'department': department,
        }

    raise ValueError(f'Almacén desconocido: {warehouse_type!r}')


def _instance(model, value):
    if value is None or isinstance(value, model):
        return value
    return model.objects.filter(pk=value).first() if value else None


def legacy_stock_key(warehouse: Warehouse) -> dict:
    """The legacy columns a stock row of ``warehouse`` carries (mirror of the foreign key)."""
    if warehouse.kind == WarehouseKindChoices.CENTRAL:
        warehouse_type, project_id, department_id = WarehouseOriginChoices.CENTRAL, None, None
    elif warehouse.kind == WarehouseKindChoices.OFFICE:
        warehouse_type, project_id, department_id = WarehouseOriginChoices.OFFICE, None, warehouse.department_id
    else:  # PROJECT and the historical SITE pool (project NULL)
        warehouse_type, project_id, department_id = WarehouseOriginChoices.SITE, warehouse.project_id, None
    return {'warehouse_type': warehouse_type, 'project_id': project_id, 'department_id': department_id}


# ---------------------------------------------------------------------------
# The Central pool
# ---------------------------------------------------------------------------

def central_pool_q(prefix: str = '') -> Q:
    """
    Stock rows of the Central pool. ``prefix`` is the relation path to ``InventoryStock``.

    Also matches the Central rows a pod of the previous release wrote without the foreign key.
    The warehouse is filtered with a subquery, never a join, so it works with FOR UPDATE.
    """
    central = Warehouse.objects.filter(kind=WarehouseKindChoices.CENTRAL).values('pk')
    return Q(**{f'{prefix}warehouse__in': central}) | Q(**{
        f'{prefix}warehouse__isnull': True,
        f'{prefix}warehouse_type': WarehouseOriginChoices.CENTRAL,
        f'{prefix}project__isnull': True,
        f'{prefix}department__isnull': True,
    })


def central_outside_pool_q() -> Q:
    """
    Legacy Central rows tied to a project or department: stock the pool does not include.
    Only rows without warehouse can be in that state (the backfill folds them into the pool).
    """
    return (
        Q(warehouse__isnull=True, warehouse_type=WarehouseOriginChoices.CENTRAL)
        & (Q(project__isnull=False) | Q(department__isnull=False))
    )


# ---------------------------------------------------------------------------
# Rows of a set of warehouses (read scoping, SYSPCC-045)
# ---------------------------------------------------------------------------

def stock_rows_q(warehouses, prefix: str = '') -> Q:
    """
    Stock rows of ``warehouses``, including the rows without the foreign key that carry their
    legacy key (written by pods of the previous release). ``prefix`` is the relation path to
    ``InventoryStock``. An empty list matches nothing.
    """
    warehouses = list(warehouses)
    query = Q(**{f'{prefix}warehouse__in': [w.pk for w in warehouses]})
    for warehouse in warehouses:
        if warehouse.kind == WarehouseKindChoices.CENTRAL:
            query |= central_pool_q(prefix)
        else:
            key = {f'{prefix}{name}': value for name, value in legacy_stock_key(warehouse).items()}
            query |= Q(**{f'{prefix}warehouse__isnull': True}, **key)
    return query


def document_rows_q(warehouses, prefix: str = '') -> Q:
    """Same as :func:`stock_rows_q` for movements and vales (FK ``warehouse_obj``)."""
    warehouses = list(warehouses)
    query = Q(**{f'{prefix}warehouse_obj__in': [w.pk for w in warehouses]})
    for warehouse in warehouses:
        key = legacy_stock_key(warehouse)
        legacy = {f'{prefix}warehouse_obj__isnull': True, f'{prefix}warehouse': key['warehouse_type']}
        if key['warehouse_type'] == WarehouseOriginChoices.SITE:
            legacy[f'{prefix}project_id'] = key['project_id']
        query |= Q(**legacy)
    return query


# ---------------------------------------------------------------------------
# Locking the stock rows of one warehouse
# ---------------------------------------------------------------------------

def lock_warehouse_shared(warehouse: Warehouse) -> bool:
    """
    Current ``is_active`` of ``warehouse``, holding a SHARE lock on its row until the transaction
    ends: writers do not block each other, but a deactivation (``FOR NO KEY UPDATE``) waits for
    them and they wait for it. Take it BEFORE any stock row. The ORM has no ``FOR SHARE``;
    SQLite has no row locks.
    """
    sql = f'SELECT is_active FROM {Warehouse._meta.db_table} WHERE id = %s'
    if connection.vendor == 'postgresql':
        sql += ' FOR SHARE'
    with connection.cursor() as cursor:
        cursor.execute(sql, [warehouse.pk])
        row = cursor.fetchone()
    return bool(row and row[0])


def lock_stock_rows(warehouse: Warehouse, inventory_ids) -> dict:
    """
    ``{inventory_id: InventoryStock}`` of ``warehouse``, locked in ``inventory_id`` order.
    Items without a row are absent. Must run inside a transaction.

    Legacy rows with the same key and no warehouse are adopted: the oldest one gets the foreign
    key, or their quantities are added to the row that already has it and they are deleted.
    """
    rows = (
        InventoryStock.objects.select_for_update()
        .filter(
            Q(warehouse=warehouse) | Q(warehouse__isnull=True, **legacy_stock_key(warehouse)),
            inventory_id__in=list(inventory_ids),
        )
        .order_by('inventory_id', 'pk')
    )
    grouped: dict = {}
    for row in rows:
        grouped.setdefault(row.inventory_id, []).append(row)
    return {inventory_id: _adopt(warehouse, group) for inventory_id, group in grouped.items()}


def _adopt(warehouse: Warehouse, rows: list) -> InventoryStock:
    if len(rows) == 1 and rows[0].warehouse_id == warehouse.pk:
        return rows[0]

    rows.sort(key=lambda r: (r.warehouse_id is None, r.pk))  # the row with the FK survives
    survivor, orphans = rows[0], rows[1:]
    quantity = sum((r.quantity for r in rows), Decimal('0'))
    # SYSPCC-051: what is lent or unserviceable moves with its units.
    loaned = sum((r.loaned_quantity for r in rows), Decimal('0'))
    unserviceable = sum((r.unserviceable_quantity for r in rows), Decimal('0'))
    if quantity > MAX_STOCK_QUANTITY:
        raise ValueError('La suma de las filas de stock excede la cantidad máxima permitida.')

    # Taken before anything changes: merged rows are deleted and this log is their only trace.
    detail = ', '.join(
        f'id={r.pk} quantity={r.quantity} loaned={r.loaned_quantity} '
        f'unserviceable={r.unserviceable_quantity} warehouse_id={r.warehouse_id} '
        f'project_id={r.project_id} department_id={r.department_id}'
        for r in rows
    )

    with transaction.atomic():
        if orphans:
            survivor.site_location = next((r.site_location for r in rows if r.site_location), '')
            InventoryStock.objects.filter(pk__in=[r.pk for r in orphans]).delete()
        survivor.warehouse = warehouse
        survivor.quantity = quantity
        survivor.loaned_quantity = loaned
        survivor.unserviceable_quantity = unserviceable
        survivor.save(update_fields=[
            'warehouse', 'quantity', 'loaned_quantity', 'unserviceable_quantity', 'site_location',
            'last_updated',
        ])

    # In the message, not in ``extra``: the production formatter does not print extra fields.
    logger.warning(
        'warehouse.stock.legacy_row_adopted warehouse=%s item=%s row=%s total=%s rows=[%s]',
        warehouse.code, survivor.inventory_id, survivor.pk, quantity, detail,
    )
    return survivor


def get_or_create_stock(inventory, warehouse: Warehouse, project_id=None) -> tuple:
    """
    ``(row, created)`` of ``(inventory, warehouse)``; an existing row comes back locked.

    ``project_id`` never segments new stock. It only matters for a Central movement that names a
    project while a legacy row of that project is still outside the pool (written by a pod of the
    previous release, not yet synced): the movement keeps using that row, as it always did, until
    ``sync_warehouse_fk`` folds it into the pool. No such row is ever created here.
    """
    with transaction.atomic():
        if project_id and warehouse.kind == WarehouseKindChoices.CENTRAL:
            off_pool = (
                InventoryStock.objects.select_for_update()
                .filter(
                    central_outside_pool_q(), inventory=inventory, project_id=project_id,
                    department__isnull=True,
                )
                .first()
            )
            if off_pool is not None:
                return off_pool, False
        row = lock_stock_rows(warehouse, [inventory.pk]).get(inventory.pk)
        if row is not None:
            return row, False
        return InventoryStock.objects.get_or_create(
            inventory=inventory, warehouse=warehouse,
            defaults={**legacy_stock_key(warehouse), 'quantity': Decimal('0')},
        )
