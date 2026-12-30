"""
SYSPCC-048: what the Central hands out for a request enters the warehouse of the project, only
when that warehouse has ``receives_request_deliveries`` on. Off (the default): nothing changes.

All names are invented.
"""
import io
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.db import connection
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook
from pypdf import PdfReader

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.core.models import Project
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    adm_rq,
    client_for,
    make_inventory,
    make_item,
    make_request,
    make_user,
    ops_rq,
)
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
    WarehouseDispatch,
    WarehouseTransfer,
)
from apps.warehouse.services import movements, rq_fulfillment, transfers
from apps.warehouse.services.dispatch_totals import net_dispatched_by_item
from apps.warehouse.services.scope import (
    get_central_warehouse,
    resolve_legacy_warehouse,
    stock_rows_q,
)

pytestmark = pytest.mark.django_db

API = '/api/v1/warehouse/'


def deliver_url(rq):
    return f'{API}pending-requests/{rq.pk}/deliver/'


def picking_url(rq):
    return f'{API}pending-requests/{rq.pk}/picking/'


def reverse_url(rq, dispatch_id):
    return f'{API}pending-requests/{rq.pk}/deliveries/{dispatch_id}/reverse/'


def payload(*lines):
    return {'lines': [{'request_item_id': item.pk, 'quantity': str(q)} for item, q in lines]}


def stock(warehouse, product) -> Decimal:
    rows = InventoryStock.objects.filter(stock_rows_q([warehouse]), inventory=product)
    return sum((row.quantity for row in rows), Decimal('0'))


def switch(store, value=True):
    store.receives_request_deliveries = value
    store.save(update_fields=['receives_request_deliveries'])


@pytest.fixture
def world(db, project, requester, ops_rq):
    """OPS request IN_STOCK with two lines (10 helmets, 4 m of cable); Central holds 100 of each."""
    central = get_central_warehouse()
    store = resolve_legacy_warehouse('SITE', project)
    chief = make_user('w48_chief', RoleChoices.LOGISTICS_CHIEF)
    helmet = make_inventory('W48-001', 'Casco de prueba', 'UND')
    cable = make_inventory('W48-002', 'Cable de prueba', 'M')
    movements.register_entry_batch(
        [{'inventory_id': p.pk, 'quantity': Decimal('100')} for p in (helmet, cable)],
        central, None, 'PURCHASE', '', '', '', chief,
    )
    ops_rq.status = RQStatusChoices.IN_STOCK
    ops_rq.save(update_fields=['status'])
    return SimpleNamespace(
        central=central, store=store, chief=chief, helmet=helmet, cable=cable, rq=ops_rq,
        requester=requester, project=project,
        line1=make_item(ops_rq, 1, quantity=10, inventory_item=helmet, confirmed=True),
        line2=make_item(ops_rq, 2, quantity=4, unit='M', inventory_item=cable, confirmed=True),
        keeper=make_user('w48_central', RoleChoices.CENTRAL_WAREHOUSE),
        site_keeper=make_user('w48_site', RoleChoices.SITE_WAREHOUSE, project=project),
    )


def deliver(world, *lines, expect=201):
    response = client_for(world.keeper).post(deliver_url(world.rq), payload(*lines), format='json')
    assert response.status_code == expect, response.content
    return response.json()


def dispatch(world):
    """The workflow action that dispatches the remainder automatically."""
    WorkflowEngine(world.rq, world.keeper, RoleChoices.CENTRAL_WAREHOUSE).execute('DISPATCHED')
    world.rq.refresh_from_db()


def receive(world, transfer, quantities: dict, **extra):
    body = {
        'items': [
            {'inventory': pk, 'quantity_received': str(q)} for pk, q in quantities.items()
        ],
        **extra,
    }
    return client_for(world.site_keeper).post(
        f'{API}transfers/{transfer.pk}/receive/', body, format='json',
    )


def reverse(world, dispatch_id):
    return client_for(world.keeper).post(
        reverse_url(world.rq, dispatch_id), {'reason': 'Entrega mal registrada'}, format='json',
    )


def snapshot(rq):
    """What a delivery writes, without ids, numbers nor times."""
    moves = [
        (m.movement_type, m.inventory.product_code, m.quantity, m.warehouse, m.warehouse_obj.code,
         m.project_id, m.destination_type, m.destination_detail, m.source_type, m.notes,
         m.group.notes, m.requested_by_id, m.guide_number == m.group.internal_guide_number)
        for m in InventoryMovement.objects.filter(movement_type='EXIT')
        .select_related('inventory', 'warehouse_obj', 'group').order_by('pk')
    ]
    documents = [
        (d.origin, d.origin_warehouse.code, d.destination_project_id, d.destination_department_id,
         d.notes, d.dispatch_number == d.movement_group.group_number,
         d.dispatch_guide_number == d.movement_group.internal_guide_number,
         sorted((i.request_item_id, i.quantity_dispatched) for i in d.items.all()))
        for d in WarehouseDispatch.objects.filter(request=rq).order_by('pk')
    ]
    return moves, documents


# ════════════════════════════ switch off: nothing changes ════════════════════════════

class TestSwitchOff:
    def test_the_switch_is_off_by_default(self, world):
        assert Warehouse.objects.get(pk=world.store.pk).receives_request_deliveries is False
        assert world.central.receives_request_deliveries is False

    @pytest.mark.parametrize('how', ['manual', 'automatic'])
    def test_a_delivery_is_consumption_exactly_as_before(self, world, how):
        if how == 'manual':
            body = deliver(world, (world.line1, 3))
            assert body['transfer'] is None
            assert body['picking']['delivery_destination'] == {'mode': 'CONSUMPTION'}
            quantities = [(world.line1, Decimal('3'))]
            group_notes = f'Entrega RQ {world.rq.rq_number}'
            notes = f'Entrega por tandas RQ {world.rq.rq_number}'
        else:
            dispatch(world)
            quantities = [(world.line1, Decimal('10')), (world.line2, Decimal('4'))]
            group_notes = f'Despacho automático RQ {world.rq.rq_number}'
            notes = f'Despacho automático desde workflow RQ {world.rq.rq_number}'

        moves, documents = snapshot(world.rq)
        assert moves == [
            ('EXIT', line.inventory_item.product_code, quantity, 'CENTRAL', 'CENTRAL', None,
             'PROJECT', world.project.name, '', f'RQ {world.rq.rq_number} · línea {line.line_number}',
             group_notes, world.requester.pk, True)
            for line, quantity in quantities
        ]
        assert documents == [(
            'CENTRAL', 'CENTRAL', world.project.pk, None, notes, True, True,
            sorted((line.pk, quantity) for line, quantity in quantities),
        )]
        assert not WarehouseTransfer.objects.exists()
        assert stock(world.store, world.helmet) == 0

    def test_without_project_warehouse(self, world):
        world.store.delete()
        assert deliver(world, (world.line1, 3))['transfer'] is None
        assert not WarehouseTransfer.objects.exists()

    def test_inactive_warehouse_with_the_switch_on(self, world):
        switch(world.store)
        world.store.is_active = False
        world.store.save(update_fields=['is_active'])
        body = deliver(world, (world.line1, 3))
        assert body['transfer'] is None
        assert body['picking']['delivery_destination'] == {'mode': 'CONSUMPTION'}

    def test_administrative_request_with_a_project_is_consumption(self, world, adm_rq):
        switch(world.store)
        adm_rq.project = world.project
        adm_rq.status = RQStatusChoices.IN_STOCK
        adm_rq.save(update_fields=['project', 'status'])
        item = make_item(adm_rq, 1, quantity=2, inventory_item=world.helmet, confirmed=True)
        response = client_for(world.keeper).post(
            deliver_url(adm_rq), payload((item, 2)), format='json',
        )
        assert response.status_code == 201
        assert response.json()['transfer'] is None
        assert not WarehouseTransfer.objects.exists()


# ════════════════════════════ switch on: the delivery travels ════════════════════════════

class TestDeliveryAsTransfer:
    @pytest.fixture(autouse=True)
    def on(self, world):
        switch(world.store)

    def test_each_batch_is_a_transfer_with_the_same_guide_and_one_discount(self, world):
        notice = client_for(world.keeper).get(picking_url(world.rq)).json()['delivery_destination']
        assert notice == {'mode': 'TRANSFER', 'warehouse': {
            'id': world.store.pk, 'code': world.store.code, 'name': world.store.name,
            'kind': 'PROJECT',
        }}

        first = deliver(world, (world.line1, 3), (world.line2, 4))
        second = deliver(world, (world.line1, 7))

        one, two = WarehouseTransfer.objects.order_by('pk')
        assert first['transfer'] == {
            'id': one.pk, 'transfer_number': one.transfer_number, 'status': 'IN_TRANSIT',
            'status_display': 'En tránsito', 'destination': notice['warehouse'],
        }
        assert second['transfer']['id'] == two.pk
        for body, transfer in ((first, one), (second, two)):
            assert transfer.request_id == world.rq.pk
            assert transfer.origin_id == world.central.pk and transfer.created_by == world.keeper
            assert body['delivery']['dispatch_guide_number'] == transfer.out_group.internal_guide_number
            assert body['delivery']['movement_group_id'] == transfer.out_group_id
        assert sorted(one.items.values_list('inventory_id', 'quantity_sent')) == sorted(
            [(world.helmet.pk, Decimal('3')), (world.cable.pk, Decimal('4'))])
        assert list(two.items.values_list('quantity_sent', flat=True)) == [Decimal('7')]
        # One vale and one guide per batch, one discount, nothing on site until reception.
        assert MovementGroup.objects.filter(movement_type='EXIT').count() == 2
        assert stock(world.central, world.helmet) == 90
        assert stock(world.store, world.helmet) == 0
        world.rq.refresh_from_db()
        assert world.rq.status == RQStatusChoices.IN_STOCK
        assert second['picking']['summary']['complete'] == 2

    def test_automatic_dispatch(self, world):
        dispatch(world)
        assert world.rq.status == RQStatusChoices.DISPATCHED_TO_SITE
        transfer = WarehouseTransfer.objects.get()
        assert transfer.request_id == world.rq.pk and transfer.created_by == world.keeper
        assert transfer.out_group.internal_guide_number == (
            WarehouseDispatch.objects.get().dispatch_guide_number)
        assert stock(world.central, world.helmet) == 90

    def test_two_lines_of_one_item_are_one_transfer_line(self, world):
        extra = make_item(world.rq, 3, quantity=5, inventory_item=world.helmet, confirmed=True)
        deliver(world, (world.line1, 2), (extra, 5))
        transfer = WarehouseTransfer.objects.get()
        assert list(transfer.items.values_list('quantity_sent', flat=True)) == [Decimal('7')]
        assert transfer.out_group.movements.count() == 2
        assert WarehouseDispatch.objects.get().items.count() == 2

    @pytest.mark.parametrize('received, difference', [('10', False), ('8', True)])
    def test_reception_and_the_request_advances_on_its_own(self, world, received, difference):
        dispatch(world)
        transfer = WarehouseTransfer.objects.get()
        response = receive(
            world, transfer, {world.helmet.pk: received, world.cable.pk: '4'},
            **({'note': 'Faltan dos'} if difference else {}),
        )
        assert response.status_code == 200, response.content
        assert response.json()['status'] == (
            'RECEIVED_WITH_DIFFERENCE' if difference else 'RECEIVED')
        assert stock(world.store, world.helmet) == Decimal(received)
        assert f'RQ {world.rq.rq_number}.' in MovementGroup.objects.get(movement_type='ENTRY', warehouse_obj=world.store).notes
        world.rq.refresh_from_db()
        assert world.rq.status == RQStatusChoices.DISPATCHED_TO_SITE      # reception moves nothing
        WorkflowEngine(world.rq, world.site_keeper, RoleChoices.SITE_WAREHOUSE).execute(
            'WAREHOUSE_RECORDS_UPDATED')
        world.rq.refresh_from_db()
        assert world.rq.status == RQStatusChoices.DELIVERED

    def test_the_request_advances_before_the_reception(self, world):
        dispatch(world)
        WorkflowEngine(world.rq, world.site_keeper, RoleChoices.SITE_WAREHOUSE).execute(
            'WAREHOUSE_RECORDS_UPDATED')
        transfer = WarehouseTransfer.objects.get()
        assert transfer.status == 'IN_TRANSIT'
        assert receive(world, transfer, {world.helmet.pk: '10', world.cable.pk: '4'}).status_code == 200

    def test_fractions_of_a_whole_piece_unit_can_be_received_as_sent(self, world):
        deliver(world, (world.line1, '2.5'))
        transfer = WarehouseTransfer.objects.get()
        assert receive(world, transfer, {world.helmet.pk: '1.5'}, note='x').status_code == 400
        assert receive(world, transfer, {world.helmet.pk: '2.5'}).status_code == 200

    def test_switching_in_the_middle_of_a_request(self, world):
        switch(world.store, False)
        first = deliver(world, (world.line1, 2))
        switch(world.store)
        second = deliver(world, (world.line1, 3))
        switch(world.store, False)
        third = deliver(world, (world.line1, 1))
        assert first['transfer'] is None and third['transfer'] is None
        assert WarehouseTransfer.objects.get().pk == second['transfer']['id']
        switch(world.store)
        dispatch(world)
        assert list(WarehouseTransfer.objects.order_by('pk').last().items.values_list(
            'quantity_sent', flat=True).order_by('quantity_sent')) == [Decimal('4'), Decimal('4')]
        for delivery in (third, second, first):
            world.rq.status = RQStatusChoices.IN_STOCK
            world.rq.save(update_fields=['status'])
            assert reverse(world, delivery['delivery']['id']).status_code == 201
        # The automatic dispatch (4 helmets as transfer) is what stays out of the Central.
        assert stock(world.central, world.helmet) == 96
        assert stock(world.store, world.helmet) == 0
        assert WarehouseTransfer.objects.filter(status='CANCELLED').count() == 1

    def test_stock_invariant_and_guides_mixed_with_other_movements(self, world):
        def total():
            in_transit = sum(
                (line.quantity_sent for t in WarehouseTransfer.objects.filter(status='IN_TRANSIT')
                 for line in t.items.filter(inventory=world.helmet)), Decimal('0'))
            return stock(world.central, world.helmet) + stock(world.store, world.helmet) + in_transit

        deliver(world, (world.line1, 2))
        other = client_for(world.chief).post(f'{API}transfers/', {
            'origin': world.central.pk, 'destination': world.store.pk,
            'items': [{'inventory': world.helmet.pk, 'quantity': '2'}],
        }, format='json')
        assert other.status_code == 201, other.content      # same lines: not a duplicate of the RQ one
        assert other.json()['request'] is None
        assert total() == 100
        linked = WarehouseTransfer.objects.get(request=world.rq)
        assert receive(world, linked, {world.helmet.pk: '2'}).status_code == 200
        movements.register_exit_batch(
            [{'inventory_id': world.helmet.pk, 'quantity': Decimal('1')}], world.store, None,
            'EMPLOYEE', 'Trabajador de prueba', None, None, '', world.chief,
        )
        assert total() == 99
        guides = sorted(MovementGroup.objects.filter(movement_type='EXIT')
                        .values_list('internal_guide_number', flat=True))
        numbers = [int(g.rsplit('-', 1)[1]) for g in guides]
        assert numbers == list(range(numbers[0], numbers[0] + 3))


# ════════════════════════════ reversal and cancellation ════════════════════════════

class TestReversal:
    @pytest.fixture
    def sent(self, world):
        switch(world.store)
        body = deliver(world, (world.line1, 3))
        return body['delivery']['id'], WarehouseTransfer.objects.get()

    def test_in_transit_the_transfer_is_cancelled_with_it(self, world, sent):
        dispatch_id, transfer = sent
        response = reverse(world, dispatch_id)
        assert response.status_code == 201
        assert response.json()['picking']['delivery_destination']['mode'] == 'TRANSFER'
        transfer.refresh_from_db()
        assert transfer.status == 'CANCELLED' and transfer.cancelled_by == world.keeper
        assert transfer.cancel_reason == 'Entrega mal registrada'
        assert transfer.cancel_group == WarehouseDispatch.objects.get(reverses=dispatch_id).movement_group
        assert stock(world.central, world.helmet) == 100        # returned once
        late = receive(world, transfer, {world.helmet.pk: '3'})
        assert late.status_code == 409 and late.json()['code'] == 'TRANSFER_NOT_IN_TRANSIT'
        assert stock(world.store, world.helmet) == 0

    @pytest.mark.parametrize('received', ['3', '1', '0'])
    def test_after_the_reception_it_cannot_be_reversed(self, world, sent, received):
        dispatch_id, transfer = sent
        assert receive(world, transfer, {world.helmet.pk: received}, note='nota').status_code == 200
        response = reverse(world, dispatch_id)
        assert response.status_code == 409
        assert response.json()['code'] == 'DELIVERY_ALREADY_RECEIVED'
        assert 'traslado' in response.json()['detail']
        assert WarehouseDispatch.objects.count() == 1
        assert stock(world.central, world.helmet) == 97

    def test_it_cannot_be_cancelled_from_transfers(self, world, sent):
        _, transfer = sent
        client = client_for(world.chief)
        assert client.get(f'{API}transfers/{transfer.pk}/').json()['can_cancel'] is False
        response = client.post(
            f'{API}transfers/{transfer.pk}/cancel/', {'reason': 'No salió'}, format='json')
        assert response.status_code == 409
        assert response.json()['code'] == 'TRANSFER_LINKED_TO_REQUEST'
        assert stock(world.central, world.helmet) == 97

    def test_a_failure_while_cancelling_leaves_nothing_reversed(self, world, sent, monkeypatch):
        dispatch_id, transfer = sent

        def boom(**kwargs):
            raise RuntimeError('fallo inducido')

        monkeypatch.setattr(transfers, 'cancel_with_delivery', boom)
        assert reverse(world, dispatch_id).status_code == 500
        transfer.refresh_from_db()
        assert transfer.status == 'IN_TRANSIT' and WarehouseDispatch.objects.count() == 1
        assert stock(world.central, world.helmet) == 97


class TestAtomicity:
    @pytest.fixture(autouse=True)
    def broken_transfer(self, world, monkeypatch):
        switch(world.store)

        def boom(**kwargs):
            raise RuntimeError('fallo inducido')

        monkeypatch.setattr(transfers, 'register_request_transfer', boom)

    def assert_nothing_left(self, world):
        assert not WarehouseTransfer.objects.exists() and not WarehouseDispatch.objects.exists()
        assert not MovementGroup.objects.filter(movement_type='EXIT').exists()
        assert stock(world.central, world.helmet) == 100

    def test_manual_delivery(self, world):
        deliver(world, (world.line1, 3), expect=500)
        self.assert_nothing_left(world)

    def test_automatic_dispatch_is_best_effort(self, world):
        dispatch(world)
        assert world.rq.status == RQStatusChoices.DISPATCHED_TO_SITE
        self.assert_nothing_left(world)
        assert world.rq.activity_logs.filter(action='STOCK_DISCREPANCY').exists()


# ════════════════════════════ API: switch, lists, visibility ════════════════════════════

class TestSwitchApi:
    def url(self, warehouse):
        return f'{API}warehouses/{warehouse.pk}/'

    def test_list_and_detail_expose_it_and_the_chief_changes_it(self, world):
        client = client_for(world.chief)
        rows = client.get(f'{API}warehouses/').json()['results']
        assert {r['receives_request_deliveries'] for r in rows} == {False}
        response = client.patch(
            self.url(world.store), {'receives_request_deliveries': True}, format='json')
        assert response.status_code == 200
        assert response.json()['receives_request_deliveries'] is True
        renamed = client.patch(self.url(world.store), {'name': 'Otro nombre'}, format='multipart')
        assert renamed.json()['receives_request_deliveries'] is True

    @pytest.mark.parametrize('role', [
        RoleChoices.LOGISTICS_SUPERVISOR, RoleChoices.LOGISTICS_COORDINATOR,
        RoleChoices.CENTRAL_WAREHOUSE, RoleChoices.SITE_WAREHOUSE, RoleChoices.REQUESTER,
    ])
    def test_only_the_chief(self, world, role):
        user = make_user(f'w48_{role.lower()}', role, project=world.project)
        response = client_for(user).patch(
            self.url(world.store), {'receives_request_deliveries': True}, format='json')
        assert response.status_code == 403
        world.store.refresh_from_db()
        assert world.store.receives_request_deliveries is False

    @pytest.mark.parametrize('value', [True, False])
    @pytest.mark.parametrize('legacy', ['CENTRAL', 'SITE', 'OFFICE'])
    def test_only_project_warehouses(self, world, value, legacy):
        other = resolve_legacy_warehouse(legacy)
        response = client_for(world.chief).patch(
            self.url(other), {'receives_request_deliveries': value}, format='json')
        assert response.status_code == 400
        assert response.json()['code'] == 'REQUEST_DELIVERIES_PROJECT_ONLY'


class TestReads:
    @pytest.fixture(autouse=True)
    def sent(self, world):
        switch(world.store)
        deliver(world, (world.line1, 3))
        world.transfer = WarehouseTransfer.objects.get()

    def test_transfers_show_and_filter_the_request(self, world):
        client = client_for(world.site_keeper)
        ref = {'id': world.rq.pk, 'request_number': world.rq.rq_number}
        listed = client.get(f'{API}transfers/', {'request': world.rq.pk}).json()['results']
        assert [(row['id'], row['request'], row['can_cancel'], row['can_receive']) for row in listed] == [
            (world.transfer.pk, ref, False, True)]
        assert client.get(f'{API}transfers/{world.transfer.pk}/').json()['request'] == ref
        assert client.get(f'{API}transfers/', {'request': world.rq.pk + 999}).json()['count'] == 0
        def exported(request_id):
            response = client.get(f'{API}transfers/export/', {'request': request_id})
            assert response.status_code == 200
            return load_workbook(io.BytesIO(response.content)).active.max_row

        assert exported(world.rq.pk) == exported(world.rq.pk + 999) + 1
        for bad in ('abc', '-1', '9' * 30):
            assert client.get(f'{API}transfers/', {'request': bad}).status_code == 400

    def test_another_project_keeper_reaches_nothing(self, world):
        other = Project.objects.create(code='W48-B', name='Otra obra')
        resolve_legacy_warehouse('SITE', other)
        outsider = make_user('w48_outsider', RoleChoices.SITE_WAREHOUSE, project=other)
        client = client_for(outsider)
        assert client.get(f'{API}transfers/', {'request': world.rq.pk}).json()['count'] == 0
        assert client.get(f'{API}transfers/{world.transfer.pk}/').status_code == 404
        response = client.post(
            f'{API}transfers/{world.transfer.pk}/receive/',
            {'items': [{'inventory': world.helmet.pk, 'quantity_received': '3'}]}, format='json')
        assert response.status_code == 404
        assert client.get(f'/api/v1/requests/{world.rq.pk}/').status_code == 404

    def test_the_kardex_says_it_is_a_transfer(self, world):
        client = client_for(world.chief)
        row = client.get(f'{API}movements/', {'transfers': 'true', 'page': 1}).json()['results'][0]
        assert row['movement_type_display'] == 'Traslado enviado'
        assert row['transfer']['kind'] == 'SENT'
        summary = client.get(
            f'{API}inventory/movement-summary/', {'warehouse': world.central.pk, 'search': 'W48-001'},
        ).json()['results'][0]
        assert summary['transfers_sent'] == 3.0

    def test_the_guide_serves_delivery_and_transfer(self, world):
        response = client_for(world.site_keeper).get(
            f'{API}transfers/{world.transfer.pk}/guide-pdf/')
        text = ' '.join(
            ' '.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages).split())
        for expected in (world.rq.rq_number, world.store.name, world.transfer.transfer_number,
                         world.transfer.out_group.internal_guide_number):
            assert expected in text

    def test_request_detail_lists_its_site_transfers(self, world):
        url = f'/api/v1/requests/{world.rq.pk}/'
        rows = client_for(world.requester).get(url).json()['site_transfers']
        assert rows == [{
            'id': world.transfer.pk, 'transfer_number': world.transfer.transfer_number,
            'guide_number': world.transfer.out_group.internal_guide_number,
            'status': 'IN_TRANSIT', 'status_display': 'En tránsito',
            'destination_name': world.store.name, 'sent_at': rows[0]['sent_at'],
            'received_at': None, 'has_difference': False, 'resolution': None, 'missing_units': None,
        }]
        assert rows[0]['sent_at']
        receive(world, world.transfer, {world.helmet.pk: '2'}, note='Falta uno')
        row = client_for(world.requester).get(url).json()['site_transfers'][0]
        assert row['has_difference'] is True and row['received_at']
        stranger = make_user('w48_stranger', RoleChoices.REQUESTER)
        assert client_for(stranger).get(url).status_code == 404

    def test_request_detail_warns_where_the_delivery_goes(self, world):
        url = f'/api/v1/requests/{world.rq.pk}/'
        client = client_for(world.requester)
        notice = client.get(url).json()['delivery_destination']
        assert notice == client_for(world.keeper).get(
            picking_url(world.rq)).json()['delivery_destination']
        assert set(notice) == {'mode', 'warehouse'}
        assert set(notice['warehouse']) == {'id', 'code', 'name', 'kind'}
        switch(world.store, False)
        assert client.get(url).json()['delivery_destination'] == {'mode': 'CONSUMPTION'}
        listed = client.get('/api/v1/requests/').json()['results'][0]
        assert 'delivery_destination' not in listed and 'site_transfers' not in listed

    def test_no_query_per_transfer(self, world):
        url = f'/api/v1/requests/{world.rq.pk}/'
        client, chief = client_for(world.requester), client_for(world.chief)

        def count(who, target):
            with CaptureQueriesContext(connection) as captured:
                assert who.get(target).status_code == 200
            return len(captured)

        targets = [(client, url), (chief, f'{API}transfers/'), (chief, f'{API}movements/')]
        before = [count(who, target) for who, target in targets]
        for _ in range(3):
            deliver(world, (world.line1, 1))
            WarehouseDispatch.objects.update(dispatched_by=world.chief)    # past the double-submit
        assert [count(who, target) for who, target in targets] == before


class TestStockAvailability:
    def rows(self, world):
        response = client_for(world.chief).get(f'/api/v1/requests/{world.rq.pk}/stock-availability/')
        assert response.status_code == 200
        return response.json()['items']

    def test_informative_stock_of_the_project_warehouse(self, world):
        before = self.rows(world)
        assert [r['project_warehouse_stock'] for r in before] == ['0.000', '0.000']
        movements.register_entry_batch(
            [{'inventory_id': world.helmet.pk, 'quantity': Decimal('50')}],
            world.store, None, 'PURCHASE', '', '', '', world.chief,
        )
        after = self.rows(world)
        assert [r['project_warehouse_stock'] for r in after] == ['50.000', '0.000']
        for key in ('coverage', 'available_central', 'available_net', 'shortfall'):
            assert [r[key] for r in after] == [r[key] for r in before]

    def test_null_without_an_active_warehouse(self, world):
        world.store.is_active = False
        world.store.save(update_fields=['is_active'])
        assert [r['project_warehouse_stock'] for r in self.rows(world)] == [None, None]


# ════════════════════════════ switch off: reversal as before ════════════════════════════

def test_reversal_with_the_switch_off_is_the_same_as_before(world):
    body = deliver(world, (world.line1, 3))
    assert reverse(world, body['delivery']['id']).status_code == 201
    original, reversal = WarehouseDispatch.objects.order_by('pk')
    assert reversal.reverses == original
    assert reversal.notes == f'Reversa de la entrega {original.dispatch_number}. Motivo: Entrega mal registrada'
    entry = reversal.movement_group
    assert (entry.movement_type, entry.source_type, entry.warehouse, entry.project_id) == (
        'ENTRY', 'RETURN', 'CENTRAL', None)
    assert stock(world.central, world.helmet) == 100 and stock(world.store, world.helmet) == 0
    assert not WarehouseTransfer.objects.exists()
    again = reverse(world, original.pk)
    assert again.status_code == 409 and again.json()['code'] == 'ALREADY_REVERSED'
    world.rq.status = RQStatusChoices.DISPATCHED_TO_SITE
    world.rq.save(update_fields=['status'])
    late = reverse(world, original.pk)
    assert late.status_code == 409 and late.json()['code'] == 'RQ_NOT_REVERSIBLE_STATE'


# ════════════════════════════ settling a difference ════════════════════════════

def resolve(world, transfer, action, **extra):
    return client_for(world.chief).post(
        f'{API}transfers/{transfer.pk}/resolve-difference/',
        {'action': action, 'note': 'Conciliado en obra', **extra}, format='json',
    )


def delivered(world, item):
    return net_dispatched_by_item([item.pk]).get(item.pk, Decimal('0'))


def history(world):
    return list(world.rq.activity_logs.filter(action='TRANSFER_DIFFERENCE_SETTLED'))


def detail_rows(world):
    return client_for(world.requester).get(f'/api/v1/requests/{world.rq.pk}/').json()['site_transfers']


@pytest.fixture
def short(world):
    """10 helmets and 4 m of cable sent as a transfer, 8 helmets received."""
    switch(world.store)
    body = deliver(world, (world.line1, 10), (world.line2, 4))
    transfer = WarehouseTransfer.objects.get()

    def receive_short(helmets='8', cable='4'):
        response = receive(
            world, transfer, {world.helmet.pk: helmets, world.cable.pk: cable}, note='Faltan')
        assert response.status_code == 200, response.content
        transfer.refresh_from_db()
        return transfer

    return SimpleNamespace(
        dispatch_id=body['delivery']['id'], transfer=transfer, receive=receive_short)


class TestSettlingALinkedDifference:
    @pytest.mark.parametrize('received, missing', [('8', '2'), ('0', '10')])
    def test_returning_reduces_what_was_delivered_and_it_can_be_sent_again(
        self, world, short, received, missing,
    ):
        transfer = short.receive(helmets=received)
        response = resolve(world, transfer, 'RETURN_TO_ORIGIN')
        assert response.status_code == 200, response.content
        assert response.json()['request_delivery_adjusted'] is True
        assert response.json()['request_delivery_message']

        assert delivered(world, world.line1) == Decimal(received)
        assert delivered(world, world.line2) == 4
        assert stock(world.central, world.helmet) == 90 + Decimal(missing)
        picking = client_for(world.keeper).get(picking_url(world.rq)).json()
        row = picking['items'][0]
        assert Decimal(row['remaining']) == Decimal(missing)
        assert row['status'] == ('PENDING' if received == '0' else 'PARTIAL')
        original, partial = picking['deliveries']
        assert partial['is_reversal'] and partial['reverses'] == original['id']
        assert original['can_reverse'] is False and original['reversed_by'] is None
        assert original['transfer']['status'] == 'RECEIVED_WITH_DIFFERENCE'
        assert partial['transfer'] is None

        [log] = history(world)
        assert transfer.transfer_number in log.detail and f'faltó {missing}' in log.detail
        [row] = detail_rows(world)
        assert (row['resolution'], row['missing_units']) == ('RETURN_TO_ORIGIN', f'{missing}.000')

        # The Master keeps the delivery as a live one (only part of it came back).
        master = client_for(world.chief).get('/api/v1/request-master/', {'request': world.rq.pk})
        assert master.status_code == 200, master.content
        line = next(r for r in master.json()['results'] if r['line_number'] == 1)
        assert Decimal(str(line['quantity_attended'])) == Decimal(received)
        dispatch = WarehouseDispatch.objects.get(pk=short.dispatch_id)
        assert (dispatch.dispatch_guide_number in line['guides']) is (received != '0')
        assert (line['last_delivery_date'] is not None) is (received != '0')

        again = deliver(world, (world.line1, missing))
        assert again['transfer']['status'] == 'IN_TRANSIT'
        assert delivered(world, world.line1) == 10
        blocked = reverse(world, short.dispatch_id)
        assert blocked.json()['code'] == 'DELIVERY_ALREADY_RECEIVED'
        assert 'ya fue conciliada' in blocked.json()['detail']

    def test_writing_off_leaves_the_request_alone(self, world, short):
        transfer = short.receive()
        response = resolve(world, transfer, 'WRITE_OFF')
        assert response.status_code == 200
        assert response.json()['request_delivery_adjusted'] is False
        assert 'baja' in response.json()['request_delivery_message']
        assert delivered(world, world.line1) == 10 and stock(world.central, world.helmet) == 90
        assert WarehouseDispatch.objects.count() == 1
        assert len(history(world)) == 1
        assert detail_rows(world)[0]['resolution'] == 'WRITE_OFF'

    @pytest.mark.parametrize('rq_status', ['DISPATCHED_TO_SITE', 'DELIVERED', 'CANCELLED'])
    def test_the_stock_always_returns_even_if_the_request_is_closed_to_changes(
        self, world, short, rq_status,
    ):
        transfer = short.receive()
        world.rq.status = rq_status
        world.rq.save(update_fields=['status'])
        response = resolve(world, transfer, 'RETURN_TO_ORIGIN')
        assert response.status_code == 200, response.content
        assert response.json()['request_delivery_adjusted'] is False
        assert 'ya no admite' in response.json()['request_delivery_message']
        assert stock(world.central, world.helmet) == 92
        assert delivered(world, world.line1) == 10 and WarehouseDispatch.objects.count() == 1
        world.rq.refresh_from_db()
        assert world.rq.status == rq_status
        assert len(history(world)) == 1
        detail = client_for(world.chief).get(f'{API}transfers/{transfer.pk}/').json()
        assert detail['request_delivery_adjusted'] is False

    def test_a_failure_in_the_request_leaves_nothing_settled(self, world, short, monkeypatch):
        transfer = short.receive()

        def boom(**kwargs):
            raise RuntimeError('fallo inducido')

        monkeypatch.setattr(rq_fulfillment, 'register_partial_reversal', boom)
        client = client_for(world.chief)
        client.raise_request_exception = False
        response = client.post(
            f'{API}transfers/{transfer.pk}/resolve-difference/',
            {'action': 'RETURN_TO_ORIGIN', 'note': 'x'}, format='json')
        assert response.status_code == 500
        transfer.refresh_from_db()
        assert transfer.resolution == '' and stock(world.central, world.helmet) == 90
        assert not history(world)


class TestRefusalsThatProposeSomethingPossible:
    def message(self, world, dispatch_id, code):
        response = reverse(world, dispatch_id)
        assert response.status_code == 409 and response.json()['code'] == code, response.content
        return response.json()['detail']

    def close(self, world):
        world.rq.status = RQStatusChoices.DISPATCHED_TO_SITE
        world.rq.save(update_fields=['status'])

    def test_received_in_full(self, world, short):
        short.receive(helmets='10')
        assert 'pida al almacén de obra' in self.message(
            world, short.dispatch_id, 'DELIVERY_ALREADY_RECEIVED')

    def test_difference_pending_with_nothing_received(self, world, short):
        short.receive(helmets='0', cable='0')
        text = self.message(world, short.dispatch_id, 'DELIVERY_ALREADY_RECEIVED')
        assert 'conciliar' in text and 'devolver lo recibido' not in text
        assert 'sin haber recibido material' in text and 'podrá volver a entregarse' in text
        resolve(world, short.transfer, 'WRITE_OFF')
        text = self.message(world, short.dispatch_id, 'DELIVERY_ALREADY_RECEIVED')
        assert 'no hay nada que devolver' in text

    def test_in_transit_and_the_request_no_longer_admits_reversals(self, world, short):
        self.close(world)
        text = self.message(world, short.dispatch_id, 'RQ_NOT_REVERSIBLE_STATE')
        assert 'aunque sea cero' in text
        cancel = client_for(world.chief).post(
            f'{API}transfers/{short.transfer.pk}/cancel/', {'reason': 'x'}, format='json')
        assert cancel.json()['code'] == 'TRANSFER_LINKED_TO_REQUEST'
        assert 'aunque sea cero' in cancel.json()['detail']
        picking = client_for(world.keeper).get(picking_url(world.rq)).json()
        assert picking['deliveries'][0]['can_reverse'] is False


class TestPickingHistory:
    def test_each_delivery_says_how_it_travelled(self, world):
        deliver(world, (world.line1, 1))
        switch(world.store)
        deliver(world, (world.line1, 2))
        switch(world.store, False)
        consumption, travelled = client_for(world.keeper).get(
            picking_url(world.rq)).json()['deliveries']
        transfer = WarehouseTransfer.objects.get()
        assert consumption['transfer'] is None and consumption['can_reverse'] is True
        assert travelled['transfer'] == {
            'id': transfer.pk, 'transfer_number': transfer.transfer_number,
            'status': 'IN_TRANSIT', 'status_display': 'En tránsito',
        }
        assert travelled['can_reverse'] is True
        receive(world, transfer, {world.helmet.pk: '2'})
        rows = client_for(world.keeper).get(picking_url(world.rq)).json()['deliveries']
        assert [r['can_reverse'] for r in rows] == [True, False]


# ════════════════════════════ the confirmed mode ════════════════════════════

class TestExpectedDestinationMode:
    @pytest.mark.parametrize('on, expected', [(True, 'CONSUMPTION'), (False, 'TRANSFER')])
    def test_manual_delivery_refuses_another_mode(self, world, on, expected):
        switch(world.store, on)
        response = client_for(world.keeper).post(deliver_url(world.rq), {
            **payload((world.line1, 3)), 'expected_destination_mode': expected}, format='json')
        assert response.status_code == 409
        assert response.json()['code'] == 'DELIVERY_DESTINATION_CHANGED'
        assert response.json()['delivery_destination']['mode'] == (
            'TRANSFER' if on else 'CONSUMPTION')
        assert ('traslado al almacén' if on else 'consumo del Almacén Central') in (
            response.json()['detail'])
        assert not WarehouseDispatch.objects.exists() and stock(world.central, world.helmet) == 100

    @pytest.mark.parametrize('on, expected', [(True, 'TRANSFER'), (False, 'CONSUMPTION')])
    def test_manual_delivery_with_the_right_mode(self, world, on, expected):
        switch(world.store, on)
        response = client_for(world.keeper).post(deliver_url(world.rq), {
            **payload((world.line1, 3)), 'expected_destination_mode': expected}, format='json')
        assert response.status_code == 201, response.content
        assert bool(response.json()['transfer']) is on

    def action(self, world, **extra):
        return client_for(world.keeper).post(f'/api/v1/requests/{world.rq.pk}/action/', {
            'action': 'DISPATCHED', 'acting_role': RoleChoices.CENTRAL_WAREHOUSE, **extra,
        }, format='json')

    @pytest.mark.parametrize('on, expected', [(True, 'CONSUMPTION'), (False, 'TRANSFER')])
    def test_dispatch_action_refuses_another_mode(self, world, on, expected):
        switch(world.store, on)
        response = self.action(world, expected_destination_mode=expected)
        assert response.status_code == 409, response.content
        assert response.json()['code'] == 'DELIVERY_DESTINATION_CHANGED'
        world.rq.refresh_from_db()
        assert world.rq.status == RQStatusChoices.IN_STOCK
        assert not WarehouseDispatch.objects.exists() and not WarehouseTransfer.objects.exists()
        assert not world.rq.approvals.exists()

    @pytest.mark.parametrize('extra', [{}, {'expected_destination_mode': 'TRANSFER'}])
    def test_dispatch_action_with_the_right_mode_or_none(self, world, extra):
        switch(world.store)
        response = self.action(world, **extra)
        assert response.status_code == 200, response.content
        assert WarehouseTransfer.objects.count() == 1

    def test_an_invalid_value_is_rejected(self, world):
        assert self.action(world, expected_destination_mode='OTHER').status_code == 400


def test_the_admin_never_edits_the_switch(world, rf, superuser):
    model_admin = admin.site._registry[Warehouse]
    request = rf.get('/')
    request.user = superuser
    assert 'receives_request_deliveries' not in model_admin.get_form(request, None).base_fields
    assert 'receives_request_deliveries' not in model_admin.get_form(request, world.store).base_fields
    assert 'receives_request_deliveries' in model_admin.get_readonly_fields(request, world.store)
