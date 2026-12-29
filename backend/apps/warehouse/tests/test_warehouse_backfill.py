"""
SYSPCC-043: the Warehouse entity (constraints) and the backfill of migration 0016.
"""
import datetime
import importlib
from decimal import Decimal

import pytest
from django.apps import apps as global_apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError, Sum

from apps.core.enums import AcquisitionTypeChoices
from apps.core.models import Department
from apps.rq.models import Request
from apps.warehouse.models import (
    Inventory, InventoryImport, InventoryMovement, InventoryStock, MovementGroup, Warehouse,
    WarehouseDispatch,
)

migration = importlib.import_module('apps.warehouse.migrations.0016_backfill_warehouses')


def run_backfill():
    return migration.backfill_warehouses(global_apps)


@pytest.fixture
def item(db):
    return Inventory.objects.create(product_code='BF-001', description='CASCO', unit='EA')


@pytest.fixture
def ops_like_request(db, project, user):
    return Request.objects.create(
        rq_number='RQ-2026-9001', flow='OPERATIONS', project=project, requested_by=user, status='VALIDATED',
        acquisition_type=AcquisitionTypeChoices.COMPRA_LOCAL, fecha_necesidad=datetime.date.today(),
    )


@pytest.fixture
def dept(db):
    return Department.objects.create(code='BFD', name='Depto de prueba')


def stock(item, quantity, warehouse_type='CENTRAL', project=None, department=None):
    return InventoryStock.objects.create(
        inventory=item, warehouse_type=warehouse_type, project=project, department=department,
        quantity=Decimal(str(quantity)),
    )


def total():
    return InventoryStock.objects.aggregate(t=Sum('quantity'))['t']


def make_group(user, number, warehouse, project=None):
    group = MovementGroup.objects.create(
        group_number=f'VI-{number}', movement_type='ENTRY', warehouse=warehouse,
        project=project, registered_by=user,
    )
    movement = InventoryMovement.objects.create(
        movement_number=f'MOV-{number}', movement_type='ENTRY', warehouse=warehouse, project=project,
        inventory=Inventory.objects.get_or_create(
            product_code='BF-MOV', defaults={'description': 'X', 'unit': 'EA'},
        )[0],
        quantity=Decimal('1'), group=group, registered_by=user,
    )
    return group, movement


@pytest.mark.django_db
class TestConstraints:
    def test_second_central_is_rejected(self, central_store):
        with pytest.raises(IntegrityError), transaction.atomic():
            Warehouse.objects.create(code='CENTRAL-2', name='Otro', kind='CENTRAL')

    def test_second_warehouse_for_a_project_is_rejected(self, project):
        Warehouse.objects.create(code='OBRA-A', name='A', kind='PROJECT', project=project)
        with pytest.raises(IntegrityError), transaction.atomic():
            Warehouse.objects.create(code='OBRA-B', name='B', kind='PROJECT', project=project)

    def test_kind_must_match_project_and_department(self, project, dept):
        for data in (
            {'kind': 'PROJECT'},
            {'kind': 'LEGACY', 'project': project},
            {'kind': 'LEGACY', 'department': dept},
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                Warehouse.objects.create(code='BAD', name='Bad', **data)

    def test_one_stock_row_per_item_and_warehouse(self, item, central_store):
        InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', warehouse=central_store)
        with pytest.raises(IntegrityError), transaction.atomic():
            InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', warehouse=central_store)

    def test_warehouse_protects_its_project(self, project):
        Warehouse.objects.create(code='OBRA-A', name='A', kind='PROJECT', project=project)
        with pytest.raises(ProtectedError):
            project.delete()

    def test_site_location_has_a_database_default(self, item):
        # A pod of the previous release inserts without naming the new column.
        with connection.cursor() as cursor:
            cursor.execute(
                'INSERT INTO inventory_stock (inventory_id, warehouse_type, quantity, last_updated) '
                'VALUES (%s, %s, %s, CURRENT_TIMESTAMP)', [item.pk, 'CENTRAL', 1],
            )
        assert InventoryStock.objects.get(inventory=item).site_location == ''


@pytest.mark.django_db
class TestStockMapping:
    def test_each_kind_of_row(self, item, project, dept):
        other = Inventory.objects.create(product_code='BF-002', description='GUANTE', unit='EA')
        third = Inventory.objects.create(product_code='BF-003', description='LENTE', unit='EA')
        central = stock(item, 5)
        central_with_project = stock(other, 3, project=project)
        site_legacy = stock(item, 2, 'SITE')
        site_project = stock(item, 4, 'SITE', project=project)
        office = stock(item, 1, 'OFFICE')
        office_dept = stock(third, 6, 'OFFICE', department=dept)

        run_backfill()

        def code_of(row):
            row.refresh_from_db()
            return row.warehouse.code

        assert code_of(central) == 'CENTRAL'
        assert code_of(central_with_project) == 'CENTRAL'
        assert central_with_project.project_id is None  # normalised to the pool key
        assert code_of(site_legacy) == 'SITE'
        assert site_legacy.warehouse.kind == 'LEGACY'
        assert code_of(site_project) == f'OBRA-{project.code}'
        assert site_project.warehouse.project_id == project.pk
        assert site_project.project_id == project.pk
        assert code_of(office) == 'OFFICE'
        assert code_of(office_dept) == f'OFFICE-{dept.code}'
        assert office_dept.warehouse.department_id == dept.pk
        assert total() == Decimal('21')

    def test_only_needed_warehouses_are_created(self, item):
        stock(item, 1)
        run_backfill()
        assert list(Warehouse.objects.values_list('code', flat=True)) == ['CENTRAL']

    def test_duplicated_pool_rows_are_merged_preserving_the_sum(self, item, project):
        first = stock(item, '1.250', project=project)
        stock(item, '2.100')
        stock(item, '0.200')
        assert total() == Decimal('3.550')

        summary = run_backfill()

        row = InventoryStock.objects.get(inventory=item)
        assert row.pk == first.pk
        assert (row.quantity, row.project_id, row.department_id) == (Decimal('3.550'), None, None)
        assert row.warehouse.code == 'CENTRAL'
        assert summary['stock_merged'] == 2

    def test_row_written_without_fk_is_merged_into_the_assigned_one(self, item, central_store):
        assigned = stock(item, 5)
        InventoryStock.objects.filter(pk=assigned.pk).update(warehouse=central_store)
        stock(item, 2)  # pod of the previous release
        run_backfill()
        row = InventoryStock.objects.get(inventory=item)
        assert (row.pk, row.quantity) == (assigned.pk, Decimal('7'))

    def test_is_idempotent(self, item, project, user):
        stock(item, 5)
        stock(item, 1)
        stock(item, 4, 'SITE', project=project)
        make_group(user, 1, 'CENTRAL')
        run_backfill()

        def snapshot():
            return (
                list(Warehouse.objects.values('id', 'code', 'updated_at')),
                list(InventoryStock.objects.order_by('id').values()),
                list(MovementGroup.objects.values('id', 'warehouse_obj_id')),
                list(InventoryMovement.objects.values('id', 'warehouse_obj_id')),
            )

        first = snapshot()
        assert not any(run_backfill().values())
        assert snapshot() == first


@pytest.mark.django_db
class TestDocumentMapping:
    def test_movements_dispatches_and_imports(self, project, user, ops_like_request):
        rows = {
            'central': make_group(user, 1, 'CENTRAL'),
            'central_project': make_group(user, 2, 'CENTRAL', project),
            'site_legacy': make_group(user, 3, 'SITE'),
            'site_project': make_group(user, 4, 'SITE', project),
            'office': make_group(user, 5, 'OFFICE'),
        }
        central_dispatch = WarehouseDispatch.objects.create(
            request=ops_like_request, dispatched_by=user, origin='CENTRAL', destination_project=project,
        )
        site_dispatch = WarehouseDispatch.objects.create(
            request=ops_like_request, dispatched_by=user, origin='SITE',
            movement_group=rows['site_project'][0],
        )
        imported = InventoryImport.objects.create(
            uploaded_by=user, warehouse='CENTRAL', file_name='x.xlsx', file_sha256='a' * 64,
        )

        run_backfill()

        expected = {
            'central': 'CENTRAL', 'central_project': 'CENTRAL', 'site_legacy': 'SITE',
            'site_project': f'OBRA-{project.code}', 'office': 'OFFICE',
        }
        for name, (group, movement) in rows.items():
            group.refresh_from_db()
            movement.refresh_from_db()
            assert group.warehouse_obj.code == expected[name], name
            assert movement.warehouse_obj.code == expected[name], name
        # Attribution of the movement is kept.
        assert rows['central_project'][1].project_id == project.pk

        central_dispatch.refresh_from_db()
        site_dispatch.refresh_from_db()
        imported.refresh_from_db()
        assert central_dispatch.origin_warehouse.code == 'CENTRAL'
        assert site_dispatch.origin_warehouse.code == f'OBRA-{project.code}'
        assert imported.warehouse_obj.code == 'CENTRAL'


@pytest.mark.django_db
class TestAbort:
    def test_unknown_warehouse_value_aborts_and_rolls_back(self, item, user):
        stock(item, 1)
        stock(item, 2)
        make_group(user, 1, 'BOGUS')
        with pytest.raises(migration.BackfillError):
            run_backfill()
        assert InventoryStock.objects.filter(inventory=item, warehouse__isnull=True).count() == 2

    def test_changed_quantity_aborts_and_rolls_back(self, item, monkeypatch):
        stock(item, 1)
        stock(item, 2)
        real = migration._backfill_stock

        def lossy(*args):
            result = real(*args)
            InventoryStock.objects.filter(inventory=item).update(quantity=1)
            return result

        monkeypatch.setattr(migration, '_backfill_stock', lossy)
        with pytest.raises(migration.BackfillError):
            run_backfill()
        assert InventoryStock.objects.filter(inventory=item).count() == 2
        assert total() == Decimal('3')


@pytest.mark.django_db(transaction=True)
def test_migration_applies_reverts_and_reapplies_over_real_data():
    """Run the real migrations with historical models, from the 0014 schema."""
    before = [('warehouse', '0014_guide_sequence_internal_guide')]

    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        executor = migrate(before)
        old = executor.loader.project_state(
            [n for n in latest if n[0] != 'warehouse'] + before,
        ).apps
        OldInventory = old.get_model('warehouse', 'Inventory')
        OldStock = old.get_model('warehouse', 'InventoryStock')
        old_project = old.get_model('core', 'Project').objects.create(code='P-MIG', name='Obra mig')
        old_item = OldInventory.objects.create(product_code='MIG-1', description='X', unit='EA')
        for kwargs in (
            {'warehouse_type': 'CENTRAL', 'quantity': 2},
            {'warehouse_type': 'CENTRAL', 'quantity': 3},
            {'warehouse_type': 'SITE', 'project': old_project, 'quantity': 4},
        ):
            OldStock.objects.create(inventory=old_item, **kwargs)

        for _ in range(2):  # apply, revert, apply again
            migrate(latest)
            assert sorted(
                InventoryStock.objects.values_list('warehouse__code', 'quantity')
            ) == [('CENTRAL', Decimal('5')), ('OBRA-P-MIG', Decimal('4'))]
            migrate(before)
    finally:
        migrate(latest)
