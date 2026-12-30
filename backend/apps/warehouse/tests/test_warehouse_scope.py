"""
SYSPCC-043 (Ola 1a) — every write path fills the warehouse foreign key and keeps the legacy
mirror coherent; the Central pool selector counts what the old hand-written filters counted;
legacy rows (NULL foreign key, written by pods of the previous release) are adopted.
"""
from decimal import Decimal

import pytest
from django.contrib import admin
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import Department, Project
from apps.rq.services.request_catalog import central_pool_available, search_catalog
from apps.rq.services.stock_diagnostics import central_scoped_stock
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    adm_rq,
    logistics_supervisor as rq_logistics_supervisor,
    make_item as make_rq_item,
)
from apps.warehouse.admin import InventoryStockForm
from apps.warehouse.models.inventory import MAX_STOCK_QUANTITY
from apps.warehouse.models import (
    Inventory, InventoryImport, InventoryMovement, InventoryStock, MovementGroup, Warehouse,
    WarehouseDispatch,
)
from apps.warehouse.services import movements
from apps.warehouse.services.rq_fulfillment import reverse_delivery
from apps.warehouse.services.scope import (
    get_central_warehouse, get_or_create_stock, legacy_stock_key, resolve_legacy_warehouse,
)

from .conftest import client_for, grant_logistics
from .import_workbooks import standard_workbook
from .test_import_confirm import confirm, preview

pytestmark = pytest.mark.django_db

MOVEMENTS = '/api/v1/warehouse/movements/'


def _expected_code(warehouse_type, project):
    if warehouse_type == 'SITE' and project is not None:
        return f'OBRA-{project.code}'
    return warehouse_type


def assert_everything_linked():
    """No row without warehouse, and every legacy column mirrors its warehouse."""
    for stock in InventoryStock.objects.select_related('warehouse'):
        assert stock.warehouse is not None, stock
        key = legacy_stock_key(stock.warehouse)
        assert {name: getattr(stock, name) for name in key} == key, stock
    # Expected codes are written out here, not asked to the resolver under test (which would
    # also create the warehouse it is asked about).
    for model in (MovementGroup, InventoryMovement):
        for row in model.objects.select_related('warehouse_obj', 'project'):
            assert row.warehouse_obj is not None, row
            assert row.warehouse_obj.code == _expected_code(row.warehouse, row.project), row
    for dispatch in WarehouseDispatch.objects.select_related('origin_warehouse'):
        assert dispatch.origin_warehouse is not None, dispatch
        assert dispatch.origin_warehouse.code == _expected_code(dispatch.origin, None), dispatch
    for imp in InventoryImport.objects.all():
        assert imp.warehouse_obj.code == imp.warehouse


def central_row(item):
    return InventoryStock.objects.get(inventory=item, warehouse=get_central_warehouse())


# ──────────────────────────── resolution ────────────────────────────

class TestResolveLegacyWarehouse:
    def test_codes_of_every_legacy_key(self, project, department):
        assert resolve_legacy_warehouse('CENTRAL', project).code == 'CENTRAL'
        assert resolve_legacy_warehouse('SITE', project.pk).code == f'OBRA-{project.code}'
        assert resolve_legacy_warehouse('SITE').code == 'SITE'
        assert resolve_legacy_warehouse('SITE', 999999).code == 'SITE'
        assert resolve_legacy_warehouse('OFFICE').code == 'OFFICE'
        assert resolve_legacy_warehouse('OFFICE', department=department).code == f'OFFICE-{department.code}'

    def test_it_is_idempotent(self, project):
        first = resolve_legacy_warehouse('SITE', project)
        assert resolve_legacy_warehouse('SITE', project.pk) == first
        assert Warehouse.objects.filter(project=project).count() == 1

    def test_unknown_type_is_refused(self):
        with pytest.raises(ValueError):
            resolve_legacy_warehouse('BODEGA')

    def test_matches_the_warehouses_of_the_backfill(self, make_item, project, department):
        item = make_item()
        for warehouse_type, extra in (
            ('CENTRAL', {}), ('SITE', {}), ('SITE', {'project': project}),
            ('OFFICE', {}), ('OFFICE', {'department': department}),
        ):
            InventoryStock.objects.create(inventory=item, warehouse_type=warehouse_type, quantity=1, **extra)
        call_command('sync_warehouse_fk')
        fields = ('code', 'name', 'kind', 'project_id', 'department_id')
        backfilled = list(Warehouse.objects.order_by('code').values_list(*fields))

        InventoryStock.objects.all().delete()
        Warehouse.objects.all().delete()
        for args in (('CENTRAL',), ('SITE',), ('SITE', project), ('OFFICE',), ('OFFICE', None, department)):
            resolve_legacy_warehouse(*args)

        assert list(Warehouse.objects.order_by('code').values_list(*fields)) == backfilled


# ──────────────────────────── write paths ────────────────────────────

class TestEveryWritePathFillsTheWarehouse:
    @pytest.mark.parametrize('warehouse, with_project', [
        ('CENTRAL', False), ('CENTRAL', True), ('SITE', True), ('SITE', False), ('OFFICE', True),
    ])
    def test_entry_exit_and_adjustment(
        self, make_item, central_warehouse, project, warehouse, with_project, make_stores,
    ):
        make_stores(project)
        grant_logistics(central_warehouse)
        item = make_item()
        project_id = project.pk if with_project else None

        movements.register_entry(item, 10, warehouse, project_id, 'PURCHASE', '', '', '', central_warehouse)
        movements.register_exit(item, 3, warehouse, project_id, 'ADJUSTMENT', 'x', None, None, '', central_warehouse)
        movements.register_adjustment(item, -2, warehouse, project_id, '', central_warehouse)

        stock = InventoryStock.objects.get(inventory=item)
        assert stock.quantity == 5
        # The movement keeps its project attribution; Central and OFFICE stock never carry it.
        assert set(InventoryMovement.objects.values_list('project_id', flat=True)) == {project_id}
        assert_everything_linked()

    def test_api_contract_is_unchanged(self, make_item, logistics_chief, make_stores):
        make_stores()
        item = make_item()
        client = client_for(logistics_chief)      # the historical SITE store is Logistics' only
        body = {'warehouse': 'SITE', 'source_type': 'PURCHASE', 'items': [{'inventory': item.pk, 'quantity': 4}]}

        response = client.post(MOVEMENTS + 'batch-entry/', body, format='json')

        assert response.status_code == 201, response.content
        assert InventoryMovement.objects.get().warehouse == 'SITE'
        assert_everything_linked()

    def test_epp_delivery(self, make_item, make_personal, central_warehouse):
        item = make_item(stock=10)
        response = client_for(central_warehouse).post(
            MOVEMENTS + 'epp-delivery/',
            {
                'movement_date': timezone.localdate().isoformat(),
                'recipient': {'personal': make_personal().pk},
                'items': [{'inventory': item.pk, 'quantity': 1}],
            },
            format='json',
        )

        assert response.status_code == 201, response.content
        assert central_row(item).quantity == 9
        assert_everything_linked()

    def test_rq_purchase_dispatch_and_reversal(
        self, make_item, central_warehouse, rq_logistics_supervisor, adm_rq,
    ):
        item = make_item()
        make_rq_item(adm_rq, 1, quantity=3, inventory_item=item, confirmed=True)

        def execute(from_status, action):
            adm_rq.status = from_status
            adm_rq.save(update_fields=['status'])
            WorkflowEngine(adm_rq, rq_logistics_supervisor, RoleChoices.LOGISTICS_SUPERVISOR).execute(
                action, comments='prueba',
            )

        execute('PO_GENERATED', 'RECEIVED')            # purchase reception into the Central
        assert central_row(item).quantity == 3
        execute('QUALITY_APPROVED', 'DISPATCHED')      # automatic dispatch
        assert central_row(item).quantity == 0
        dispatch = WarehouseDispatch.objects.get()

        adm_rq.status = 'QUALITY_APPROVED'
        adm_rq.save(update_fields=['status'])
        reverse_delivery(adm_rq.pk, dispatch.pk, central_warehouse, reason='error de prueba')

        assert central_row(item).quantity == 3
        assert WarehouseDispatch.objects.count() == 2 and InventoryMovement.objects.count() == 3
        assert_everything_linked()

    def test_workbook_import(self, central_warehouse):
        imp = preview(standard_workbook(), central_warehouse)
        assert imp.warehouse_obj == get_central_warehouse()

        confirm(imp, central_warehouse)

        assert InventoryMovement.objects.exists() and InventoryStock.objects.exists()
        assert_everything_linked()

    @pytest.mark.parametrize('command', ['seed_demo', 'seed_demo_extra'])
    def test_seeds(self, command, settings):
        settings.DEBUG = True   # the demo seeders refuse to run otherwise
        call_command('seed_demo')
        if command != 'seed_demo':
            call_command(command)

        assert InventoryStock.objects.exists()
        assert_everything_linked()

    def test_screenshot_seed(self, settings):
        settings.DEBUG = True
        call_command('seed_demo')
        call_command('seed_screenshots')

        assert_everything_linked()

    def test_demo_clear_removes_demo_warehouses_with_history(self, settings, logistics_chief):
        settings.DEBUG = True
        call_command('seed_demo')
        demo_project = Warehouse.objects.filter(kind='PROJECT').first().project
        own = Inventory.objects.create(product_code='PROPIO-1', description='No demo', unit='EA')
        movements.register_entry(own, 2, 'SITE', demo_project.pk, 'PURCHASE', '', '', '', logistics_chief)

        demo_ids = list(Warehouse.objects.filter(kind='PROJECT').values_list('pk', flat=True))

        call_command('seed_demo', clear=True)

        assert_everything_linked()
        assert not Warehouse.objects.filter(pk__in=demo_ids).exists()
        # History of a non-demo item survives, in the historical site store.
        assert InventoryMovement.objects.get(inventory=own).warehouse_obj.code == 'SITE'

# ──────────────────────────── legacy rows ────────────────────────────

class TestAdoptionOfLegacyRows:
    """A row written by a pod of the previous release: legacy key, no warehouse."""

    def test_entry_adopts_instead_of_creating_a_second_row(self, make_item, central_warehouse):
        item = make_item(stock=5)

        movements.register_entry(item, 2, 'CENTRAL', None, 'PURCHASE', '', '', '', central_warehouse)

        row = InventoryStock.objects.get(inventory=item)
        assert (row.quantity, row.warehouse) == (7, get_central_warehouse())

    def test_exit_adds_up_the_legacy_row_and_the_new_one(self, make_item, central_warehouse):
        item = make_item()
        InventoryStock.objects.create(
            inventory=item, warehouse_type='CENTRAL', warehouse=get_central_warehouse(), quantity=4,
        )
        InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', quantity=3)
        assert central_pool_available([item.pk]) == {item.pk: Decimal('7')}

        movements.register_exit(item, 6, 'CENTRAL', None, 'ADJUSTMENT', 'x', None, None, '', central_warehouse)

        assert central_row(item).quantity == 1
        assert InventoryStock.objects.filter(inventory=item).count() == 1

    def test_central_row_of_a_project_still_outside_the_pool_keeps_being_used(
        self, make_item, central_warehouse, project,
    ):
        item = make_item()
        legacy = InventoryStock.objects.create(
            inventory=item, warehouse_type='CENTRAL', project=project, quantity=8,
        )

        movements.register_exit(item, 2, 'CENTRAL', project.pk, 'ADJUSTMENT', 'x', None, None, '', central_warehouse)

        legacy.refresh_from_db()
        assert (legacy.quantity, InventoryStock.objects.count()) == (6, 1)
        call_command('sync_warehouse_fk')
        assert central_row(item).quantity == 6
        assert_everything_linked()

    def test_site_row_is_adopted_by_the_project_warehouse(self, make_item, central_warehouse, project):
        item = make_item()
        legacy = InventoryStock.objects.create(
            inventory=item, warehouse_type='SITE', project=project, quantity=8,
        )

        row, created = get_or_create_stock(item, resolve_legacy_warehouse('SITE', project))

        assert (row.pk, created) == (legacy.pk, False)
        assert_everything_linked()

    def test_import_confirm_adopts_legacy_rows(self, make_item, central_warehouse):
        item = make_item('EPP000001', 'GUANTE DE CUERO T: L', stock=100)

        confirm(preview(standard_workbook(), central_warehouse), central_warehouse)

        assert InventoryStock.objects.filter(inventory=item).count() == 1
        assert central_row(item).quantity == 105    # +10 entries, -5 exits
        assert_everything_linked()


# ──────────────────────────── the selector ────────────────────────────

class TestCentralPoolSelector:
    """Same figure as the old `(CENTRAL, project NULL, department NULL)` filter, at every reader."""

    @pytest.fixture
    def mixed_stock(self, make_item, project, department):
        item = make_item('EPP000009', 'ARNES DE PRUEBA')
        central = get_central_warehouse()
        InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', warehouse=central, quantity=4)
        for extra in ({'project': project}, {'department': department}):
            InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', quantity=100, **extra)
        InventoryStock.objects.create(inventory=item, warehouse_type='SITE', project=project, quantity=200)
        InventoryStock.objects.create(inventory=item, warehouse_type='SITE', quantity=300)
        return item

    @pytest.mark.parametrize('linked', [True, False], ids=['with-warehouse', 'legacy-row'])
    def test_every_reader(self, mixed_stock, logistics_chief, project, linked, make_stores):
        make_stores(project)
        if not linked:
            InventoryStock.objects.filter(warehouse__isnull=False).update(warehouse=None)

        assert central_pool_available([mixed_stock.pk]) == {mixed_stock.pk: Decimal('4')}
        assert search_catalog('ARNES').get().available == 4
        assert {row['pool_quantity'] for row in central_scoped_stock()['rows']} == {Decimal('4')}
        body = client_for(logistics_chief).get(       # only Logistics sees both figures
            '/api/v1/warehouse/inventory/check-stock/',
            {'descriptions': 'ARNES', 'project_id': project.pk},
        ).json()
        assert (body[0]['stock_central'], body[0]['stock_obra'], body[0]['has_stock']) == (4, 200, True)


# ──────────────────────────── sync command ────────────────────────────

class TestSyncWarehouseFk:
    def test_links_legacy_rows_and_is_idempotent(self, make_item, central_warehouse, capsys):
        item = make_item(stock=5)
        InventoryMovement.objects.create(
            movement_number='ENT-2026-9999', movement_type='ENTRY', inventory=item, quantity=5,
            warehouse='CENTRAL', registered_by=central_warehouse,
        )

        call_command('sync_warehouse_fk')
        assert 'stock_assigned=1' in capsys.readouterr().out
        assert_everything_linked()
        snapshot = list(InventoryStock.objects.values())

        call_command('sync_warehouse_fk')
        assert 'nada que sincronizar' in capsys.readouterr().out
        assert list(InventoryStock.objects.values()) == snapshot


# ──────────────────────────── protected deletes ────────────────────────────

class TestProtectedDeletes:
    def test_department_with_warehouse_answers_409(self, superuser, department):
        resolve_legacy_warehouse('OFFICE', department=department)

        response = client_for(superuser).delete(f'/api/v1/departments/{department.pk}/')

        assert response.status_code == 409, response.content
        body = response.json()
        assert body['code'] == 'RESOURCE_IN_USE' and 'almacén' in body['detail']
        assert Department.objects.filter(pk=department.pk).exists()

    def test_department_without_warehouse_is_still_deleted(self, superuser, department):
        assert client_for(superuser).delete(f'/api/v1/departments/{department.pk}/').status_code == 204

    def test_projects_are_still_not_deletable(self, superuser, project):
        resolve_legacy_warehouse('SITE', project)

        response = client_for(superuser).delete(f'/api/v1/projects/{project.pk}/')

        assert response.status_code == 405
        assert Project.objects.filter(pk=project.pk).exists()


# ──────────────────────────── admin ────────────────────────────

class TestAdminKeepsTheMirror:
    def test_stock_typed_in_the_admin_gets_its_warehouse(self, make_item, project):
        item = make_item()
        form = InventoryStockForm(data={
            'inventory': item.pk, 'warehouse_type': 'CENTRAL', 'project': project.pk, 'quantity': '2',
        })

        assert form.is_valid(), form.errors
        form.save()

        assert central_row(item).project_id is None
        again = InventoryStockForm(data={'inventory': item.pk, 'warehouse_type': 'CENTRAL', 'quantity': '1'})
        assert not again.is_valid()


# ──────────────────────────── what a warehouse is cannot change ────────────────────────────

class TestWarehouseIdentity:
    @pytest.mark.parametrize('code, kind', [('CENTRAL', 'LEGACY'), ('OTRO', 'CENTRAL')])
    def test_the_database_ties_the_central_code_to_the_central_kind(self, code, kind):
        Warehouse.objects.all().delete()

        with pytest.raises(IntegrityError), transaction.atomic():
            Warehouse.objects.create(code=code, name='x', kind=kind)

    def test_admin_locks_identity_and_never_deactivates_the_central(self, superuser, rf, project):
        model_admin = admin.site._registry[Warehouse]
        request = rf.get('/')
        request.user = superuser
        identity = {'code', 'kind', 'project', 'department'}

        central = set(model_admin.get_readonly_fields(request, get_central_warehouse()))
        site = set(model_admin.get_readonly_fields(request, resolve_legacy_warehouse('SITE', project)))

        switch = {'receives_request_deliveries'}     # SYSPCC-048: only the chief, through the API
        assert central == identity | switch | {'is_active'}
        assert site == identity | switch
        assert model_admin.get_readonly_fields(request, None) == []

    def test_posting_the_central_change_form_cannot_alter_it(self, client, superuser):
        central = get_central_warehouse()
        client.force_login(superuser)

        response = client.post(
            f'/mgmt-panel/warehouse/warehouse/{central.pk}/change/',
            {'name': 'Renombrado', 'kind': 'LEGACY'},   # is_active omitted = unchecked
        )

        assert response.status_code == 302
        central.refresh_from_db()
        assert (central.name, central.kind, central.is_active) == ('Renombrado', 'CENTRAL', True)


class TestAdminStockForm:
    def test_a_rejected_form_creates_no_warehouse(self, make_item, project):
        form = InventoryStockForm(data={
            'inventory': make_item().pk, 'warehouse_type': 'SITE', 'project': project.pk, 'quantity': 'abc',
        })

        assert not form.is_valid()
        assert not Warehouse.objects.filter(project=project).exists()

    def test_validating_alone_creates_no_warehouse(self, make_item, project):
        form = InventoryStockForm(data={
            'inventory': make_item().pk, 'warehouse_type': 'SITE', 'project': project.pk, 'quantity': '1',
        })

        assert form.is_valid(), form.errors
        assert not Warehouse.objects.filter(project=project).exists()

    def test_an_existing_row_keeps_its_warehouse(self, make_item, project):
        row, _ = get_or_create_stock(make_item(), resolve_legacy_warehouse('SITE', project))
        form = InventoryStockForm(instance=row, data={
            'inventory': row.inventory_id, 'warehouse_type': 'CENTRAL', 'quantity': '5',
        })

        assert form.is_valid(), form.errors
        saved = form.save()

        assert (saved.warehouse.code, saved.warehouse_type, saved.quantity) == (f'OBRA-{project.code}', 'SITE', 5)

    def test_two_inline_lines_of_one_warehouse_are_rejected(self, client, superuser):
        client.force_login(superuser)
        form = client.get('/mgmt-panel/warehouse/inventory/add/').context['adminform'].form
        data = {name: (form[name].value() if form[name].value() is not None else '') for name in form.fields}
        data.update(product_code='ADM-002', description='Item', unit='EA', category='EPP')
        data.update({
            'stocks-TOTAL_FORMS': '2', 'stocks-INITIAL_FORMS': '0',
            'stocks-MIN_NUM_FORMS': '0', 'stocks-MAX_NUM_FORMS': '1000',
        })
        for index in (0, 1):
            data.update({f'stocks-{index}-warehouse_type': 'CENTRAL', f'stocks-{index}-quantity': '1'})

        response = client.post('/mgmt-panel/warehouse/inventory/add/', data)

        assert response.status_code == 200 and 'mismo almacén' in response.content.decode()
        assert not Inventory.objects.filter(product_code='ADM-002').exists()


class TestReviewRound:
    def test_adoption_that_would_overflow_changes_nothing(self, make_item):
        item = make_item()
        central = get_central_warehouse()
        InventoryStock.objects.create(
            inventory=item, warehouse_type='CENTRAL', warehouse=central, quantity=MAX_STOCK_QUANTITY,
        )
        InventoryStock.objects.create(inventory=item, warehouse_type='CENTRAL', quantity=1)
        before = list(InventoryStock.objects.order_by('pk').values('pk', 'warehouse_id', 'quantity'))

        with pytest.raises(ValueError):
            get_or_create_stock(item, central)

        assert list(InventoryStock.objects.order_by('pk').values('pk', 'warehouse_id', 'quantity')) == before

    def test_the_item_of_a_linked_row_cannot_be_changed_in_the_admin(self, client, superuser, make_item):
        first, second = make_item('ADM-A', 'A'), make_item('ADM-B', 'B')
        row, _ = get_or_create_stock(first, get_central_warehouse())
        get_or_create_stock(second, get_central_warehouse())
        client.force_login(superuser)

        response = client.post(
            f'/mgmt-panel/warehouse/inventorystock/{row.pk}/change/',
            {'inventory': second.pk, 'quantity': '7', 'site_location': ''},
        )

        assert response.status_code == 302
        row.refresh_from_db()
        assert (row.inventory_id, row.quantity) == (first.pk, 7)

    def test_warehouses_cannot_be_added_from_the_admin(self, client, superuser):
        client.force_login(superuser)

        response = client.post(
            '/mgmt-panel/warehouse/warehouse/add/', {'code': 'OBRA-X', 'name': 'x', 'kind': 'LEGACY'},
        )

        assert response.status_code == 403
        assert not Warehouse.objects.filter(code='OBRA-X').exists()
