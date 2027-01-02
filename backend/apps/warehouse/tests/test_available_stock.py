"""
SYSPCC-051: every "how much can leave?" is answered by the AVAILABLE stock
(``quantity - loaned_quantity - unserviceable_quantity``).

There is no loan service yet: what is held is written straight into the stock row. Each path is
checked with something held (it takes the available and no more, and a refusal writes nothing)
and with nothing held (the behaviour of before). All names are invented.
"""
from decimal import Decimal
from unittest import mock

import pytest
from django.db import transaction

from apps.core.enums import RoleChoices, RQStatusChoices, WarehouseOriginChoices
from apps.rq.models import ActivityLog
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    client_for,
    make_item as make_line,
    make_user,
    ops_rq,
)
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    WarehouseTransfer,
)
from apps.warehouse.services import movements
from apps.warehouse.services.availability import available_sum, held_text
from apps.warehouse.services.imports.errors import ImportConflict, ImportNotConfirmable
from apps.warehouse.services.legacy_assignment import assign_legacy_site_warehouse
from apps.warehouse.services.scope import (
    get_central_warehouse,
    lock_stock_rows,
    resolve_legacy_warehouse,
    stock_rows_q,
)
from apps.warehouse.tasks import check_low_stock_alerts

from .import_workbooks import WORKER_A, build_workbook, catalog_row, exit_row
from .test_import_confirm import confirm, preview
from .transfer_world import build_world, payload as transfer_payload

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'


def D(value) -> Decimal:
    return Decimal(str(value))


def row_of(item, warehouse=None) -> InventoryStock:
    warehouse = warehouse or get_central_warehouse()
    return InventoryStock.objects.get(stock_rows_q([warehouse]), inventory=item)


def hold(item, loaned=0, unserviceable=0, warehouse=None):
    InventoryStock.objects.filter(pk=row_of(item, warehouse).pk).update(
        loaned_quantity=D(loaned), unserviceable_quantity=D(unserviceable),
    )


def figures(item, warehouse=None):
    row = row_of(item, warehouse)
    return row.quantity, row.loaned_quantity, row.unserviceable_quantity


def written():
    return (
        InventoryMovement.objects.count(), MovementGroup.objects.count(),
        WarehouseTransfer.objects.count(),
    )


def load(item, quantity, user, warehouse=None):
    movements.register_entry_batch(
        [{'inventory_id': item.pk, 'quantity': D(quantity)}],
        warehouse or get_central_warehouse(), None, 'PURCHASE', '', '', '', user,
    )


@pytest.fixture
def chief(db):
    return make_user('av_chief', RoleChoices.LOGISTICS_CHIEF)


@pytest.fixture
def tool(db, chief):
    """10 units in the Central."""
    item = Inventory.objects.create(
        product_code='AV-001', description='TALADRO DE PRUEBA', unit='UND', min_stock=D(5),
    )
    load(item, 10, chief)
    return item


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


def take(item, quantity, user):
    return movements.register_exit_batch(
        [{'inventory_id': item.pk, 'quantity': D(quantity)}],
        get_central_warehouse(), None, 'EMPLOYEE', 'Trabajador de Prueba', None, None, '', user,
    )


# ---------------------------------------------------------------------------
# The definition
# ---------------------------------------------------------------------------

class TestDefinition:
    def test_property_and_database_expression_agree(self, tool):
        hold(tool, loaned='2.500', unserviceable=1)
        assert row_of(tool).available_quantity == D('6.5')
        total = InventoryStock.objects.filter(inventory=tool).aggregate(t=available_sum())['t']
        assert total == D('6.5')

    def test_held_text_names_only_what_is_not_zero(self):
        assert held_text() == ''
        assert held_text(D(0), D('0.000')) == ''
        assert held_text(D('2.000'), D(0)) == 'prestado: 2'
        assert held_text(D(0), D('1.5')) == 'inoperativo: 1.5'
        assert held_text(D(2), D(1)) == 'prestado: 2, inoperativo: 1'


# ---------------------------------------------------------------------------
# Exits and adjustments (movements.py: also EPP, RQ and transfers)
# ---------------------------------------------------------------------------

class TestExit:
    def test_takes_the_available_and_no_more(self, tool, chief):
        hold(tool, loaned=3, unserviceable=1)
        before = written()
        with pytest.raises(ValueError) as error:
            take(tool, 7, chief)
        assert str(error.value) == (
            'Stock insuficiente para AV-001. Disponible: 6 (prestado: 3, inoperativo: 1), '
            'solicitado: 7'
        )
        assert figures(tool) == (D(10), D(3), D(1)) and written() == before

        take(tool, 6, chief)
        assert figures(tool) == (D(4), D(3), D(1))

    def test_message_without_anything_held_is_the_one_of_before(self, tool, chief):
        with pytest.raises(ValueError) as error:
            take(tool, 11, chief)
        assert str(error.value) == 'Stock insuficiente para AV-001. Disponible: 10, solicitado: 11'
        take(tool, 10, chief)
        assert figures(tool) == (D(0), D(0), D(0))

    def test_lines_of_one_item_are_added_up_against_the_available(self, tool, chief):
        hold(tool, loaned=5)
        with pytest.raises(ValueError):
            movements.register_exit_batch(
                [{'inventory_id': tool.pk, 'quantity': D(3)}] * 2,
                get_central_warehouse(), None, 'EMPLOYEE', 'X', None, None, '', chief,
            )
        assert figures(tool) == (D(10), D(5), D(0))

    def test_epp_delivery_with_voucher(self, tool, chief):
        hold(tool, loaned=9)
        keeper = make_user('av_central', RoleChoices.CENTRAL_WAREHOUSE)
        body = {
            'warehouse': 'CENTRAL', 'voucher_number': '100', 'movement_date': '2026-10-16', 'recipient': {'name': 'Trabajador Test'},
            'items': [{'inventory': tool.pk, 'quantity': '2'}],
        }
        before = written()
        response = client_for(keeper).post(f'{API}movements/epp-delivery/', body, format='json')
        assert response.status_code == 400, response.content
        assert 'Disponible: 1 (prestado: 9), solicitado: 2' in response.content.decode()
        assert written() == before and figures(tool) == (D(10), D(9), D(0))

        body['items'][0]['quantity'] = '1'
        response = client_for(keeper).post(f'{API}movements/epp-delivery/', body, format='json')
        assert response.status_code == 201, response.content
        assert figures(tool) == (D(9), D(9), D(0))


class TestAdjustment:
    def adjust(self, item, quantity, user):
        return movements.register_adjustment(
            item, D(quantity), get_central_warehouse(), None, 'conteo', user,
        )

    def test_negative_adjustment_cannot_take_what_is_held(self, tool, chief):
        hold(tool, loaned=2, unserviceable=3)
        before = written()
        with pytest.raises(ValueError) as error:
            self.adjust(tool, -6, chief)
        assert str(error.value) == (
            'El ajuste resultaría en stock disponible negativo. Stock actual: 10 '
            '(prestado: 2, inoperativo: 3), ajuste: -6'
        )
        assert figures(tool) == (D(10), D(2), D(3)) and written() == before

        self.adjust(tool, -5, chief)
        assert figures(tool) == (D(5), D(2), D(3))
        self.adjust(tool, 4, chief)                     # a positive one is never blocked
        assert figures(tool) == (D(9), D(2), D(3))

    def test_without_anything_held_nothing_changes(self, tool, chief):
        with pytest.raises(ValueError) as error:
            self.adjust(tool, -11, chief)
        assert str(error.value) == (
            'El ajuste resultaría en stock negativo. Stock actual: 10, ajuste: -11'
        )
        self.adjust(tool, -10, chief)
        assert figures(tool) == (D(0), D(0), D(0))


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------

class TestTransfer:
    @pytest.fixture
    def world(self, db):
        world = build_world()
        load(world.helmet, 10, world.chief)
        return world

    def send(self, world, quantity):
        return client_for(world.central_keeper).post(
            f'{API}transfers/',
            transfer_payload(world.central, world.a, (world.helmet, quantity)), format='json',
        )

    def test_only_the_available_travels(self, world):
        hold(world.helmet, loaned=4, unserviceable=1)
        before = written()
        response = self.send(world, 6)
        assert response.status_code == 409, response.content
        body = response.json()
        assert body['code'] == 'INSUFFICIENT_STOCK'
        assert body['items'] == [{
            'inventory': world.helmet.pk, 'product_code': 'TRF-001',
            'available': '5.000', 'requested': '6.000',
        }]
        assert body['detail'] == (
            'Stock insuficiente para TRF-001. Disponible: 5 (prestado: 4, inoperativo: 1), '
            'solicitado: 6.'
        )
        assert written() == before and figures(world.helmet) == (D(10), D(4), D(1))

        assert self.send(world, 5).status_code == 201
        assert figures(world.helmet) == (D(5), D(4), D(1))

    def test_without_anything_held_nothing_changes(self, world):
        response = self.send(world, 11)
        assert response.json()['detail'] == (
            'Stock insuficiente para TRF-001. Disponible: 10, solicitado: 11.'
        )
        assert self.send(world, 10).status_code == 201


# ---------------------------------------------------------------------------
# RQ: automatic dispatch, picking, delivery, project warehouse
# ---------------------------------------------------------------------------

class TestRequest:
    @pytest.fixture
    def rq(self, ops_rq, tool):
        ops_rq.status = RQStatusChoices.IN_STOCK
        ops_rq.save(update_fields=['status'])
        ops_rq.line = make_line(ops_rq, 1, quantity=10, inventory_item=tool, confirmed=True)
        return ops_rq

    @pytest.fixture
    def keeper(self, db):
        return make_user('av_rq_central', RoleChoices.CENTRAL_WAREHOUSE)

    def dispatch(self, rq, keeper):
        WorkflowEngine(rq, keeper, RoleChoices.CENTRAL_WAREHOUSE).execute('DISPATCHED')
        rq.refresh_from_db()

    def picking(self, rq, keeper):
        response = client_for(keeper).get(f'{API}pending-requests/{rq.pk}/picking/')
        assert response.status_code == 200, response.content
        return response.json()['items'][0]

    def deliver(self, rq, keeper, quantity):
        return client_for(keeper).post(
            f'{API}pending-requests/{rq.pk}/deliver/',
            {'lines': [{'request_item_id': rq.line.pk, 'quantity': str(quantity)}]}, format='json',
        )

    @pytest.mark.parametrize('loaned, broken, sent', [(0, 0, 10), (3, 1, 6), (10, 0, 0)])
    def test_automatic_dispatch_sends_only_the_available(
        self, rq, keeper, tool, loaned, broken, sent,
    ):
        hold(tool, loaned=loaned, unserviceable=broken)
        self.dispatch(rq, keeper)

        assert rq.status == RQStatusChoices.DISPATCHED_TO_SITE      # the flow never blocks
        assert figures(tool) == (D(10 - sent), D(loaned), D(broken))
        exits = InventoryMovement.objects.filter(movement_type='EXIT')
        assert sum((m.quantity for m in exits), D(0)) == sent
        shortage = ActivityLog.objects.filter(request=rq, action='STOCK_DISCREPANCY')
        if sent == 10:
            assert not shortage.exists()
        else:
            detail = shortage.get().detail
            assert f'disponible en el almacén central: {sent}' in detail
            assert f'prestado: {loaned}' in detail

    def test_shortage_text_without_anything_held_is_the_one_of_before(self, rq, keeper, tool):
        rq.line.quantity = D(12)
        rq.line.save(update_fields=['quantity'])
        self.dispatch(rq, keeper)
        detail = ActivityLog.objects.get(request=rq, action='STOCK_DISCREPANCY').detail
        assert detail.endswith('(disponible en el almacén central: 10)')

    def test_picking_offers_and_delivery_accepts_only_the_available(self, rq, keeper, tool):
        hold(tool, loaned=3, unserviceable=1)
        line = self.picking(rq, keeper)
        assert (D(line['available_central']), D(line['max_deliverable'])) == (D(6), D(6))

        before = written()
        response = self.deliver(rq, keeper, 7)
        assert response.status_code == 409, response.content
        problem = response.json()['lines'][0]
        assert problem['code'] == 'INSUFFICIENT_STOCK' and problem['available'] == '6.000'
        assert problem['message'] == (
            'El almacén central solo tiene 6 disponibles de AV-001 (prestado: 3, inoperativo: 1).'
        )
        assert written() == before and figures(tool) == (D(10), D(3), D(1))

        assert self.deliver(rq, keeper, 6).status_code == 201
        assert figures(tool) == (D(4), D(3), D(1))

    def test_picking_blocks_a_line_with_everything_lent(self, rq, keeper, tool):
        hold(tool, loaned=10)
        line = self.picking(rq, keeper)
        assert line['blocked_reason'] == 'NO_STOCK' and line['can_deliver'] is False

    def test_delivery_without_anything_held_is_unchanged(self, rq, keeper, tool):
        line = self.picking(rq, keeper)
        assert (D(line['available_central']), D(line['max_deliverable'])) == (D(10), D(10))
        assert self.deliver(rq, keeper, 10).status_code == 201
        assert figures(tool) == (D(0), D(0), D(0))

    def test_project_warehouse_stock_is_the_available(self, rq, tool, chief, project):
        store = resolve_legacy_warehouse(WarehouseOriginChoices.SITE, project)
        load(tool, 8, chief, store)
        url = f'/api/v1/requests/{rq.pk}/stock-availability/'

        def on_site():
            response = client_for(chief).get(url)
            assert response.status_code == 200, response.content
            return D(response.json()['items'][0]['project_warehouse_stock'])

        assert on_site() == 8
        hold(tool, loaned=2, unserviceable=1, warehouse=store)
        assert on_site() == 5


# ---------------------------------------------------------------------------
# Reads: inventory fields, filters, alerts, dashboard, stock check
# ---------------------------------------------------------------------------

class TestReads:
    def get(self, user, path):
        response = client_for(user).get(f'{API}{path}')
        assert response.status_code == 200, response.content
        return response.json()

    def test_inventory_item_exposes_both_figures(self, tool, chief):
        hold(tool, loaned=3, unserviceable='1.5')
        data = self.get(chief, f'inventory/{tool.pk}/')
        assert data['total_stock'] == 10.0 and data['scope_stock'] == '10.000'
        assert data['loaned_stock'] == '3.000'
        assert data['unserviceable_stock'] == '1.500'
        assert data['available_stock'] == '5.500'
        stock = data['stocks'][0]
        assert (stock['quantity'], stock['loaned_quantity'], stock['unserviceable_quantity'],
                stock['available_quantity']) == ('10.000', '3.000', '1.500', '5.500')

    def test_figures_follow_the_warehouse_in_scope(self, tool, chief, project):
        store = resolve_legacy_warehouse(WarehouseOriginChoices.SITE, project)
        load(tool, 4, chief, store)
        hold(tool, loaned=1, warehouse=store)
        data = self.get(chief, f'inventory/{tool.pk}/?warehouse={store.pk}')
        assert (data['scope_stock'], data['loaned_stock'], data['available_stock']) == (
            '4.000', '1.000', '3.000',
        )
        everything = self.get(chief, f'inventory/{tool.pk}/')
        assert (everything['scope_stock'], everything['available_stock']) == ('14.000', '13.000')

    def test_item_without_rows(self, chief):
        item = Inventory.objects.create(product_code='AV-009', description='SIN FILA', unit='UND')
        data = self.get(chief, f'inventory/{item.pk}/')
        assert (data['loaned_stock'], data['unserviceable_stock'], data['available_stock']) == (
            '0.000', '0.000', '0.000',
        )

    @pytest.mark.parametrize('loaned, has_stock, low, zero', [
        (0, True, False, False),
        (6, True, True, False),      # 4 available, minimum 5
        (10, False, True, True),     # everything lent
    ])
    def test_filters_alerts_and_dashboard(self, tool, chief, loaned, has_stock, low, zero):
        hold(tool, loaned=loaned)

        def listed(query):
            data = self.get(chief, f'inventory/?{query}')
            return [i['product_code'] for i in data['results']] == ['AV-001']

        assert listed('has_stock=true') is has_stock
        assert listed('has_stock=false') is zero
        assert listed('low_stock=true') is low

        alerts = self.get(chief, 'inventory/alerts/')
        assert bool(alerts) is low
        if low:
            assert alerts[0]['current_stock'] == 10 - loaned
            assert alerts[0]['deficit'] == 5 - (10 - loaned)

        summary = self.get(chief, 'inventory/summary/')
        assert summary['low_stock_count'] == int(low)
        assert summary['zero_stock_count'] == int(zero)
        assert summary['total_units'] == 10.0            # existences: they still belong to us

    @pytest.mark.parametrize('loaned, expected', [(0, '0 items'), (6, None)])
    def test_daily_low_stock_alert(self, tool, mailoutbox, loaned, expected):
        hold(tool, loaned=loaned)
        result = check_low_stock_alerts()
        if expected:
            assert result.startswith(expected) and not mailoutbox
        else:
            assert len(mailoutbox) == 1
            assert 'AV-001 | TALADRO DE PRUEBA | Stock: 4.0 | Min: 5.0' in mailoutbox[0].body

    @pytest.mark.parametrize('loaned, stock, has_stock', [(0, 10, True), (4, 6, True), (10, 0, False)])
    def test_check_stock_of_logistics(self, tool, chief, loaned, stock, has_stock):
        hold(tool, loaned=loaned)
        data = self.get(chief, 'inventory/check-stock/?descriptions=TALADRO')[0]
        assert data['stock_central'] == stock and data['has_stock'] is has_stock


# ---------------------------------------------------------------------------
# Workbook import
# ---------------------------------------------------------------------------

class TestImport:
    @pytest.fixture
    def user(self, db):
        return make_user('av_import', RoleChoices.LOGISTICS_CHIEF)

    @pytest.fixture
    def item(self, db, user):
        item = Inventory.objects.create(product_code='EPP000001', description='CASCO', unit='EA')
        load(item, 10, user)
        return item

    def book(self, quantity):
        return build_workbook(
            catalog=[catalog_row('EPP000001', 'CASCO')],
            exits=[exit_row('EPP000001', quantity, WORKER_A, voucher='1')],
        )

    def test_exit_over_the_available_is_a_readable_blocker(self, item, user):
        hold(item, loaned=6)
        imp = preview(self.book(5), user)
        assert imp.summary['by_code'].get('STOCK_NEGATIVO') == 1
        before = written()
        with pytest.raises(ImportNotConfirmable) as error:
            confirm(imp, user)
        message = error.value.extra['problems'][0]['message']
        assert message == (
            'El stock disponible de EPP000001 quedaría negativo (-1) al aplicar los movimientos '
            '(prestado: 6).'
        )
        assert written() == before and figures(item) == (D(10), D(6), D(0))

    @pytest.mark.parametrize('loaned, quantity', [(0, 10), (6, 4)])
    def test_exit_up_to_the_available_is_imported(self, item, user, loaned, quantity):
        hold(item, loaned=loaned)
        imp = preview(self.book(quantity), user)
        assert 'STOCK_NEGATIVO' not in imp.summary['by_code']
        confirm(imp, user)
        assert figures(item) == (D(10 - quantity), D(loaned), D(0))

    def test_without_anything_held_the_message_is_the_one_of_before(self, item, user):
        imp = preview(self.book(11), user)
        with pytest.raises(ImportNotConfirmable) as error:
            confirm(imp, user)
        assert error.value.extra['problems'][0]['message'] == (
            'El stock de EPP000001 quedaría negativo (-1) al aplicar los movimientos.'
        )

    def test_something_lent_while_confirming_is_a_409_not_an_integrity_error(self, item, user):
        from apps.warehouse.services.imports import applier

        imp = preview(self.book(5), user)
        original = applier.apply_plan

        def lend_then_apply(*args, **kwargs):           # after the plan was rebuilt and accepted
            hold(item, loaned=6)
            return original(*args, **kwargs)

        before = written()
        with mock.patch.object(applier, 'apply_plan', lend_then_apply):
            with pytest.raises(ImportConflict) as error:
                confirm(imp, user)
        assert error.value.code == 'plan_changed'
        assert written() == before and figures(item)[0] == D(10)


# ---------------------------------------------------------------------------
# Merging rows keeps what is held
# ---------------------------------------------------------------------------

class TestMerge:
    def test_adopting_a_legacy_row_adds_up_the_held_columns(self, tool):
        InventoryStock.objects.create(           # row written by a pod without the foreign key
            inventory=tool, warehouse_type=WarehouseOriginChoices.CENTRAL,
            quantity=D(5), loaned_quantity=D(1), unserviceable_quantity=D(2),
        )
        InventoryStock.objects.filter(warehouse__isnull=False, inventory=tool).update(
            loaned_quantity=D(3),
        )
        with transaction.atomic():
            row = lock_stock_rows(get_central_warehouse(), [tool.pk])[tool.pk]
        assert (row.quantity, row.loaned_quantity, row.unserviceable_quantity) == (D(15), D(4), D(2))
        assert InventoryStock.objects.filter(inventory=tool).count() == 1
        assert figures(tool) == (D(15), D(4), D(2))

    def test_assigning_the_historical_site_pool_adds_up_the_held_columns(self, tool, chief, project):
        legacy = resolve_legacy_warehouse(WarehouseOriginChoices.SITE)
        target = resolve_legacy_warehouse(WarehouseOriginChoices.SITE, project)
        load(tool, 4, chief, legacy)
        load(tool, 6, chief, target)
        hold(tool, unserviceable=1, warehouse=legacy)
        hold(tool, loaned=2, warehouse=target)
        assign_legacy_site_warehouse(project.code)
        assert figures(tool, target) == (D(10), D(2), D(1))
