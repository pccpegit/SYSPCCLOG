"""
SYSPCC-043 (QA, Ola 1a): behaviour that must not change, and a safe deployment.

* deployment window: rows written "the old way" (no warehouse) after the migration;
* every write path points to the EXPECTED warehouse (codes written out by hand on purpose,
  never derived with the function under test);
* RQ end to end over the single Central selector;
* per-warehouse invariant stock == net of its movements;
* abort paths, and the 409 of a protected department.
"""
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Sum

from apps.core.enums import RoleChoices
from apps.rq.services.request_catalog import central_pool_available
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    adm_rq, logistics_supervisor as rq_logistics_supervisor, make_item as make_rq_item, ops_rq,
)
from apps.warehouse.models import (
    InventoryMovement, InventoryStock, MovementGroup, Warehouse, WarehouseDispatch, WarehouseReceipt,
)
from apps.warehouse.services import movements
from apps.warehouse.services.rq_fulfillment import deliver_request_items, reverse_delivery

from .conftest import client_for, grant_logistics
from .import_workbooks import D1, D3, entry_row, standard_workbook, summary_row
from .test_import_confirm import confirm, preview

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'
MOVEMENTS = API + 'movements/'


def pool(item):
    return central_pool_available([item.pk]).get(item.pk, Decimal('0'))


def rows_of(item):
    return sorted(
        InventoryStock.objects.filter(inventory=item)
        .values_list('warehouse__code', 'warehouse_type', 'project_id', 'quantity'),
        key=str,
    )


def codes(model, field='warehouse_obj__code'):
    return sorted(model.objects.values_list(field, flat=True), key=str)


def old_pod_group(user, item, quantity, number='9001', movement_type='ENTRY', warehouse='CENTRAL'):
    """A vale and its line as the previous release writes them: no warehouse foreign key."""
    group = MovementGroup.objects.create(
        group_number=f'OLD-{number}', movement_type=movement_type, warehouse=warehouse, registered_by=user,
    )
    InventoryMovement.objects.create(
        movement_number=f'OLD-{number}-01', movement_type=movement_type, inventory=item,
        quantity=quantity, warehouse=warehouse, group=group, registered_by=user,
    )
    return group


def move(kind, item, quantity, warehouse, project, user):
    project_id = project.pk if project else None
    if kind == 'entry':
        movements.register_entry(item, quantity, warehouse, project_id, 'PURCHASE', '', '', '', user)
    elif kind == 'exit':
        movements.register_exit(item, quantity, warehouse, project_id, 'ADJUSTMENT', 'x', None, None, '', user)
    else:
        movements.register_adjustment(item, quantity, warehouse, project_id, '', user)


# ──────────────────────────── deployment window ────────────────────────────

class TestDeploymentWindow:
    """Migration 0016 already ran (Central exists); pods of the previous release keep writing."""

    @pytest.fixture
    def window(self, make_item, central_warehouse, central_store):
        item = make_item(stock=20)                       # stock row without FK
        old_pod_group(central_warehouse, item, 20)        # vale without FK
        assert InventoryStock.objects.get().warehouse_id is None
        return item

    def test_reads_see_the_old_rows(self, window, central_warehouse):
        assert pool(window) == 20
        body = client_for(central_warehouse).get(
            API + 'inventory/check-stock/', {'descriptions': window.description},
        ).json()
        assert body[0]['stock_central'] == 20

    def test_an_exit_discounts_the_old_row_and_adopts_it(self, window, central_warehouse):
        move('exit', window, 8, 'CENTRAL', None, central_warehouse)

        assert rows_of(window) == [('CENTRAL', 'CENTRAL', None, Decimal('12'))]
        assert pool(window) == 12

    def test_an_exit_over_the_available_stock_is_still_refused(self, window, central_warehouse):
        with pytest.raises(ValueError):
            move('exit', window, 21, 'CENTRAL', None, central_warehouse)
        assert pool(window) == 20

    def test_sync_links_stock_vales_and_movements_and_a_second_run_changes_nothing(
        self, window, capsys,
    ):
        call_command('sync_warehouse_fk')

        out = capsys.readouterr().out
        assert 'stock_assigned=1' in out and 'movement_groups=1' in out and 'movements=1' in out
        assert codes(InventoryStock, 'warehouse__code') == ['CENTRAL']
        assert codes(MovementGroup) == ['CENTRAL'] and codes(InventoryMovement) == ['CENTRAL']

        def snapshot():
            return (
                list(InventoryStock.objects.order_by('pk').values()),
                list(MovementGroup.objects.order_by('pk').values()),
                list(InventoryMovement.objects.order_by('pk').values()),
                list(Warehouse.objects.order_by('pk').values()),
            )

        before = snapshot()
        call_command('sync_warehouse_fk')
        assert 'nada que sincronizar' in capsys.readouterr().out
        assert snapshot() == before

    def test_sync_after_the_new_code_already_wrote_keeps_the_figures(self, window, central_warehouse):
        move('entry', window, 5, 'CENTRAL', None, central_warehouse)
        old_pod_group(central_warehouse, window, 1, number='9002')

        call_command('sync_warehouse_fk')

        assert rows_of(window) == [('CENTRAL', 'CENTRAL', None, Decimal('25'))]
        assert not MovementGroup.objects.filter(warehouse_obj__isnull=True).exists()

    def test_the_rq_delivery_discounts_a_row_written_by_an_old_pod(
        self, window, central_warehouse, ops_rq,
    ):
        ops_rq.status = 'IN_STOCK'
        ops_rq.save(update_fields=['status'])
        line = make_rq_item(ops_rq, 1, quantity=6, inventory_item=window, confirmed=True)

        deliver_request_items(ops_rq.pk, central_warehouse, [{'request_item_id': line.pk, 'quantity': Decimal('6')}])

        assert rows_of(window) == [('CENTRAL', 'CENTRAL', None, Decimal('14'))]

    def test_sync_reports_bad_data_and_writes_nothing(self, window, central_warehouse):
        old_pod_group(central_warehouse, window, 1, number='9003', warehouse='BODEGA')

        with pytest.raises(CommandError, match='sin almacén'):
            call_command('sync_warehouse_fk')

        assert InventoryStock.objects.get().warehouse_id is None
        assert not MovementGroup.objects.filter(warehouse_obj__isnull=False).exists()


# ──────────────────────────── write paths, expected warehouse ────────────────────────────

class TestExpectedWarehousePerWritePath:
    @pytest.fixture(autouse=True)
    def _stores(self, make_stores, central_warehouse, project):
        make_stores(project)
        grant_logistics(central_warehouse)

    @pytest.mark.parametrize('warehouse, with_project, code', [
        ('CENTRAL', False, 'CENTRAL'),
        ('CENTRAL', True, 'CENTRAL'),
        ('SITE', True, 'OBRA-{p}'),
        ('SITE', False, 'SITE'),
        ('OFFICE', False, 'OFFICE'),
        ('OFFICE', True, 'OFFICE'),
    ])
    def test_single_entry_exit_and_adjustment(
        self, make_item, central_warehouse, project, warehouse, with_project, code,
    ):
        item = make_item()
        expected = code.format(p=project.code)
        owner = project if with_project else None

        move('entry', item, 10, warehouse, owner, central_warehouse)
        move('exit', item, 3, warehouse, owner, central_warehouse)
        move('adjustment', item, 1, warehouse, owner, central_warehouse)

        assert codes(InventoryMovement) == [expected] * 3
        assert codes(MovementGroup) == [expected] * 2
        stock = InventoryStock.objects.get(inventory=item)
        assert (stock.warehouse.code, stock.warehouse_type, stock.quantity) == (expected, warehouse, 8)
        assert set(InventoryMovement.objects.values_list('warehouse', flat=True)) == {warehouse}

    # SYSPCC-045: the legacy code SITE means the only project warehouse, and forces its project.
    @pytest.mark.parametrize('warehouse, code', [('CENTRAL', 'CENTRAL'), ('SITE', 'OBRA-{p}')])
    def test_batch_entry_and_exit_by_api(self, make_item, central_warehouse, warehouse, code, project):
        code = code.format(p=project.code)
        owner = project.pk if warehouse == 'SITE' else None
        first, second = make_item(), make_item('EPP000002', 'LENTE')
        client = client_for(central_warehouse)
        lines = [{'inventory': first.pk, 'quantity': 5}, {'inventory': second.pk, 'quantity': 7}]

        entry = client.post(MOVEMENTS + 'batch-entry/', {
            'warehouse': warehouse, 'source_type': 'PURCHASE', 'items': lines,
        }, format='json')
        out = client.post(MOVEMENTS + 'batch-exit/', {
            'warehouse': warehouse, 'destination_type': 'ADJUSTMENT', 'destination_detail': 'x',
            'items': [{'inventory': first.pk, 'quantity': 2}],
        }, format='json')

        assert (entry.status_code, out.status_code) == (201, 201), (entry.content, out.content)
        assert codes(MovementGroup) == [code, code]
        assert codes(InventoryMovement) == [code] * 3
        assert rows_of(first) == [(code, warehouse, owner, Decimal('3'))]
        assert rows_of(second) == [(code, warehouse, owner, Decimal('7'))]

    def test_partial_deliveries_and_their_reversal(self, make_item, central_warehouse, ops_rq):
        item = make_item()
        move('entry', item, 10, 'CENTRAL', None, central_warehouse)
        ops_rq.status = 'IN_STOCK'
        ops_rq.save(update_fields=['status'])
        line = make_rq_item(ops_rq, 1, quantity=9, inventory_item=item, confirmed=True)

        for quantity in ('4', '3'):
            deliver_request_items(
                ops_rq.pk, central_warehouse, [{'request_item_id': line.pk, 'quantity': Decimal(quantity)}],
            )
        assert pool(item) == 3
        first = WarehouseDispatch.objects.order_by('pk').first()
        reverse_delivery(ops_rq.pk, first.pk, central_warehouse, reason='error de digitación')

        assert pool(item) == 7
        assert codes(WarehouseDispatch, 'origin_warehouse__code') == ['CENTRAL'] * 3
        assert set(codes(InventoryMovement)) == {'CENTRAL'} and set(codes(MovementGroup)) == {'CENTRAL'}
        assert rows_of(item) == [('CENTRAL', 'CENTRAL', None, Decimal('7'))]

    def test_purchase_reception_by_the_engine(self, make_item, rq_logistics_supervisor, adm_rq):
        item = make_item()
        make_rq_item(adm_rq, 1, quantity=3, inventory_item=item, confirmed=True)
        adm_rq.status = 'PO_GENERATED'
        adm_rq.save(update_fields=['status'])

        WorkflowEngine(adm_rq, rq_logistics_supervisor, RoleChoices.LOGISTICS_SUPERVISOR).execute(
            'RECEIVED', comments='recepción',
        )

        assert WarehouseReceipt.objects.count() == 1
        assert codes(MovementGroup) == ['CENTRAL'] and codes(InventoryMovement) == ['CENTRAL']
        assert rows_of(item) == [('CENTRAL', 'CENTRAL', None, Decimal('3'))]

    def test_reimport_of_an_updated_workbook_reuses_the_rows(self, central_warehouse):
        confirm(preview(standard_workbook(), central_warehouse), central_warehouse)
        first_rows = set(InventoryStock.objects.values_list('pk', flat=True))
        updated = standard_workbook(
            entries=[
                entry_row('EPP000001', 10, D1, po='PO-77', guide='GR-1'),
                entry_row('EPP000002', 5, D1, po='PO-77', guide='GR-1'),
                entry_row('EPP000001', 4, D3, po='PO-90', guide='GR-9'),
            ],
            summary=[
                summary_row('EPP000001', 'GUANTE DE CUERO T: L', entries=14, exits=5, stock=9),
                summary_row('EPP000002', 'CASCO BLANCO', entries=5, exits=1, stock=4),
                summary_row('EPP000003', 'LENTE CLARO', entries=0, exits=0, stock=0),
            ],
        )

        second = preview(updated, central_warehouse)
        assert second.warehouse_obj.code == 'CENTRAL'
        confirm(second, central_warehouse)

        assert set(InventoryStock.objects.values_list('pk', flat=True)) == first_rows   # no duplicates
        assert InventoryStock.objects.get(inventory__product_code='EPP000001').quantity == 9
        assert set(codes(InventoryStock, 'warehouse__code')) == {'CENTRAL'}
        assert set(codes(InventoryMovement)) == {'CENTRAL'} and set(codes(MovementGroup)) == {'CENTRAL'}


# ──────────────────────────── RQ end to end ────────────────────────────

class TestRqEndToEnd:
    @pytest.fixture
    def scenario(self, make_item, central_warehouse, ops_rq, project, department, make_stores):
        """4 units in the Central; 100 on a site and 50 in an office that must never count."""
        make_stores(project)
        grant_logistics(central_warehouse)
        item = make_item()
        move('entry', item, 4, 'CENTRAL', None, central_warehouse)
        move('entry', item, 100, 'SITE', project, central_warehouse)
        move('entry', item, 50, 'OFFICE', None, central_warehouse)
        InventoryStock.objects.create(inventory=item, warehouse_type='SITE', quantity=30)      # old pod
        line = make_rq_item(ops_rq, 1, quantity=10, inventory_item=item, confirmed=True)
        return item, ops_rq, line

    def availability(self, user, rq):
        response = client_for(user).get(f'/api/v1/requests/{rq.pk}/stock-availability/')
        assert response.status_code == 200, response.data
        return response.data['items'][0]

    def test_stock_outside_the_central_is_not_available(self, scenario, logistics_coordinator):
        _, rq, _ = scenario

        row = self.availability(logistics_coordinator, rq)

        assert Decimal(row['available_central']) == 4
        assert row['coverage'] == 'PARTIAL' and Decimal(row['shortfall']) == 6

    def test_purchase_to_master(
        self, scenario, logistics_coordinator, central_warehouse, make_item, rq_logistics_supervisor, adm_rq,
    ):
        item, rq, line = scenario

        # 1. purchase received by the engine (ADMINISTRATIVE RQ of the same product)
        make_rq_item(adm_rq, 1, quantity=6, inventory_item=item, confirmed=True)
        adm_rq.status = 'PO_GENERATED'
        adm_rq.save(update_fields=['status'])
        WorkflowEngine(adm_rq, rq_logistics_supervisor, RoleChoices.LOGISTICS_SUPERVISOR).execute(
            'RECEIVED', comments='recepción',
        )
        assert pool(item) == 10

        # 2. availability: 10 in the Central, 6 of them committed to the purchasing RQ
        row = self.availability(logistics_coordinator, rq)
        assert (Decimal(row['available_central']), Decimal(row['available_net'])) == (10, 4)

        # 3. picking
        rq.status = 'IN_STOCK'
        rq.save(update_fields=['status'])
        keeper = client_for(central_warehouse)
        url = f'{API}pending-requests/{rq.pk}/'
        picking = keeper.get(url + 'picking/')
        assert picking.status_code == 200, picking.content
        picked = picking.json()['items'][0]
        assert Decimal(str(picked['available_central'])) == 10

        # 4. delivery by API
        delivered = keeper.post(url + 'deliver/', {
            'lines': [{'request_item_id': line.pk, 'quantity': '7'}],
        }, format='json')
        assert delivered.status_code == 201, delivered.content

        # 5. the Central drops by exactly 7, nothing else moves
        assert pool(item) == 3
        others = dict(
            InventoryStock.objects.filter(inventory=item).exclude(warehouse__code='CENTRAL')
            .values_list('warehouse_type').annotate(t=Sum('quantity')).order_by()
        )
        assert others == {'SITE': 130, 'OFFICE': 50}

        # 6. Master reflects it
        master = client_for(logistics_coordinator).get('/api/v1/request-master/', {'search': rq.rq_number})
        assert master.status_code == 200, master.content
        master_row = next(r for r in master.json()['results'] if r['id'] == line.pk)
        assert Decimal(str(master_row['central_stock'])) == 3
        assert master_row['central_stock_is_live'] is True
        assert Decimal(str(master_row['quantity_attended'])) == 7

    def test_the_automatic_dispatch_never_takes_site_or_office_stock(
        self, make_item, central_warehouse, rq_logistics_supervisor, adm_rq, project, make_stores,
    ):
        make_stores(project)
        grant_logistics(central_warehouse)
        item = make_item()
        move('entry', item, 100, 'SITE', project, central_warehouse)
        move('entry', item, 2, 'CENTRAL', None, central_warehouse)
        make_rq_item(adm_rq, 1, quantity=9, inventory_item=item, confirmed=True)
        adm_rq.status = 'QUALITY_APPROVED'
        adm_rq.save(update_fields=['status'])

        WorkflowEngine(adm_rq, rq_logistics_supervisor, RoleChoices.LOGISTICS_SUPERVISOR).execute(
            'DISPATCHED', comments='despacho',
        )

        assert pool(item) == 0
        assert InventoryStock.objects.get(inventory=item, warehouse__code=f'OBRA-{project.code}').quantity == 100
        assert WarehouseDispatch.objects.get().items.get().quantity_dispatched == 2


# ──────────────────────────── invariant ────────────────────────────

def test_stock_equals_the_net_of_the_movements_in_every_warehouse(
    make_item, central_warehouse, project, ops_rq, make_stores,
):
    make_stores(project)
    grant_logistics(central_warehouse)
    items = [make_item(), make_item('EPP000002', 'LENTE')]
    steps = [
        ('entry', 0, '20', 'CENTRAL', None), ('entry', 1, '8.500', 'CENTRAL', project),
        ('entry', 0, '6', 'SITE', project), ('entry', 1, '4', 'SITE', None),
        ('entry', 0, '3', 'OFFICE', None), ('exit', 0, '5', 'CENTRAL', None),
        ('exit', 0, '2', 'SITE', project), ('adjustment', 1, '-1.500', 'CENTRAL', None),
        ('adjustment', 1, '2', 'SITE', None), ('exit', 1, '1', 'CENTRAL', project),
        ('entry', 0, '1', 'SITE', project), ('exit', 0, '3', 'OFFICE', None),
    ]
    for kind, index, quantity, warehouse, owner in steps:
        move(kind, items[index], Decimal(quantity), warehouse, owner, central_warehouse)
    ops_rq.status = 'IN_STOCK'
    ops_rq.save(update_fields=['status'])
    line = make_rq_item(ops_rq, 1, quantity=7, inventory_item=items[0], confirmed=True)
    deliver_request_items(ops_rq.pk, central_warehouse, [{'request_item_id': line.pk, 'quantity': Decimal('7')}])
    reverse_delivery(ops_rq.pk, WarehouseDispatch.objects.get().pk, central_warehouse, reason='prueba')
    deliver_request_items(ops_rq.pk, central_warehouse, [{'request_item_id': line.pk, 'quantity': Decimal('4')}])

    net: dict = {}
    for movement in InventoryMovement.objects.select_related('warehouse_obj'):
        # An adjustment stores abs(quantity); its direction is in destination_type.
        out = movement.movement_type == 'EXIT' or (
            movement.movement_type == 'ADJUSTMENT' and movement.destination_type == 'ADJUSTMENT'
        )
        key = (movement.inventory_id, movement.warehouse_obj.code)
        net[key] = net.get(key, Decimal('0')) + (-movement.quantity if out else movement.quantity)
    stock = {
        (s.inventory_id, s.warehouse.code): s.quantity
        for s in InventoryStock.objects.select_related('warehouse')
    }

    assert stock == net
    assert stock[(items[0].pk, 'CENTRAL')] == 11 and stock[(items[1].pk, 'CENTRAL')] == 6
    assert InventoryStock.objects.count() == len(stock)     # one row per (item, warehouse)


# ──────────────────────────── backfill through the real migration ────────────────────────────

@pytest.mark.django_db(transaction=True)
def test_a_failing_migration_stays_unapplied_and_leaves_the_data_untouched():
    before = [('warehouse', '0015_warehouse_entity')]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()

    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)

    def applied():
        return ('warehouse', '0016_backfill_warehouses') in MigrationRecorder(connection).applied_migrations()

    try:
        migrate(before)
        from apps.core.models import User
        from apps.warehouse.models import Inventory

        user = User.objects.create_user(username='mig', email='mig@test.com', password='TestPass2026!')
        # Rows written with the models of THAT schema: today's have columns added later.
        old_apps = MigrationExecutor(connection).loader.project_state(before).apps
        old_item = old_apps.get_model('warehouse', 'Inventory').objects.create(
            product_code='MIG-ERR', description='X', unit='EA',
        )
        for quantity in (2, 3):
            old_apps.get_model('warehouse', 'InventoryStock').objects.create(
                inventory=old_item, warehouse_type='CENTRAL', quantity=quantity,
            )
        item = Inventory(pk=old_item.pk)
        old_pod_group(user, item, 1, warehouse='BODEGA')
        warehouses_before = list(Warehouse.objects.values_list('code', flat=True))

        with pytest.raises(Exception, match='sin almacén'):
            migrate(latest)

        assert not applied()
        assert sorted(InventoryStock.objects.values_list('warehouse', 'quantity')) == [(None, 2), (None, 3)]
        assert list(Warehouse.objects.values_list('code', flat=True)) == warehouses_before

        MovementGroup.objects.update(warehouse='CENTRAL')
        InventoryMovement.objects.update(warehouse='CENTRAL')
        migrate(latest)
        assert applied()
        assert list(InventoryStock.objects.values_list('warehouse__code', 'quantity')) == [('CENTRAL', 5)]
    finally:
        InventoryMovement.objects.all().delete()
        MovementGroup.objects.all().delete()
        migrate(latest)


# ──────────────────────────── protected department ────────────────────────────

class TestProtectedDepartment:
    def url(self, department):
        return f'/api/v1/departments/{department.pk}/'

    def test_the_409_is_in_spanish_and_leaks_no_internals(self, superuser, department):
        Warehouse.objects.create(code='OFFICE-X', name='Oficina X', kind='OFFICE', department=department)

        response = client_for(superuser).delete(self.url(department))

        assert response.status_code == 409
        assert response.json() == {
            'error': True, 'status_code': 409, 'code': 'RESOURCE_IN_USE',
            'detail': 'No se puede eliminar el departamento porque tiene un almacén u otros registros '
                      'asociados. Desactívelo en su lugar.',
        }
        assert Warehouse.objects.filter(code='OFFICE-X').exists()

    def test_anonymous_gets_401_and_a_plain_user_403(self, api_client, auth_client, department):
        Warehouse.objects.create(code='OFFICE-X', name='Oficina X', kind='OFFICE', department=department)

        assert api_client.delete(self.url(department)).status_code == 401
        assert auth_client.delete(self.url(department)).status_code == 403
