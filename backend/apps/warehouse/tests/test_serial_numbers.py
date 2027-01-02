"""
SYSPCC-051: serial number of an item and the rule «an item with serial is one unit in total».
All names are invented.
"""
import threading
from decimal import Decimal

import pytest
from django.db import connection, connections, transaction

from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    client_for as rq_client,
    make_inventory,
    make_item,
    make_request,
    make_user,
    ops_rq,
)
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    WarehouseTransfer,
)
from apps.warehouse.services import movements, serial_numbers, transfers
from apps.warehouse.services.serial_numbers import SerializedItemSingleUnit

from .conftest import client_for
from .import_workbooks import build_workbook, catalog_row, entry_row, exit_row
from .transfer_world import BASE, URL, build_world, load, payload, reception, stock

pytestmark = pytest.mark.django_db

CODE = 'SERIALIZED_ITEM_SINGLE_UNIT'
ITEMS = f'{BASE}inventory/'


@pytest.fixture
def world():
    return build_world()


@pytest.fixture
def drill(db):
    return Inventory.objects.create(
        product_code='EQP-001', description='TALADRO DE PRUEBA', unit='UND', serial_number='SN-001',
    )


def units(item):
    return sum(serial_numbers.units_of([item.pk])[item.pk], Decimal('0'))


def total_stock(item):
    return sum((r.quantity for r in InventoryStock.objects.filter(inventory=item)), Decimal('0'))


def post_entry(user, warehouse, item, quantity='1', source='PURCHASE'):
    return client_for(user).post(f'{BASE}movements/entry/', {
        'inventory': item.pk, 'quantity': quantity, 'warehouse': warehouse.pk, 'source_type': source,
    }, format='json')


def assert_rejected(response):
    assert response.status_code == 409, response.data
    assert response.data['code'] == CODE
    assert response.data['error'] is True
    assert 'número de serie' in response.data['detail']


# ---------------------------------------------------------------------------
# The field
# ---------------------------------------------------------------------------

class TestSerialField:
    def create(self, user, **extra):
        return client_for(user).post(
            ITEMS, {'product_code': 'EQP-9', 'description': 'EQUIPO', 'unit': 'UND', **extra},
            format='json',
        )

    def test_is_trimmed_to_one_line_and_returned_by_detail_and_list(self, world):
        response = self.create(world.central_keeper, serial_number='  AB\n 12\t ')
        assert response.status_code == 201, response.data
        item = Inventory.objects.get(product_code='EQP-9')
        assert item.serial_number == 'AB 12'
        client = client_for(world.central_keeper)
        assert client.get(f'{ITEMS}{item.pk}/').data['serial_number'] == 'AB 12'
        assert client.get(ITEMS, {'search': 'EQP-9'}).data['results'][0]['serial_number'] == 'AB 12'

    def test_is_optional(self, world):
        assert self.create(world.central_keeper).status_code == 201
        assert Inventory.objects.get(product_code='EQP-9').serial_number == ''

    @pytest.mark.parametrize('value', ['AB‮12', 'AB\x00', 'A​B', 'x' * 101])
    def test_rejects_invisible_characters_and_long_values(self, world, value):
        response = self.create(world.central_keeper, serial_number=value)
        assert response.status_code == 400, response.data
        assert list(response.data['detail']) == ['serial_number']

    def test_search_finds_by_serial(self, world, drill):
        client = client_for(world.central_keeper)
        found = client.get(ITEMS, {'search': 'sn-00'}).data['results']
        assert [row['id'] for row in found] == [drill.pk]


# ---------------------------------------------------------------------------
# Entries, adjustments
# ---------------------------------------------------------------------------

class TestAddingUnits:
    def test_first_unit_enters_and_the_second_does_not_anywhere(self, world, drill):
        assert post_entry(world.chief, world.central, drill).status_code == 201
        assert_rejected(post_entry(world.chief, world.central, drill))
        assert_rejected(post_entry(world.chief, world.a, drill))
        assert total_stock(drill) == 1
        assert InventoryMovement.objects.filter(inventory=drill).count() == 1

    def test_repeated_lines_of_a_batch_are_added_up_and_nothing_is_written(self, world, drill):
        response = client_for(world.chief).post(f'{BASE}movements/batch-entry/', {
            'warehouse': world.central.pk, 'source_type': 'PURCHASE',
            'items': [
                {'inventory': world.helmet.pk, 'quantity': '5'},
                {'inventory': drill.pk, 'quantity': '1'},
                {'inventory': drill.pk, 'quantity': '1'},
            ],
        }, format='json')
        assert_rejected(response)
        assert not InventoryMovement.objects.exists()
        assert not InventoryStock.objects.exists()

    def test_a_fraction_of_the_equipment_is_refused(self, world):
        cable = world.cable        # unit M: fractions allowed without a serial
        cable.serial_number = 'C-1'
        cable.save()
        response = post_entry(world.chief, world.central, cable, '0.5')
        assert response.status_code == 400, response.data
        assert 'quantity' in response.data['detail']
        with pytest.raises(SerializedItemSingleUnit):
            movements.register_adjustment(cable, '0.5', world.central, None, '', world.chief)

    def test_positive_adjustment(self, world, drill):
        movements.register_adjustment(drill, 1, world.central, None, '', world.chief)
        with pytest.raises(SerializedItemSingleUnit):
            movements.register_adjustment(drill, 1, world.a, None, '', world.chief)
        movements.register_adjustment(drill, -1, world.central, None, '', world.chief)
        movements.register_adjustment(drill, 1, world.a, None, '', world.chief)
        assert total_stock(drill) == 1

    def test_after_leaving_it_can_come_back(self, world, drill):
        load(world, world.central, drill, 1)
        movements.register_exit_batch(
            [{'inventory_id': drill.pk, 'quantity': 1}], world.central, None, 'EMPLOYEE',
            'Persona de Prueba', None, None, '', world.chief,
        )
        assert post_entry(world.chief, world.central, drill, source='RETURN').status_code == 201

    def test_items_without_serial_are_untouched(self, world):
        assert post_entry(world.chief, world.central, world.helmet, '7').status_code == 201
        assert post_entry(world.chief, world.a, world.helmet, '7').status_code == 201


# ---------------------------------------------------------------------------
# Setting the serial
# ---------------------------------------------------------------------------

class TestSettingTheSerial:
    def patch(self, user, item, **data):
        return client_for(user).patch(f'{ITEMS}{item.pk}/', data, format='json')

    def test_refused_with_more_than_one_unit_over_all_warehouses(self, world):
        load(world, world.central, world.helmet, 1)
        load(world, world.a, world.helmet, 1)
        response = self.patch(world.chief, world.helmet, serial_number='H-1', description='OTRA')
        assert_rejected(response)
        world.helmet.refresh_from_db()
        assert (world.helmet.serial_number, world.helmet.description) == ('', 'CASCO DE PRUEBA')

    def test_allowed_with_one_unit_and_resending_it_is_fine(self, world):
        load(world, world.central, world.helmet, 1)
        assert self.patch(world.chief, world.helmet, serial_number='H-1').status_code == 200
        assert self.patch(world.chief, world.helmet, serial_number=' H-1 ').status_code == 200

    def test_resending_the_stored_serial_never_conflicts(self, world, drill):
        InventoryStock.objects.create(inventory=drill, warehouse_type='CENTRAL', quantity=3)
        response = self.patch(world.chief, drill, serial_number='SN-001', description='NUEVA')
        assert response.status_code == 200, response.data
        assert_rejected(self.patch(world.chief, drill, serial_number='SN-002'))

    def test_removing_it_lifts_the_rule(self, world, drill):
        load(world, world.central, drill, 1)
        assert self.patch(world.chief, drill, serial_number='').status_code == 200
        drill.refresh_from_db()
        assert post_entry(world.chief, world.central, drill).status_code == 201

    def test_a_patch_without_the_serial_keeps_it(self, world, drill):
        assert self.patch(world.chief, drill, description='OTRA').status_code == 200
        drill.refresh_from_db()
        assert drill.serial_number == 'SN-001'

    def test_units_in_transit_count(self, world):
        load(world, world.central, world.helmet, 2)
        client_for(world.chief).post(URL, payload(world.central, world.a, (world.helmet, 2)), format='json')
        assert total_stock(world.helmet) == 0
        assert_rejected(self.patch(world.chief, world.helmet, serial_number='H-1'))

    def test_only_who_edits_the_catalog(self, world, drill):
        response = self.patch(world.keeper_a, drill, serial_number='X')
        assert response.status_code == 403
        assert response.data['code'] == 'CATALOG_FORBIDDEN'


# ---------------------------------------------------------------------------
# Transfers and deliveries: units that already exist never get blocked
# ---------------------------------------------------------------------------

class TestTransfers:
    def send(self, world, item, origin=None, destination=None):
        response = client_for(world.chief).post(
            URL, payload(origin or world.central, destination or world.a, (item, 1)), format='json',
        )
        assert response.status_code == 201, response.data
        return WarehouseTransfer.objects.get(pk=response.data['id'])

    def act(self, user, transfer, action, body):
        return client_for(user).post(f'{URL}{transfer.pk}/{action}/', body, format='json')

    def test_send_and_receive(self, world, drill):
        load(world, world.central, drill, 1)
        transfer = self.send(world, drill)
        assert units(drill) == 1
        assert_rejected(post_entry(world.chief, world.b, drill))        # it is on its way
        response = self.act(world.keeper_a, transfer, 'receive', reception((drill, 1)))
        assert response.status_code == 200, response.data
        assert (stock(world.a, drill), units(drill)) == (1, 1)

    def test_send_and_cancel(self, world, drill):
        load(world, world.central, drill, 1)
        transfer = self.send(world, drill)
        response = self.act(world.chief, transfer, 'cancel', {'reason': 'Error'})
        assert response.status_code == 200, response.data
        assert (stock(world.central, drill), units(drill)) == (1, 1)

    @pytest.mark.parametrize('action, final', [('RETURN_TO_ORIGIN', 1), ('WRITE_OFF', 0)])
    def test_difference_counts_until_it_is_settled(self, world, drill, action, final):
        load(world, world.central, drill, 1)
        transfer = self.send(world, drill)
        response = self.act(
            world.keeper_a, transfer, 'receive', reception((drill, 0), note='No llegó'),
        )
        assert response.status_code == 200, response.data
        assert units(drill) == 1
        assert_rejected(post_entry(world.chief, world.central, drill))  # it may still come back
        response = self.act(
            world.supervisor, transfer, 'resolve-difference', {'action': action, 'note': 'Revisado'},
        )
        assert response.status_code == 200, response.data
        assert (total_stock(drill), units(drill)) == (final, final)
        assert post_entry(world.chief, world.central, drill).status_code == (409 if final else 201)


# ---------------------------------------------------------------------------
# Workbook import
# ---------------------------------------------------------------------------

class TestImport:
    def workbook(self, item, *, entries=(), exits=()):
        return build_workbook(
            catalog=[catalog_row(item.product_code, item.description, item.unit)],
            entries=list(entries), exits=list(exits),
        )

    def plan(self, data):
        from apps.warehouse.services.imports import service

        return service.build_plan_from_bytes(
            data, warehouse='CENTRAL', update_existing=False, file_sha256='0' * 64,
        )

    def test_planner_reports_a_readable_blocker(self, world, drill):
        load(world, world.a, drill, 1)
        plan = self.plan(self.workbook(drill, entries=[entry_row(drill.product_code, 1)]))
        problem = [p for p in plan.blockers if p.code == 'SERIE_MAS_DE_UNA_UNIDAD']
        assert len(problem) == 1
        assert 'EQP-001' in problem[0].message
        assert not any(char.isdigit() for char in problem[0].message.replace('EQP-001', '').replace('1 unidad', ''))

    def test_planner_accepts_the_single_unit_and_exits(self, world, drill):
        plan = self.plan(self.workbook(
            drill, entries=[entry_row(drill.product_code, 1)],
            exits=[exit_row(drill.product_code, 1, 'Persona de Prueba')],
        ))
        assert 'SERIE_MAS_DE_UNA_UNIDAD' not in {p.code for p in plan.problems}

    def confirm(self, user, data):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.warehouse.services.imports import service

        upload = SimpleUploadedFile(
            'libro.xlsx', data,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        imp = service.create_preview(uploaded_file=upload, user=user)
        return service.confirm_import(
            imp.pk, user, expected_plan_digest=imp.plan_digest,
            accept_warnings=True, accept_skipped_rows=True,
        )

    def test_the_applier_refuses_a_unit_that_appeared_meanwhile(self, world, drill, monkeypatch):
        from apps.warehouse.services.imports import applier, service
        from apps.warehouse.services.imports.errors import ImportConflict

        real = applier.apply_plan

        def entry_in_between(*args, **kwargs):
            load(world, world.a, drill, 1)
            return real(*args, **kwargs)

        monkeypatch.setattr(service.applier, 'apply_plan', entry_in_between)
        with pytest.raises(ImportConflict) as error:
            self.confirm(world.chief, self.workbook(drill, entries=[entry_row(drill.product_code, 1)]))
        assert error.value.code == 'plan_changed'
        assert stock(world.central, drill) == 0

    def test_the_applier_imports_the_single_unit(self, world, drill):
        self.confirm(world.chief, self.workbook(drill, entries=[entry_row(drill.product_code, 1)]))
        assert units(drill) == 1


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

class TestAdmin:
    ADMIN = '/mgmt-panel/warehouse/'

    @pytest.fixture
    def admin(self, client, superuser):
        client.force_login(superuser)
        return client

    def item_data(self, item, rows, serial):
        data = {
            'product_code': item.product_code, 'description': item.description, 'unit': item.unit,
            'category': '', 'item_type': item.item_type, 'brand': '', 'model_name': '',
            'serial_number': serial, 'location': '', 'min_stock': '0', 'order_number': '',
            'purchase_order_ref': '', 'packing_list': '', 'size': '', 'floor': '', 'observation': '',
            'project': '', 'stocks-TOTAL_FORMS': str(len(rows)),
            'stocks-INITIAL_FORMS': str(sum(1 for r, _q in rows if r)),
            'stocks-MIN_NUM_FORMS': '0', 'stocks-MAX_NUM_FORMS': '1000',
        }
        for index, (row, quantity) in enumerate(rows):
            prefix = f'stocks-{index}-'
            data.update({
                f'{prefix}inventory': str(item.pk), f'{prefix}id': str(row.pk) if row else '',
                f'{prefix}warehouse_type': 'CENTRAL', f'{prefix}quantity': str(quantity),
                f'{prefix}site_location': '',
            })
        return data

    def row(self, item, quantity, **extra):
        from apps.warehouse.services.scope import get_central_warehouse

        return InventoryStock.objects.create(
            inventory=item, warehouse=get_central_warehouse(), warehouse_type='CENTRAL',
            quantity=quantity, **extra,
        )

    def test_pages_show_and_search_the_serial(self, admin, drill):
        page = admin.get(f'{self.ADMIN}inventory/', {'q': 'SN-001'})
        assert b'EQP-001' in page.content
        self.row(drill, 1, loaned_quantity=1)
        assert admin.get(f'{self.ADMIN}inventorystock/').status_code == 200

    def test_item_page_rejects_serial_over_two_units(self, admin, world):
        row = self.row(world.helmet, 2)
        url = f'{self.ADMIN}inventory/{world.helmet.pk}/change/'
        response = admin.post(url, self.item_data(world.helmet, [(row, 2)], 'H-1'))
        assert response.status_code == 200
        assert 'admite como máximo 1 unidad' in response.content.decode()
        # Lowering the stock in the same submission is accepted.
        response = admin.post(url, self.item_data(world.helmet, [(row, 1)], '  H-1 '))
        assert response.status_code == 302, response.content.decode()
        world.helmet.refresh_from_db()
        assert world.helmet.serial_number == 'H-1'

    def test_item_page_rejects_raising_the_quantity_of_an_equipment(self, admin, drill):
        row = self.row(drill, 1)
        url = f'{self.ADMIN}inventory/{drill.pk}/change/'
        response = admin.post(url, self.item_data(drill, [(row, 2)], 'SN-001'))
        assert response.status_code == 200
        assert total_stock(drill) == 1

    def test_stock_page_rejects_the_second_unit(self, admin, drill):
        row = self.row(drill, 1)
        response = admin.post(f'{self.ADMIN}inventorystock/{row.pk}/change/', {
            'inventory': drill.pk, 'warehouse_type': 'CENTRAL', 'quantity': '2', 'site_location': '',
        })
        assert response.status_code == 200
        assert 'número de serie' in response.content.decode()
        assert total_stock(drill) == 1

    @pytest.mark.parametrize('page', ['stock', 'item'])
    def test_quantity_cannot_go_below_what_is_held(self, admin, world, page):
        row = self.row(world.helmet, 5, loaned_quantity=2, unserviceable_quantity=1)
        if page == 'stock':
            response = admin.post(f'{self.ADMIN}inventorystock/{row.pk}/change/', {
                'inventory': world.helmet.pk, 'warehouse_type': 'CENTRAL', 'quantity': '2',
                'site_location': '', 'loaned_quantity': '0',
            })
        else:
            response = admin.post(
                f'{self.ADMIN}inventory/{world.helmet.pk}/change/',
                self.item_data(world.helmet, [(row, 2)], ''),
            )
        assert response.status_code == 200
        assert 'No puede bajar de 3 (prestado: 2, inoperativo: 1).' in response.content.decode()
        row.refresh_from_db()
        assert (row.quantity, row.loaned_quantity) == (5, 2)


# ---------------------------------------------------------------------------
# Real concurrency (PostgreSQL only)
# ---------------------------------------------------------------------------

postgres_only = pytest.mark.skipif(
    connection.vendor != 'postgresql', reason='SQLite has no row locks.',
)


def run_in_threads(*callables):
    results = [None] * len(callables)
    barrier = threading.Barrier(len(callables))

    def worker(index, fn):
        try:
            barrier.wait(timeout=10)
            results[index] = fn()
        except Exception as exc:  # noqa: BLE001 - the test inspects the exception
            results[index] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(callables)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def entry_of(world, warehouse, *items):
    return lambda: movements.register_entry_batch(
        [{'inventory_id': item.pk, 'quantity': 1} for item in items],
        warehouse, None, 'PURCHASE', '', '', '', world.chief,
    )


@postgres_only
@pytest.mark.django_db(transaction=True)
class TestConcurrency:
    @pytest.fixture(autouse=True)
    def slow_check(self, monkeypatch):
        """Widen the window between counting and writing: without the lock both would pass."""
        import time

        real = serial_numbers.units_of

        def slow(*args, **kwargs):
            result = real(*args, **kwargs)
            time.sleep(0.3)
            return result

        monkeypatch.setattr(serial_numbers, 'units_of', slow)

    def test_two_entries_in_different_warehouses_leave_one_unit(self, world, drill):
        for warehouse in (world.central, world.a):
            InventoryStock.objects.create(
                inventory=drill, warehouse=warehouse, quantity=0,
                warehouse_type='CENTRAL' if warehouse == world.central else 'SITE',
                project=warehouse.project,
            )
        results = run_in_threads(
            entry_of(world, world.central, drill), entry_of(world, world.a, drill),
        )
        assert sum(isinstance(r, SerializedItemSingleUnit) for r in results) == 1, results
        assert total_stock(drill) == 1

    def test_crossed_batches_of_equipment_do_not_deadlock(self, world, drill):
        other = Inventory.objects.create(
            product_code='EQP-002', description='SIERRA', unit='UND', serial_number='SN-2',
        )
        results = run_in_threads(
            entry_of(world, world.central, drill, other), entry_of(world, world.a, other, drill),
        )
        assert sum(isinstance(r, SerializedItemSingleUnit) for r in results) == 1, results
        assert (total_stock(drill), total_stock(other)) == (1, 1)

    def test_setting_the_serial_against_an_entry(self, world):
        helmet = world.helmet
        load(world, world.central, helmet, 1)

        def set_serial():
            with transaction.atomic():
                item = serial_numbers.lock_item(helmet.pk)
                serial_numbers.ensure_serial_allowed(item, 'H-1')
                item.serial_number = 'H-1'
                item.save()

        results = run_in_threads(set_serial, entry_of(world, world.a, helmet))
        assert sum(isinstance(r, SerializedItemSingleUnit) for r in results) == 1, results
        helmet.refresh_from_db()
        assert not helmet.serial_number or total_stock(helmet) == 1

    def test_entries_without_serial_do_not_wait_for_the_item(self, world):
        """FOR KEY SHARE is compatible with itself: held by one entry, the other goes ahead."""
        held, release = threading.Event(), threading.Event()

        def holder():
            with transaction.atomic():
                assert serial_numbers.lock_for_new_units([world.helmet.pk]) == []
                held.set()
                release.wait(timeout=20)
            connections.close_all()

        thread = threading.Thread(target=holder)
        thread.start()
        try:
            assert held.wait(timeout=10)
            entry_of(world, world.a, world.helmet)()
            assert thread.is_alive() and not release.is_set()
        finally:
            release.set()
            thread.join()


# ---------------------------------------------------------------------------
# Reversal of a request delivery: the same units coming back
# ---------------------------------------------------------------------------

class TestDeliveryReversal:
    @pytest.fixture
    def delivery(self, db, project, requester, ops_rq):  # noqa: F811
        from apps.core.enums import RoleChoices, RQStatusChoices
        from apps.warehouse.services.scope import (
            get_central_warehouse,
            resolve_legacy_warehouse,
        )

        central = get_central_warehouse()
        store = resolve_legacy_warehouse('SITE', project)
        chief = make_user('s_chief', RoleChoices.LOGISTICS_CHIEF)
        keeper = make_user('s_central', RoleChoices.CENTRAL_WAREHOUSE)
        drill = make_inventory('EQP-RQ', 'Taladro de prueba', 'UND', serial_number='SN-RQ')
        movements.register_entry_batch(
            [{'inventory_id': drill.pk, 'quantity': Decimal('1')}],
            central, None, 'PURCHASE', '', '', '', chief,
        )
        ops_rq.status = RQStatusChoices.IN_STOCK
        ops_rq.save(update_fields=['status'])
        line = make_item(ops_rq, 1, quantity=1, inventory_item=drill, confirmed=True)
        return central, store, keeper, drill, ops_rq, line

    @pytest.mark.parametrize('to_site', [True, False], ids=['in_transit', 'consumed'])
    def test_the_reversal_brings_the_unit_back(self, delivery, to_site):
        central, store, keeper, drill, rq, line = delivery
        store.receives_request_deliveries = to_site
        store.save(update_fields=['receives_request_deliveries'])
        client = rq_client(keeper)
        url = f'{BASE}pending-requests/{rq.pk}/'
        delivered = client.post(
            f'{url}deliver/', {'lines': [{'request_item_id': line.pk, 'quantity': '1'}]}, format='json',
        )
        assert delivered.status_code == 201, delivered.content
        assert units(drill) == (1 if to_site else 0)
        dispatch_id = drill.movements.get(movement_type='EXIT').group.warehouse_dispatch.pk
        response = client.post(
            f'{url}deliveries/{dispatch_id}/reverse/', {'reason': 'Error de registro'}, format='json',
        )
        assert response.status_code in (200, 201), response.content
        assert (stock(central, drill), units(drill)) == (1, 1)


# ---------------------------------------------------------------------------
# Figures of every warehouse: only for who may read them all
# ---------------------------------------------------------------------------

class TestFiguresByScope:
    @pytest.fixture
    def scattered(self, world):
        """37 helmets in warehouses the keepers cannot all see."""
        load(world, world.b, world.helmet, 37)
        return world.helmet

    def patch(self, user, item):
        response = client_for(user).patch(f'{ITEMS}{item.pk}/', {'serial_number': 'X'}, format='json')
        assert_rejected(response)
        return response.data['detail']

    def test_setting_the_serial(self, world, scattered):
        assert 'en almacenes: 37' in self.patch(world.chief, scattered)
        detail = self.patch(world.central_keeper, scattered)
        assert '37' not in detail and 'ya tiene más de una unidad' in detail

    @pytest.mark.parametrize('user, store', [('central_keeper', 'central'), ('keeper_a', 'a')])
    def test_entry(self, world, drill, user, store):
        load(world, world.b, drill, 1)
        response = post_entry(getattr(world, user), getattr(world, store), drill)
        assert_rejected(response)
        assert 'en almacenes' not in response.data['detail']
        assert 'su unidad ya existe' in response.data['detail']
        logistics = post_entry(world.chief, world.a, drill)
        assert 'en almacenes: 1' in logistics.data['detail']

    def test_entry_of_two_of_a_new_equipment_does_not_say_it_exists(self, world, drill):
        response = post_entry(world.central_keeper, world.central, drill, '2')
        assert_rejected(response)
        assert 'solo puede ingresar 1 unidad entera' in response.data['detail']


@pytest.mark.parametrize('char', [
    '\u3164', '\uffa0', '\u115f', '\u1160', '\u2800',     # blank letters and symbols
    '\u034f', '\ufe0f', '\ue000', '\u2060',              # lone mark, selector, private use, format
], ids=lambda c: f'U+{ord(c):04X}')
def test_invisible_characters_are_refused_in_a_serial(char):
    with pytest.raises(ValueError):
        serial_numbers.normalize_serial_number(f'AB{char}1')


def test_a_serial_is_composed_so_equal_looking_ones_are_equal():
    assert serial_numbers.normalize_serial_number('Ñandu\u0301') == 'Ñandú'


# ---------------------------------------------------------------------------
# An equipment never leaves in fractions
# ---------------------------------------------------------------------------

class TestFractionalExits:
    @pytest.fixture
    def rq(self, world, ops_rq):  # noqa: F811
        """Unit M: only the serial makes the cable indivisible. Line 2 is a normal item."""
        from apps.core.enums import RQStatusChoices

        cable = world.cable
        load(world, world.central, cable, 1)
        load(world, world.central, world.helmet, 5)
        cable.serial_number = 'C-1'
        cable.save()
        ops_rq.status = RQStatusChoices.IN_STOCK
        ops_rq.save(update_fields=['status'])
        first = make_item(ops_rq, 1, quantity='0.5', unit='M', inventory_item=cable, confirmed=True)
        second = make_item(ops_rq, 2, quantity='2', inventory_item=world.helmet, confirmed=True)
        return ops_rq, first, second

    def test_delivery_reports_the_line_and_writes_nothing(self, world, rq):
        ops, first, second = rq
        response = client_for(world.central_keeper).post(
            f'{BASE}pending-requests/{ops.pk}/deliver/',
            {'lines': [
                {'request_item_id': first.pk, 'quantity': '0.5'},
                {'request_item_id': second.pk, 'quantity': '2'},
            ]}, format='json',
        )
        assert response.status_code == 409, response.content
        data = response.json()
        assert data['code'] == 'DELIVERY_LINES_INVALID'
        assert [(p['line_number'], p['code']) for p in data['lines']] == [
            (1, 'SERIAL_QUANTITY_NOT_INTEGER'),
        ]
        assert (stock(world.central, world.cable), stock(world.central, world.helmet)) == (1, 5)

    def test_automatic_dispatch_sends_the_other_lines(self, world, rq):
        from apps.rq.models import ActivityLog

        ops, _first, _second = rq
        response = client_for(world.central_keeper).post(
            f'/api/v1/requests/{ops.pk}/action/',
            {'action': 'DISPATCHED', 'acting_role': 'CENTRAL_WAREHOUSE'}, format='json',
        )
        assert response.status_code == 200, response.content
        ops.refresh_from_db()
        assert ops.status == 'DISPATCHED_TO_SITE'
        assert (stock(world.central, world.cable), stock(world.central, world.helmet)) == (1, 3)
        log = ActivityLog.objects.get(request=ops, action='STOCK_DISCREPANCY')
        assert 'línea 1 (TRF-002)' in log.detail and 'solo sale entero' in log.detail

    def test_the_exit_service_is_the_safety_net(self, world, rq):
        with pytest.raises(ValueError, match='salir entero'):
            movements.register_exit_batch(
                [{'inventory_id': world.cable.pk, 'quantity': '0.5'}], world.central, None,
                'PROJECT', 'Frente', None, None, '', world.chief,
            )

    def test_import_skips_the_row_with_a_readable_problem(self, world, drill):
        load(world, world.central, drill, 1)
        data = build_workbook(
            catalog=[catalog_row(drill.product_code, drill.description, 'M')],
            entries=[], exits=[exit_row(drill.product_code, 0.5, 'Persona de Prueba')],
        )
        drill.unit = 'M'
        drill.save()
        plan = TestImport().plan(data)
        problem = [p for p in plan.problems if p.code == 'SERIE_SALIDA_FRACCIONADA']
        assert len(problem) == 1 and 'EQP-001' in problem[0].message
        assert not plan.exit_groups
        TestImport().confirm(world.chief, data)
        assert stock(world.central, drill) == 1


# ---------------------------------------------------------------------------
# Admin: no lock cycle with an exit in flight
# ---------------------------------------------------------------------------

@postgres_only
@pytest.mark.django_db(transaction=True)
def test_admin_asks_to_retry_while_a_movement_holds_the_stock(client, superuser, world, drill):
    load(world, world.central, drill, 1)
    row = InventoryStock.objects.get(inventory=drill)
    client.force_login(superuser)
    held, release = threading.Event(), threading.Event()

    def holder():
        with transaction.atomic():
            InventoryStock.objects.select_for_update().get(pk=row.pk)
            held.set()
            release.wait(timeout=20)
        connections.close_all()

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert held.wait(timeout=10)
        response = client.post(
            f'{TestAdmin.ADMIN}inventory/{drill.pk}/change/',
            TestAdmin().item_data(drill, [(row, 1)], 'SN-001'),
        )
        assert response.status_code == 200
        assert 'Hay un movimiento de este ítem en curso' in response.content.decode()
    finally:
        release.set()
        thread.join()
