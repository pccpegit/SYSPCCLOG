"""
SYSPCC-043 (Release A, backfill): create the warehouses and point every existing row to one.

Mapping of the legacy key ``(warehouse_type, project, department)``:

* ``CENTRAL, *, *``      -> ``CENTRAL`` (also the rows tied to a project or department);
* ``SITE, P, *``         -> ``OBRA-<P.code>``;
* ``SITE, NULL, *``      -> ``SITE`` (historical, without project; created only if needed);
* ``OFFICE, *, D``       -> ``OFFICE-<D.code>``;  ``OFFICE, *, NULL`` -> ``OFFICE``.

Stock rows that end up in the same ``(inventory, warehouse)`` are merged adding their quantities
(NULLs are distinct for the legacy unique_together, so duplicated pool rows are possible). The
legacy columns of the rows assigned here are normalised to the key of their warehouse, so readers
of the old key and of the new foreign key see the same stock.

The migration ABORTS (and rolls back) if a row is left without warehouse or if the quantity of any
item and warehouse type changes. It is idempotent: ``backfill_warehouses`` can run again to adopt
the rows written by pods of the previous release. It uses only ``apps.get_model``.

Reverse is a no-op on purpose: reverting 0015 drops the new columns and table. Merged rows are not
split again (each merge and normalisation is logged); movements and vales are never modified
beyond their new foreign key.
"""

import logging
from collections import defaultdict
from decimal import Decimal

from django.db import connections, migrations, transaction
from django.db.models import Sum

logger = logging.getLogger('apps.warehouse.migrations')

MAX_QUANTITY = Decimal('999999999.999')
THOUSANDTH = Decimal('0.001')


class BackfillError(Exception):
    """The data cannot be mapped safely; nothing is committed."""


class _Warehouses:
    """Get-or-create the warehouse of a legacy key, only when some row needs it."""

    def __init__(self, apps, alias):
        self.alias = alias
        self.Warehouse = apps.get_model('warehouse', 'Warehouse')
        self.Project = apps.get_model('core', 'Project')
        self.Department = apps.get_model('core', 'Department')
        self.cache = {}

    def _get_or_create(self, defaults, **lookup):
        return self.Warehouse.objects.using(self.alias).get_or_create(defaults=defaults, **lookup)[0]

    def central(self):
        return self.resolve('CENTRAL', None, None)

    def resolve(self, warehouse_type, project_id, department_id):
        """Return the Warehouse for the key, or None if the type is unknown."""
        if warehouse_type == 'CENTRAL':
            key = ('CENTRAL', None)
        elif warehouse_type == 'SITE':
            key = ('SITE', project_id)
        elif warehouse_type == 'OFFICE':
            key = ('OFFICE', department_id)
        else:
            return None
        if key not in self.cache:
            self.cache[key] = self._create(*key)
        return self.cache[key]

    def _create(self, warehouse_type, owner_id):
        if warehouse_type == 'CENTRAL':
            return self._get_or_create({'name': 'Almacén Central', 'kind': 'CENTRAL'}, code='CENTRAL')
        if warehouse_type == 'SITE':
            if owner_id is None:
                return self._get_or_create(
                    {'name': 'Almacén de Obra – histórico (sin proyecto)', 'kind': 'LEGACY'}, code='SITE',
                )
            project = self.Project.objects.using(self.alias).get(pk=owner_id)
            return self._get_or_create(
                {'code': f'OBRA-{project.code}', 'name': f'Almacén de Obra – {project.name}'[:200]},
                kind='PROJECT', project_id=owner_id,
            )
        if owner_id is None:
            return self._get_or_create({'name': 'Almacén de Oficina – histórico (sin departamento)', 'kind': 'OFFICE'}, code='OFFICE')
        department = self.Department.objects.using(self.alias).get(pk=owner_id)
        return self._get_or_create(
            {'name': f'Almacén de Oficina – {department.name}'[:200], 'kind': 'OFFICE', 'department_id': owner_id},
            code=f'OFFICE-{department.code}',
        )


def _legacy_key(warehouse):
    """Legacy (warehouse_type, project_id, department_id) that mirrors a warehouse."""
    if warehouse.kind == 'CENTRAL':
        return 'CENTRAL', None, None
    if warehouse.kind == 'PROJECT':
        return 'SITE', warehouse.project_id, None
    if warehouse.kind == 'LEGACY':
        return 'SITE', None, None
    return 'OFFICE', None, warehouse.department_id


def _stock_totals(InventoryStock, alias):
    """Quantity per (item, warehouse type): the invariant the backfill must preserve."""
    rows = (
        InventoryStock.objects.using(alias)
        .values('inventory_id', 'warehouse_type')
        .annotate(total=Sum('quantity'))
        .order_by()
    )
    return {
        (row['inventory_id'], row['warehouse_type']): Decimal(row['total']).quantize(THOUSANDTH)
        for row in rows
    }


def _backfill_stock(apps, alias, warehouses):
    InventoryStock = apps.get_model('warehouse', 'InventoryStock')
    stocks = InventoryStock.objects.using(alias)

    groups = defaultdict(list)
    for row in stocks.select_for_update().order_by('inventory_id', 'id'):
        warehouse_id = row.warehouse_id
        if warehouse_id is None:
            target = warehouses.resolve(row.warehouse_type, row.project_id, row.department_id)
            if target is None:
                continue  # reported by the final check
            warehouse_id = target.pk
        groups[(row.inventory_id, warehouse_id)].append(row)

    by_id = {w.pk: w for w in warehouses.Warehouse.objects.using(alias).all()}
    assigned = merged = 0
    for (inventory_id, warehouse_id), rows in groups.items():
        if len(rows) == 1 and rows[0].warehouse_id is not None:
            continue
        # The row that already has the FK wins (the partial unique index allows only one),
        # otherwise the oldest.
        rows.sort(key=lambda r: (r.warehouse_id is None, r.pk))
        survivor, duplicates = rows[0], rows[1:]
        quantity = sum((r.quantity for r in rows), Decimal('0'))
        if quantity > MAX_QUANTITY:
            raise BackfillError(f'La suma del ítem {inventory_id} excede la capacidad de la columna.')
        warehouse_type, project_id, department_id = _legacy_key(by_id[warehouse_id])

        for row in rows:
            old_key = (row.warehouse_type, row.project_id, row.department_id)
            if old_key != (warehouse_type, project_id, department_id) or duplicates:
                logger.warning(
                    'warehouse.backfill.stock_row item=%s row=%s key=%s quantity=%s survivor=%s warehouse=%s',
                    inventory_id, row.pk, old_key, row.quantity, survivor.pk, by_id[warehouse_id].code,
                )

        changes = {
            'warehouse_id': warehouse_id,
            'warehouse_type': warehouse_type,
            'project_id': project_id,
            'department_id': department_id,
            'quantity': quantity,
        }
        if duplicates:
            changes['site_location'] = next((r.site_location for r in rows if r.site_location), '')
            stocks.filter(pk__in=[r.pk for r in duplicates]).delete()
            merged += len(duplicates)
        stocks.filter(pk=survivor.pk).update(**changes)
        assigned += 1
    return assigned, merged


def _backfill_movements(apps, alias, warehouses, model_name):
    """MovementGroup / InventoryMovement: set-based, one UPDATE per (type, project)."""
    Model = apps.get_model('warehouse', model_name)
    pending = Model.objects.using(alias).filter(warehouse_obj__isnull=True)
    updated = 0
    for warehouse_type, project_id in list(pending.values_list('warehouse', 'project_id').order_by().distinct()):
        # Movements carry no department: every OFFICE movement belongs to ``OFFICE``.
        target = warehouses.resolve(warehouse_type, project_id, None)
        if target is not None:
            updated += pending.filter(warehouse=warehouse_type, project_id=project_id).update(
                warehouse_obj_id=target.pk,
            )
    return updated


def _backfill_dispatches(apps, alias, warehouses):
    WarehouseDispatch = apps.get_model('warehouse', 'WarehouseDispatch')
    pending = WarehouseDispatch.objects.using(alias).filter(origin_warehouse__isnull=True)
    updated = 0
    # The origin project of a SITE dispatch comes from its vale, never from the destination.
    keys = list(pending.values_list('origin', 'movement_group__project_id').order_by().distinct())
    for origin, project_id in keys:
        target = warehouses.resolve(origin, project_id, None)
        if target is None:
            continue
        ids = pending.filter(origin=origin, movement_group__project_id=project_id).values_list('pk', flat=True)
        updated += WarehouseDispatch.objects.using(alias).filter(pk__in=list(ids)).update(
            origin_warehouse_id=target.pk,
        )
    return updated


def _backfill_imports(apps, alias, warehouses):
    InventoryImport = apps.get_model('warehouse', 'InventoryImport')
    pending = InventoryImport.objects.using(alias).filter(warehouse_obj__isnull=True)
    updated = 0
    for code in list(pending.values_list('warehouse', flat=True).order_by().distinct()):
        target = warehouses.resolve(code, None, None)
        if target is not None:
            updated += pending.filter(warehouse=code).update(warehouse_obj_id=target.pk)
    return updated


def _lock_tables(apps, connection):
    """
    PostgreSQL only: pods of the previous release keep serving while this runs. EXCLUSIVE mode
    lets them read but holds back their writes, so the checks below compare a stable picture.
    """
    if connection.vendor != 'postgresql':
        return
    tables = [
        apps.get_model('warehouse', name)._meta.db_table
        for name in ('InventoryStock', 'MovementGroup', 'InventoryMovement',
                     'WarehouseDispatch', 'InventoryImport')
    ]
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '15s'")
        cursor.execute(
            'LOCK TABLE {} IN EXCLUSIVE MODE'.format(', '.join(connection.ops.quote_name(t) for t in tables))
        )


def backfill_warehouses(apps, schema_editor=None):
    """Run the whole backfill in one transaction. Returns a summary of what changed."""
    alias = schema_editor.connection.alias if schema_editor else 'default'
    with transaction.atomic(using=alias):
        _lock_tables(apps, connections[alias])
        InventoryStock = apps.get_model('warehouse', 'InventoryStock')
        totals_before = _stock_totals(InventoryStock, alias)

        warehouses = _Warehouses(apps, alias)
        warehouses.central()  # always exists, even on an empty database

        stock_assigned, stock_merged = _backfill_stock(apps, alias, warehouses)
        summary = {
            'stock_assigned': stock_assigned,
            'stock_merged': stock_merged,
            'movement_groups': _backfill_movements(apps, alias, warehouses, 'MovementGroup'),
            'movements': _backfill_movements(apps, alias, warehouses, 'InventoryMovement'),
            'dispatches': _backfill_dispatches(apps, alias, warehouses),
            'imports': _backfill_imports(apps, alias, warehouses),
        }

        orphans = {}
        for model_name, field in (
            ('InventoryStock', 'warehouse'),
            ('MovementGroup', 'warehouse_obj'),
            ('InventoryMovement', 'warehouse_obj'),
            ('WarehouseDispatch', 'origin_warehouse'),
            ('InventoryImport', 'warehouse_obj'),
        ):
            Model = apps.get_model('warehouse', model_name)
            count = Model.objects.using(alias).filter(**{f'{field}__isnull': True}).count()
            if count:
                orphans[model_name] = count
        if orphans:
            raise BackfillError(f'Quedan filas sin almacén (valor de almacén desconocido): {orphans}')

        totals_after = _stock_totals(InventoryStock, alias)
        if totals_after != totals_before:
            changed = sorted(
                key for key in set(totals_before) | set(totals_after)
                if totals_before.get(key) != totals_after.get(key)
            )
            raise BackfillError(f'La cantidad por (ítem, tipo de almacén) cambió: {changed[:20]}')

    if any(summary.values()):
        logger.info('warehouse.backfill.done %s', summary)
    return summary


def forwards(apps, schema_editor):
    backfill_warehouses(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0015_warehouse_entity'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop, elidable=False),
    ]
