"""SYSPCC-047: transfers between warehouses (create, receive, cancel, settle the difference)."""
import io
import re
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import openpyxl
import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from pypdf import PdfReader

from apps.core.enums import RoleChoices, TransferStatusChoices
from apps.core.models import UserRole
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    WarehouseTransfer,
    WarehouseTransferItem,
)
from apps.warehouse.services import legacy_assignment, movements, transfers
from apps.warehouse.services.access import UseTransferEndpoint

from .conftest import client_for, make_user
from .transfer_world import BASE, URL, build_world, load, payload, reception, stock


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.tasks.upload_group_pdf_task.delay') as delay:
        yield delay


@pytest.fixture
def world(db):
    w = build_world()
    load(w, w.central, w.helmet, 50)
    load(w, w.central, w.cable, '20.5')
    load(w, w.a, w.helmet, 8)
    return w


def send(world, user=None, origin=None, destination=None, lines=None, **extra):
    return client_for(user or world.central_keeper).post(
        URL,
        payload(origin or world.central, destination or world.a,
                *(lines or [(world.helmet, 10), (world.cable, '5.5')]), **extra),
        format='json',
    )


def sent(world, **kwargs) -> dict:
    response = send(world, **kwargs)
    assert response.status_code == 201, response.json()
    return response.json()


def act(user, transfer, action, body):
    return client_for(user).post(f'{URL}{transfer["id"]}/{action}/', body, format='json')


def receive_short(world, transfer, helmets=7, cables='5.5'):
    response = act(world.keeper_a, transfer, 'receive', reception(
        (world.helmet, helmets), (world.cable, cables), note='Llegaron menos cascos',
    ))
    assert response.status_code == 200, response.json()
    return response.json()


def error(response, status, code):
    assert response.status_code == status, response.json()
    body = response.json()
    assert body['code'] == code, body
    assert body['error'] is True and body['status_code'] == status
    return body


# ---------------------------------------------------------------------------
# Full cycle
# ---------------------------------------------------------------------------

class TestCycle:
    def test_create_discounts_the_origin_and_issues_a_guide(self, world, _no_pdf_task):
        data = sent(world, notes='Para el arranque')

        transfer = WarehouseTransfer.objects.get(pk=data['id'])
        year = timezone.localdate().year
        assert data['transfer_number'] == f'TR-{year}-{transfer.pk:06d}'
        assert re.match(rf'^GR-{year}-\d{{6}}$', data['guide_number'])
        assert (data['status'], data['status_display']) == ('IN_TRANSIT', 'En tránsito')
        assert data['origin'] == {'id': world.central.pk, 'code': 'CENTRAL', 'name': world.central.name, 'kind': 'CENTRAL'}
        assert data['destination']['code'] == 'OBRA-TR-A'
        assert data['movement_date'] == timezone.localdate().isoformat()
        assert data['created_by'] == {'id': world.central_keeper.pk, 'full_name': 'T_Central Prueba'}
        assert data['created_at'].endswith('-05:00')
        assert (data['items_count'], data['total_sent']) == (2, '15.500')
        assert data['difference'] == {
            'has_difference': False, 'resolved': False, 'resolution': None,
            'resolution_note': '', 'resolved_by': None, 'resolved_at': None,
        }
        assert data['received_by'] is None and data['in_group_id'] is None
        assert (data['can_receive'], data['can_cancel'], data['can_resolve']) == (False, True, False)
        assert data['items'][0] == {
            'inventory': {'id': world.helmet.pk, 'product_code': 'TRF-001', 'description': 'CASCO DE PRUEBA', 'unit': 'UND'},
            'quantity_sent': '10.000', 'quantity_received': None, 'difference': None,
            'line_note': '', 'origin_location': None,
        }
        assert stock(world.central, world.helmet) == 40
        assert stock(world.central, world.cable) == 15
        assert stock(world.a, world.helmet) == 8            # nothing arrives until it is received

        group = MovementGroup.objects.get(pk=data['out_group_id'])
        assert (group.movement_type, group.destination_type) == ('EXIT', 'WAREHOUSE')
        assert group.internal_guide_number == data['guide_number']
        assert group.destination_detail == world.a.name
        _no_pdf_task.assert_called_once_with(group.pk)

    def test_full_reception_enters_the_destination(self, world):
        transfer = sent(world)
        response = act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, '5.5')))

        data = response.json()
        assert response.status_code == 200, data
        assert data['status'] == 'RECEIVED'
        assert data['received_by']['id'] == world.keeper_a.pk
        assert data['reception_date'] == timezone.localdate().isoformat()
        assert data['difference_note'] == '' and data['difference']['has_difference'] is False
        assert [line['difference'] for line in data['items']] == ['0.000', '0.000']
        assert (data['can_receive'], data['can_cancel'], data['can_resolve']) == (False, False, False)
        assert stock(world.a, world.helmet) == 18
        assert stock(world.a, world.cable) == Decimal('5.5')
        group = MovementGroup.objects.get(pk=data['in_group_id'])
        assert (group.movement_type, group.source_type, group.warehouse_obj_id) == ('ENTRY', 'TRANSFER_IN', world.a.pk)
        assert group.project_id == world.project_a.pk
        assert group.internal_guide_number is None

    def test_null_texts_are_empty_texts(self, world):
        transfer = sent(world, notes=None, lines=[(world.helmet, 2)])
        response = act(world.keeper_a, transfer, 'receive', {
            'items': [{'inventory': world.helmet.pk, 'quantity_received': '2', 'line_note': None}],
            'note': None, 'reception_date': None,
        })
        assert response.status_code == 200, response.json()
        assert response.json()['items'][0]['line_note'] == ''

    def test_receiving_less_keeps_the_difference_in_no_warehouse(self, world):
        data = receive_short(world, sent(world))

        assert data['status'] == 'RECEIVED_WITH_DIFFERENCE'
        assert data['difference_note'] == 'Llegaron menos cascos'
        assert data['difference']['has_difference'] is True and data['difference']['resolved'] is False
        assert [(l['quantity_received'], l['difference']) for l in data['items']] == [
            ('7.000', '3.000'), ('5.500', '0.000'),
        ]
        assert stock(world.central, world.helmet) == 40
        assert stock(world.a, world.helmet) == 15

    def test_return_to_origin_brings_back_what_was_missing(self, world):
        transfer = receive_short(world, sent(world))

        response = act(world.supervisor, transfer, 'resolve-difference',
                       {'action': 'RETURN_TO_ORIGIN', 'note': 'Quedaron en el almacén'})

        data = response.json()
        assert response.status_code == 200, data
        assert data['status'] == 'RECEIVED_WITH_DIFFERENCE'
        assert data['difference']['resolved'] is True
        assert data['difference']['resolution'] == 'RETURN_TO_ORIGIN'
        assert data['difference']['resolved_by']['id'] == world.supervisor.pk
        assert data['can_resolve'] is False
        assert stock(world.central, world.helmet) == 43
        assert stock(world.central, world.cable) == 15
        assert WarehouseTransfer.objects.get(pk=data['id']).return_group.movements.count() == 1

    def test_write_off_moves_no_stock(self, world):
        transfer = receive_short(world, sent(world))
        before = InventoryMovement.objects.count()

        response = act(world.chief, transfer, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'Pérdida'})

        assert response.status_code == 200, response.json()
        assert response.json()['difference']['resolution'] == 'WRITE_OFF'
        assert InventoryMovement.objects.count() == before
        assert stock(world.central, world.helmet) == 40

    def test_nothing_arrived_creates_no_entry_voucher(self, world):
        transfer = sent(world)
        response = act(world.keeper_a, transfer, 'receive',
                       reception((world.helmet, 0), (world.cable, 0), note='Se perdió la carga'))

        data = response.json()
        assert response.status_code == 200, data
        assert data['status'] == 'RECEIVED_WITH_DIFFERENCE' and data['in_group_id'] is None
        assert stock(world.a, world.helmet) == 8
        response = act(world.chief, transfer, 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'})
        assert response.status_code == 200
        assert stock(world.central, world.helmet) == 50

    def test_cancel_returns_everything_to_the_origin_and_deletes_nothing(self, world):
        transfer = sent(world)
        before = InventoryMovement.objects.count()

        response = act(world.central_keeper, transfer, 'cancel', {'reason': 'El camión no salió'})

        data = response.json()
        assert response.status_code == 200, data
        assert (data['status'], data['status_display']) == ('CANCELLED', 'Anulado')
        assert data['cancel_reason'] == 'El camión no salió'
        assert data['cancelled_by']['id'] == world.central_keeper.pk
        assert (data['can_receive'], data['can_cancel']) == (False, False)
        assert stock(world.central, world.helmet) == 50
        assert stock(world.central, world.cable) == Decimal('20.5')
        assert InventoryMovement.objects.count() == before + 2
        group = WarehouseTransfer.objects.get(pk=data['id']).cancel_group
        assert (group.movement_type, group.source_type) == ('ENTRY', 'RETURN')

    def test_from_the_historical_pool_to_a_project(self, world):
        load(world, world.legacy, world.helmet, 6)
        transfer = sent(world, user=world.coordinator, origin=world.legacy, destination=world.b,
                        lines=[(world.helmet, 6)])
        response = act(world.keeper_b, transfer, 'receive', reception((world.helmet, 6)))

        assert response.status_code == 200, response.json()
        assert (stock(world.legacy, world.helmet), stock(world.b, world.helmet)) == (0, 6)

    def test_a_project_sends_back_to_the_central(self, world):
        transfer = sent(world, user=world.keeper_a, origin=world.a, destination=world.central,
                        lines=[(world.helmet, 3)])
        response = act(world.central_keeper, transfer, 'receive', reception((world.helmet, 3)))

        assert response.status_code == 200, response.json()
        assert (stock(world.a, world.helmet), stock(world.central, world.helmet)) == (5, 53)
        assert MovementGroup.objects.get(pk=transfer['out_group_id']).project_id == world.project_a.pk

    def test_only_logistics_and_the_stores_move_nothing_else(self, world):
        """Stock + in transit is constant until a write off."""
        def total():
            return sum(s.quantity for s in InventoryStock.objects.filter(inventory=world.helmet))

        start = total()
        transfer = sent(world, lines=[(world.helmet, 10)])
        assert total() == start - 10
        act(world.keeper_a, transfer, 'receive', reception((world.helmet, 6), note='faltan'))
        assert total() == start - 4
        act(world.chief, transfer, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'})
        assert total() == start - 4


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class TestCreateErrors:
    def assert_untouched(self, world):
        assert not WarehouseTransfer.objects.exists()
        assert stock(world.central, world.helmet) == 50
        assert not MovementGroup.objects.filter(movement_type='EXIT').exists()

    def test_same_warehouse(self, world):
        error(send(world, destination=world.central), 400, 'TRANSFER_SAME_WAREHOUSE')
        self.assert_untouched(world)

    @pytest.mark.parametrize('store', ['legacy', 'office'])
    def test_destination_kind(self, world, store):
        error(send(world, destination=getattr(world, store)), 400, 'TRANSFER_DESTINATION_INVALID')
        self.assert_untouched(world)

    def test_unknown_destination(self, world):
        body = payload(world.central, world.a, (world.helmet, 1))
        body['destination'] = 999999
        error(client_for(world.chief).post(URL, body, format='json'), 404, 'WAREHOUSE_NOT_FOUND')

    def test_inactive_destination_and_origin(self, world):
        world.b.is_active = False
        world.b.save()
        error(send(world, destination=world.b), 400, 'WAREHOUSE_INACTIVE')
        error(send(world, user=world.chief, origin=world.b), 400, 'WAREHOUSE_INACTIVE')
        self.assert_untouched(world)

    @pytest.mark.parametrize('items', [[], None, [{'quantity': '0'}], [{'quantity': '-1'}]])
    def test_empty(self, world, items):
        body = payload(world.central, world.a)
        if items is None:
            del body['items']
        else:
            body['items'] = [{'inventory': world.helmet.pk, **line} for line in items]
        error(client_for(world.chief).post(URL, body, format='json'), 400, 'TRANSFER_EMPTY')
        self.assert_untouched(world)

    def test_repeated_item(self, world):
        error(send(world, lines=[(world.helmet, 1), (world.helmet, 2)]), 400, 'TRANSFER_DUPLICATE_ITEM')
        self.assert_untouched(world)

    def test_insufficient_stock_names_every_item(self, world):
        body = error(send(world, lines=[(world.helmet, 51), (world.cable, 30)]), 409, 'INSUFFICIENT_STOCK')
        assert 'Stock insuficiente para TRF-001. Disponible: 50, solicitado: 51.' in body['detail']
        assert body['items'] == [
            {'inventory': world.helmet.pk, 'product_code': 'TRF-001', 'available': '50.000', 'requested': '51.000'},
            {'inventory': world.cable.pk, 'product_code': 'TRF-002', 'available': '20.500', 'requested': '30.000'},
        ]
        self.assert_untouched(world)

    def test_fraction_of_a_counted_unit_and_future_date(self, world):
        assert send(world, lines=[(world.helmet, '1.5')]).status_code == 400
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        assert send(world, movement_date=tomorrow).status_code == 400
        self.assert_untouched(world)

    def test_double_submit(self, world, real_exit_guards):
        assert send(world).status_code == 201
        error(send(world), 409, 'DUPLICATE_TRANSFER')
        assert WarehouseTransfer.objects.count() == 1
        assert stock(world.central, world.helmet) == 40
        assert send(world, lines=[(world.helmet, 1)]).status_code == 201
        assert send(world, destination=world.b).status_code == 201

    def test_double_submit_that_emptied_the_stock_still_says_duplicate(self, world, real_exit_guards):
        assert send(world, lines=[(world.helmet, 50)]).status_code == 201
        error(send(world, lines=[(world.helmet, 50)]), 409, 'DUPLICATE_TRANSFER')

    def test_a_cancelled_transfer_can_be_sent_again(self, world, real_exit_guards):
        transfer = sent(world)
        assert act(world.chief, transfer, 'cancel', {'reason': 'x'}).status_code == 200
        assert send(world).status_code == 201

    def test_guide_busy(self, world):
        from apps.warehouse.services.guides import GuideNumberBusyError

        with mock.patch.object(movements, 'next_guide_number', side_effect=GuideNumberBusyError('ocupado')):
            error_body = send(world)
        assert error_body.status_code == 409 and error_body.json()['code'] == 'GUIDE_BUSY'
        self.assert_untouched(world)

    def test_rate_limit(self, world, monkeypatch):
        from apps.warehouse.throttling import WarehouseTransferThrottle

        monkeypatch.setattr(WarehouseTransferThrottle, 'THROTTLE_RATES', {'warehouse_transfer': '2/min'})
        assert send(world, lines=[(world.helmet, 1)]).status_code == 201
        assert send(world, lines=[(world.helmet, 2)]).status_code == 201
        assert send(world, lines=[(world.helmet, 3)]).status_code == 429


class TestReceiveCancelResolveErrors:
    @pytest.mark.parametrize('lines', [
        lambda w: [],
        lambda w: [(w.helmet, 10)],
        lambda w: [(w.helmet, 10), (w.cable, 5), (w.cable, 5)],
        lambda w: [(w.helmet, 10), (w.helmet, 10)],
    ])
    def test_lines_mismatch(self, world, lines):
        transfer = sent(world)
        error(act(world.keeper_a, transfer, 'receive', reception(*lines(world))), 400, 'TRANSFER_LINES_MISMATCH')

    def test_more_than_sent(self, world):
        transfer = sent(world)
        error(act(world.keeper_a, transfer, 'receive', reception((world.helmet, 11), (world.cable, '5.5'))),
              400, 'QUANTITY_EXCEEDS_SENT')
        assert stock(world.a, world.helmet) == 8

    def test_difference_needs_a_note(self, world):
        transfer = sent(world)
        error(act(world.keeper_a, transfer, 'receive', reception((world.helmet, 9), (world.cable, '5.5'), note='  ')),
              400, 'DIFFERENCE_NOTE_REQUIRED')
        assert WarehouseTransfer.objects.get().status == 'IN_TRANSIT'

    def test_negative_fraction_and_dates(self, world):
        transfer = sent(world)
        lines = ((world.helmet, 10), (world.cable, '5.5'))
        assert act(world.keeper_a, transfer, 'receive', reception((world.helmet, -1), (world.cable, 1))).status_code == 400
        assert act(world.keeper_a, transfer, 'receive', reception((world.helmet, '1.5'), (world.cable, 1), note='x')).status_code == 400
        for days in (1, -1):        # future / before it was sent
            day = (timezone.localdate() + timedelta(days=days)).isoformat()
            assert act(world.keeper_a, transfer, 'receive', reception(*lines, reception_date=day)).status_code == 400
        assert WarehouseTransfer.objects.get().status == 'IN_TRANSIT'

    def test_second_reception_and_cancel_after_reception(self, world):
        transfer = sent(world)
        body = reception((world.helmet, 10), (world.cable, '5.5'))
        assert act(world.keeper_a, transfer, 'receive', body).status_code == 200
        error(act(world.keeper_a, transfer, 'receive', body), 409, 'TRANSFER_NOT_IN_TRANSIT')
        error(act(world.chief, transfer, 'cancel', {'reason': 'x'}), 409, 'TRANSFER_NOT_IN_TRANSIT')
        assert stock(world.a, world.helmet) == 18

    def test_cancel_twice_and_receive_cancelled(self, world):
        transfer = sent(world)
        error(act(world.central_keeper, transfer, 'cancel', {}), 400, 'CANCEL_REASON_REQUIRED')
        error(act(world.central_keeper, transfer, 'cancel', {'reason': '   '}), 400, 'CANCEL_REASON_REQUIRED')
        assert act(world.central_keeper, transfer, 'cancel', {'reason': 'x'}).status_code == 200
        error(act(world.central_keeper, transfer, 'cancel', {'reason': 'x'}), 409, 'TRANSFER_NOT_IN_TRANSIT')
        error(act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, 1), note='n')),
              409, 'TRANSFER_NOT_IN_TRANSIT')
        assert stock(world.central, world.helmet) == 50

    def test_resolution_errors(self, world):
        body = {'action': 'WRITE_OFF', 'note': 'x'}
        transfer = sent(world)
        error(act(world.chief, transfer, 'resolve-difference', body), 409, 'TRANSFER_HAS_NO_DIFFERENCE')
        receive_short(world, transfer)
        error(act(world.chief, transfer, 'resolve-difference', {'action': 'WRITE_OFF'}), 400, 'RESOLUTION_NOTE_REQUIRED')
        assert act(world.chief, transfer, 'resolve-difference', {'action': 'OTHER', 'note': 'x'}).status_code == 400
        assert act(world.chief, transfer, 'resolve-difference', body).status_code == 200
        error(act(world.chief, transfer, 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'}),
              409, 'DIFFERENCE_ALREADY_RESOLVED')
        assert stock(world.central, world.helmet) == 40

    def test_return_to_a_deactivated_origin(self, world):
        load(world, world.b, world.helmet, 4)
        transfer = sent(world, user=world.keeper_b, origin=world.b, destination=world.a, lines=[(world.helmet, 4)])
        act(world.keeper_a, transfer, 'receive', reception((world.helmet, 1), note='x'))
        assert client_for(world.chief).patch(f'{BASE}warehouses/{world.b.pk}/', {'is_active': False}, format='json').status_code == 200

        error(act(world.chief, transfer, 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'}),
              400, 'WAREHOUSE_INACTIVE')
        assert act(world.chief, transfer, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'}).status_code == 200

    def test_an_entry_number_collision_is_retried(self, world):
        transfer = sent(world)
        real, calls = movements.register_entry_batch, []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise IntegrityError('UNIQUE constraint failed: movement_groups.group_number')
            return real(*args, **kwargs)

        with mock.patch.object(movements, 'register_entry_batch', flaky):
            response = act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, '5.5')))
        assert response.status_code == 200 and len(calls) == 2
        assert stock(world.a, world.helmet) == 18

    def test_a_persistent_collision_is_a_409_and_changes_nothing(self, world):
        transfer = sent(world)
        with mock.patch.object(movements, 'register_entry_batch', side_effect=IntegrityError('movement_groups_group_number_key')):
            error(act(world.chief, transfer, 'cancel', {'reason': 'x'}), 409, 'TRANSFER_RETRY')
        assert WarehouseTransfer.objects.get().status == 'IN_TRANSIT'


class TestTheWarehouseDestinationIsReserved:
    @pytest.mark.parametrize('endpoint', ['exit', 'batch-exit'])
    def test_exit_endpoints(self, world, endpoint):
        body = {'warehouse': world.central.pk, 'destination_type': 'WAREHOUSE', 'destination_detail': 'Obra'}
        line = {'inventory': world.helmet.pk, 'quantity': '1'}
        body.update({'items': [line]} if endpoint == 'batch-exit' else line)

        error(client_for(world.central_keeper).post(f'{BASE}movements/{endpoint}/', body, format='json'),
              400, 'USE_TRANSFER_ENDPOINT')
        assert stock(world.central, world.helmet) == 50

    def test_service(self, world):
        with pytest.raises(UseTransferEndpoint):
            movements.register_exit(
                world.helmet, 1, world.central, None, 'WAREHOUSE', 'x', None, None, '', world.chief,
            )

    def test_a_warehouse_is_not_a_person_to_link(self, world):
        transfer = sent(world)
        client = client_for(world.chief)
        rows = client.get(f'{BASE}movements/?unlinked_destination=true').json()['results']
        assert rows == []
        row = client.get(f'{BASE}movements/?movement_type=EXIT').json()['results'][0]
        assert row['destination_key'] == '' and row['transfer']['id'] == transfer['id']


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

# Transfer a -> b. actor: (sees, creates from a, receives at b, cancels, resolves)
MATRIX = {
    'chief': (True, True, True, True, True),
    'supervisor': (True, True, True, True, True),
    'coordinator': (True, True, True, True, False),
    'keeper_a': (True, True, False, True, False),
    'keeper_b': (True, False, True, False, False),
    'central_keeper': (False, False, False, False, False),
}


@pytest.mark.parametrize('actor', MATRIX)
class TestPermissionMatrix:
    @pytest.fixture
    def pending(self, world):
        return sent(world, user=world.keeper_a, origin=world.a, destination=world.b, lines=[(world.helmet, 2)])

    def test_read(self, world, pending, actor):
        client = client_for(getattr(world, actor))
        sees = MATRIX[actor][0]
        response = client.get(f'{URL}{pending["id"]}/')
        assert response.status_code == (200 if sees else 404)
        assert client.get(URL).json()['count'] == (1 if sees else 0)
        if sees:
            flags = response.json()
            assert (flags['can_receive'], flags['can_cancel'], flags['can_resolve']) == (
                MATRIX[actor][2], MATRIX[actor][3], False,
            )

    def test_create(self, world, actor):
        response = send(world, user=getattr(world, actor), origin=world.a, destination=world.b,
                        lines=[(world.helmet, 1)])
        if MATRIX[actor][1]:
            assert response.status_code == 201, response.json()
        else:
            error(response, 403, 'WAREHOUSE_FORBIDDEN')
            assert stock(world.a, world.helmet) == 8

    @pytest.mark.parametrize('action', ['receive', 'cancel'])
    def test_actions(self, world, pending, actor, action):
        body = reception((world.helmet, 2)) if action == 'receive' else {'reason': 'x'}
        response = act(getattr(world, actor), pending, action, body)
        sees, _create, receives, cancels, _resolve = MATRIX[actor]
        if (receives if action == 'receive' else cancels):
            assert response.status_code == 200, response.json()
        else:
            assert response.status_code == (403 if sees else 404), response.json()
            assert WarehouseTransfer.objects.get().status == 'IN_TRANSIT'

    def test_resolve(self, world, pending, actor):
        assert act(world.keeper_b, pending, 'receive', reception((world.helmet, 1), note='x')).status_code == 200
        response = act(getattr(world, actor), pending, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'})
        if MATRIX[actor][4]:
            assert response.status_code == 200, response.json()
        else:
            error(response, 403, 'WAREHOUSE_FORBIDDEN')
        flags = client_for(getattr(world, actor)).get(f'{URL}{pending["id"]}/')
        if flags.status_code == 200:
            assert flags.json()['can_resolve'] is False


class TestPermissionEdges:
    ENDPOINTS = ['', 'summary/', '1/', '1/guide-pdf/', '1/receive/', '1/cancel/', '1/resolve-difference/']

    @pytest.mark.parametrize('path', ENDPOINTS)
    def test_outside_the_module(self, world, superuser, path):
        for user in (world.requester, superuser):
            client = client_for(user)
            is_write = path.endswith(('receive/', 'cancel/', 'resolve-difference/'))
            method = client.post if is_write else client.get
            assert method(f'{URL}{path}').status_code == 403
        anonymous = client_for(None)
        assert anonymous.get(f'{URL}{path}').status_code == 401

    def test_keeper_without_project(self, world):
        user = make_user('t_nostore', RoleChoices.SITE_WAREHOUSE)
        sent(world)
        assert client_for(user).get(URL).json()['count'] == 0
        error(send(world, user=user), 403, 'WAREHOUSE_FORBIDDEN')

    def test_origin_omitted_is_the_only_one_the_user_operates(self, world):
        body = payload(world.a, world.b, (world.helmet, 1))
        del body['origin']
        response = client_for(world.keeper_a).post(URL, body, format='json')
        assert response.status_code == 201 and response.json()['origin']['id'] == world.a.pk
        error(client_for(world.chief).post(URL, body, format='json'), 400, 'WAREHOUSE_REQUIRED')

    def test_no_delete_or_update(self, world):
        transfer = sent(world)
        client = client_for(world.chief)
        for method in (client.put, client.patch, client.delete):
            assert method(f'{URL}{transfer["id"]}/').status_code == 405

    def test_origin_location_only_for_who_reaches_the_origin(self, world):
        InventoryStock.objects.filter(warehouse=world.a, inventory=world.helmet).update(site_location='Rack 7')
        transfer = sent(world, user=world.keeper_a, origin=world.a, destination=world.b, lines=[(world.helmet, 1)])

        def location(user):
            return client_for(user).get(f'{URL}{transfer["id"]}/').json()['items'][0]['origin_location']

        assert location(world.keeper_a) == 'Rack 7'
        assert location(world.chief) == 'Rack 7'
        assert location(world.keeper_b) is None

    def test_origin_location_of_the_central(self, world):
        world.helmet.location, world.helmet.floor = 'B3-2', 1
        world.helmet.save()
        transfer = sent(world, lines=[(world.helmet, 1)])
        data = client_for(world.central_keeper).get(f'{URL}{transfer["id"]}/').json()
        assert data['items'][0]['origin_location'] == 'B3-2'
        data = client_for(world.keeper_a).get(f'{URL}{transfer["id"]}/').json()
        assert data['items'][0]['origin_location'] is None


# ---------------------------------------------------------------------------
# Lists, destinations, counters
# ---------------------------------------------------------------------------

class TestLists:
    @pytest.fixture
    def four(self, world):
        in_transit = sent(world, lines=[(world.helmet, 1)])                       # central -> a
        received = sent(world, lines=[(world.cable, 1)], destination=world.b)     # central -> b
        act(world.keeper_b, received, 'receive', reception((world.cable, 1)))
        outgoing = sent(world, user=world.keeper_a, origin=world.a, destination=world.b,
                        lines=[(world.helmet, 2)])                                # a -> b
        different = sent(world, lines=[(world.helmet, 3)])                        # central -> a
        act(world.keeper_a, different, 'receive', reception((world.helmet, 2), note='x'))
        return {'in_transit': in_transit, 'received': received, 'outgoing': outgoing, 'different': different}

    def ids(self, user, query=''):
        response = client_for(user).get(f'{URL}?{query}')
        assert response.status_code == 200, response.json()
        return [row['id'] for row in response.json()['results']]

    def test_scope_direction_and_filters(self, world, four):
        t = {key: value['id'] for key, value in four.items()}
        everything = [t['different'], t['outgoing'], t['received'], t['in_transit']]
        assert self.ids(world.chief) == everything
        assert self.ids(world.chief, 'ordering=transfer_number') == everything[::-1]
        assert self.ids(world.chief, 'ordering=nonsense') == everything
        assert self.ids(world.keeper_a) == [t['different'], t['outgoing'], t['in_transit']]
        assert self.ids(world.keeper_a, 'direction=incoming') == [t['different'], t['in_transit']]
        assert self.ids(world.keeper_a, 'direction=outgoing') == [t['outgoing']]
        assert self.ids(world.chief, f'warehouse={world.b.pk}') == [t['outgoing'], t['received']]
        assert self.ids(world.chief, f'warehouse={world.b.pk}&direction=outgoing') == []
        assert self.ids(world.chief, 'status=IN_TRANSIT') == [t['outgoing'], t['in_transit']]
        assert self.ids(world.chief, 'pending_resolution=true') == [t['different']]
        today = timezone.localdate()
        assert self.ids(world.chief, f'date_from={today}&date_to={today}') == everything
        assert self.ids(world.chief, f'date_to={today - timedelta(days=1)}') == []
        row = client_for(world.chief).get(f'{URL}?status=RECEIVED').json()['results'][0]
        assert 'items' not in row and (row['items_count'], row['total_sent']) == (1, '1.000')

    def test_search(self, world, four):
        target = four['received']
        for term in (target['transfer_number'], target['guide_number'], 'TRF-002', 'cable de'):
            assert self.ids(world.chief, f'search={term}') == [target['id']], term
        assert self.ids(world.chief, 'search=nothing-matches') == []
        assert self.ids(world.keeper_a, f'search={target["transfer_number"]}') == []

    def test_bad_filters(self, world):
        client = client_for(world.chief)
        for query in ('direction=up', 'status=X', 'date_from=2026-13-01'):
            assert client.get(f'{URL}?{query}').status_code == 400, query
        error(client_for(world.keeper_a).get(f'{URL}?warehouse={world.b.pk}'), 403, 'WAREHOUSE_FORBIDDEN')
        error(client_for(world.keeper_a).get(f'{URL}summary/?warehouse=999999'), 404, 'WAREHOUSE_NOT_FOUND')

    def test_counters(self, world, four):
        def counters(user, query=''):
            return client_for(user).get(f'{URL}summary/?{query}').json()

        assert counters(world.keeper_a) == {'incoming_in_transit': 1, 'outgoing_in_transit': 1, 'pending_resolution': 1}
        assert counters(world.keeper_b) == {'incoming_in_transit': 1, 'outgoing_in_transit': 0, 'pending_resolution': 0}
        assert counters(world.chief, f'warehouse={world.central.pk}') == {
            'incoming_in_transit': 0, 'outgoing_in_transit': 1, 'pending_resolution': 1,
        }
        assert counters(world.chief) == {'incoming_in_transit': 2, 'outgoing_in_transit': 2, 'pending_resolution': 1}

    def test_the_list_does_not_query_per_row(self, world, django_assert_max_num_queries):
        for quantity in (1, 2, 3, 4):
            sent(world, lines=[(world.helmet, quantity)])
        with django_assert_max_num_queries(10):     # session, roles, scope, page, totals
            assert client_for(world.chief).get(URL).json()['count'] == 4

    def test_destinations(self, world):
        world.b.is_active = False
        world.b.save()
        for user in (world.keeper_a, world.central_keeper, world.coordinator):
            data = client_for(user).get(f'{BASE}warehouses/destinations/').json()
            assert data == [
                {'id': world.central.pk, 'code': 'CENTRAL', 'name': world.central.name, 'kind': 'CENTRAL'},
                {'id': world.a.pk, 'code': 'OBRA-TR-A', 'name': world.a.name, 'kind': 'PROJECT'},
            ]
        assert client_for(world.requester).get(f'{BASE}warehouses/destinations/').status_code == 403


# ---------------------------------------------------------------------------
# What already existed
# ---------------------------------------------------------------------------

class TestDeactivation:
    def patch(self, world, store):
        return client_for(world.chief).patch(
            f'{BASE}warehouses/{store.pk}/', {'is_active': False}, format='json',
        )

    def test_in_transit_blocks_both_ends(self, world):
        transfer = sent(world, user=world.keeper_a, origin=world.a, destination=world.b, lines=[(world.helmet, 8)])
        error(self.patch(world, world.a), 409, 'WAREHOUSE_HAS_OPEN_TRANSFERS')
        error(self.patch(world, world.b), 409, 'WAREHOUSE_HAS_OPEN_TRANSFERS')
        act(world.keeper_b, transfer, 'receive', reception((world.helmet, 8)))
        assert self.patch(world, world.a).status_code == 200
        body = error(self.patch(world, world.b), 409, 'WAREHOUSE_HAS_STOCK')
        assert 'Traslados' in body['detail']

    def test_legacy_assignment_waits_for_open_transfers(self, world):
        load(world, world.legacy, world.helmet, 3)
        transfer = sent(world, user=world.chief, origin=world.legacy, lines=[(world.helmet, 1)])
        with pytest.raises(legacy_assignment.AssignmentError):
            legacy_assignment.assign_legacy_site_warehouse('TR-B')
        act(world.keeper_a, transfer, 'receive', reception((world.helmet, 1)))
        assert legacy_assignment.assign_legacy_site_warehouse('TR-B')['target'] == 'OBRA-TR-B'
        assert stock(world.b, world.helmet) == 2


class TestClassification:
    @pytest.fixture
    def cycle(self, world):
        different = sent(world, lines=[(world.helmet, 10)])
        act(world.keeper_a, different, 'receive', reception((world.helmet, 7), note='x'))
        act(world.chief, different, 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'})
        cancelled = sent(world, lines=[(world.helmet, 4)])
        act(world.chief, cancelled, 'cancel', {'reason': 'x'})
        return WarehouseTransfer.objects.get(pk=different['id'])

    def test_kardex_and_movements(self, world, cycle):
        data = client_for(world.chief).get(f'{BASE}inventory/{world.helmet.pk}/kardex/?warehouse={world.central.pk}').json()
        rows = [r for r in data['movements'] if r['transfer']]
        assert [(r['movement_type_display'], r['delta']) for r in rows] == [
            ('Traslado enviado', -10.0), ('Devolución de traslado', 3.0),
            ('Traslado enviado', -4.0), ('Traslado anulado', 4.0),
        ]
        assert rows[0]['transfer'] == {
            'id': cycle.pk, 'transfer_number': cycle.transfer_number, 'kind': 'SENT',
            'label': 'Traslado enviado',
            'warehouse': {'id': world.a.pk, 'code': world.a.code, 'name': world.a.name, 'kind': 'PROJECT'},
        }
        assert data['closing_stock'] == 43.0 == float(stock(world.central, world.helmet))
        purchases = [r for r in data['movements'] if not r['transfer']]
        assert [r['movement_type_display'] for r in purchases] == ['Ingreso']

        data = client_for(world.keeper_a).get(f'{BASE}inventory/{world.helmet.pk}/kardex/').json()
        received = data['movements'][-1]
        assert received['movement_type_display'] == 'Traslado recibido'
        assert received['transfer']['warehouse']['code'] == 'CENTRAL'

    def test_movement_filter(self, world, cycle):
        client = client_for(world.chief)
        rows = client.get(f'{BASE}movements/?transfers=true&page_size=100').json()['results']
        assert sorted(r['transfer']['kind'] for r in rows) == [
            'CANCELLED', 'RECEIVED', 'RETURNED', 'SENT', 'SENT',
        ]
        everything = client.get(f'{BASE}movements/?page_size=100').json()
        assert everything['count'] > len(rows)
        entries = client.get(f'{BASE}movements/?transfers=true&movement_type=ENTRY').json()
        assert entries['count'] == 3
        mine = client_for(world.keeper_a).get(f'{BASE}movements/?transfers=true').json()['results']
        assert [r['transfer']['kind'] for r in mine] == ['RECEIVED']
        response = client.get(f'{BASE}movements/export/?transfers=true')
        sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
        assert sheet.max_row == len(rows) + 1

    def test_vouchers(self, world, cycle):
        client = client_for(world.chief)
        group = client.get(f'{BASE}movements/groups/{cycle.in_group_id}/voucher/').json()
        assert group['movement_type_display'] == 'Traslado recibido'
        assert group['transfer']['transfer_number'] == cycle.transfer_number
        assert group['movements'][0]['transfer']['kind'] == 'RECEIVED'
        movement = cycle.out_group.movements.get()
        voucher = client.get(f'{BASE}movements/{movement.pk}/voucher/').json()
        assert voucher['movement_type_display'] == 'Traslado enviado' and voucher['transfer']['kind'] == 'SENT'

    def test_movement_summary(self, world, cycle):
        data = client_for(world.chief).get(f'{BASE}inventory/movement-summary/?warehouse={world.central.pk}').json()
        row = next(r for r in data['results'] if r['inventory_id'] == world.helmet.pk)
        assert (row['transfers_sent'], row['transfers_received'], row['transfers_returned']) == (14.0, 0.0, 7.0)
        assert row['closing_stock'] == row['current_stock'] == 43.0
        assert data['meta']['totals']['transfers_sent'] == 14.0
        data = client_for(world.keeper_a).get(f'{BASE}inventory/movement-summary/').json()
        assert data['meta']['totals']['transfers_received'] == 7.0
        yesterday = timezone.localdate() - timedelta(days=1)
        data = client_for(world.chief).get(f'{BASE}inventory/movement-summary/?date_to={yesterday}').json()
        assert data['meta']['totals']['transfers_sent'] == 0.0

    def test_units_in_transit(self, world):
        sent(world, lines=[(world.helmet, 10), (world.cable, '0.5')])
        sent(world, user=world.keeper_a, origin=world.a, destination=world.b, lines=[(world.helmet, 2)])

        def units(user, query=''):
            data = client_for(user).get(f'{BASE}inventory/summary/?{query}').json()
            return data['incoming_in_transit_units'], data['outgoing_in_transit_units']

        assert units(world.keeper_a) == (10.5, 2.0)
        assert units(world.keeper_b) == (2.0, 0.0)
        assert units(world.central_keeper) == (0.0, 10.5)
        assert units(world.chief) == (12.5, 12.5)

    def test_excel_exports(self, world, cycle):
        client = client_for(world.chief)

        def sheets(url):
            response = client.get(url)
            assert response.status_code == 200
            return openpyxl.load_workbook(io.BytesIO(response.content))

        book = sheets(f'{BASE}movements/export/?layout=excel_pcc&warehouse={world.central.pk}')
        exits = [str(row[9]) for row in book['EGRESOS'].iter_rows(min_row=2, values_only=True)]
        assert any(v.startswith(f'Traslado enviado {cycle.transfer_number} · Hacia: {world.a.name}') for v in exits)
        entries = [str(row[11]) for row in book['INGRESOS'].iter_rows(min_row=2, values_only=True)]
        assert any(v.startswith(f'Devolución de traslado {cycle.transfer_number}') for v in entries)

        book = sheets(f'{BASE}movements/export/')
        rows = list(book.active.iter_rows(min_row=2, values_only=True))
        received = next(r for r in rows if r[1] == f'Traslado recibido {cycle.transfer_number}')
        assert received[8] == f'Desde: {world.central.name}'
        back = {r[1].split(' TR-')[0]: r[8] for r in rows if str(r[1]).startswith(('Traslado anulado', 'Devolución'))}
        assert back == {
            'Traslado anulado': f'Iba a: {world.a.name}',
            'Devolución de traslado': f'No llegó a: {world.a.name}',
        }

        book = sheets(f'{BASE}inventory/movement-summary/export/?include_movements=true')
        assert any('Traslado enviado' in str(c) for row in book['EGRESOS'].iter_rows(values_only=True) for c in row)


class TestDocuments:
    def text(self, response):
        assert response.status_code == 200
        return '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)

    def test_transfer_guide(self, world):
        transfer = sent(world, notes='Frágil <b>cuidado</b>')
        client = client_for(world.central_keeper)
        movement = InventoryMovement.objects.filter(group_id=transfer['out_group_id']).first()

        for url in (f'{BASE}movements/groups/{transfer["out_group_id"]}/pdf/', f'{BASE}movements/{movement.pk}/pdf/'):
            text = self.text(client.get(url))
            for expected in (
                'GUÍA DE TRASLADO', transfer['guide_number'], transfer['transfer_number'],
                world.central.name, 'Proyecto Alfa', 'TRF-001', 'TRF-002', '10',
                'Entregado por', 'Transportado por', 'Recibido por', '<b>cuidado</b>',
            ):
                assert expected in text, expected
        assert 'ANULADO' not in text
        act(world.central_keeper, transfer, 'cancel', {'reason': 'x'})
        assert 'TRASLADO ANULADO' in self.text(client.get(f'{BASE}movements/groups/{transfer["out_group_id"]}/pdf/'))

    def test_reception_voucher(self, world):
        transfer = sent(world)
        data = act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, '5.5'))).json()
        text = self.text(client_for(world.keeper_a).get(f'{BASE}movements/groups/{data["in_group_id"]}/pdf/'))
        for expected in ('VALE DE INGRESO', 'Traslado recibido', transfer['transfer_number'], world.central.name):
            assert expected in text, expected

    def test_the_destination_gets_the_guide_and_nothing_else(self, world):
        transfer = sent(world)
        url = f'{URL}{transfer["id"]}/guide-pdf/'
        for user in (world.keeper_a, world.central_keeper, world.coordinator):
            text = self.text(client_for(user).get(url))
            assert 'GUÍA DE TRASLADO' in text and transfer['guide_number'] in text
        # The voucher of the origin stays closed to the destination.
        keeper = client_for(world.keeper_a)
        group = transfer['out_group_id']
        for closed in (f'{BASE}movements/groups/{group}/pdf/', f'{BASE}movements/groups/{group}/voucher/'):
            assert keeper.get(closed).status_code == 404
        assert client_for(world.keeper_b).get(url).status_code == 404
        assert client_for(world.requester).get(url).status_code == 403

    def test_the_guide_of_another_warehouse_is_a_404(self, world):
        transfer = sent(world)
        url = f'{BASE}movements/groups/{transfer["out_group_id"]}/pdf/'
        assert client_for(world.keeper_b).get(url).status_code == 404


class TestModel:
    def test_constraints(self, world):
        transfer = WarehouseTransfer.objects.get(pk=sent(world)['id'])
        line = transfer.items.first()
        for broken in (
            lambda: WarehouseTransfer.objects.filter(pk=transfer.pk).update(destination=transfer.origin),
            lambda: WarehouseTransfer.objects.filter(pk=transfer.pk).update(resolution='WRITE_OFF'),
            lambda: WarehouseTransferItem.objects.filter(pk=line.pk).update(quantity_sent=0),
            lambda: WarehouseTransferItem.objects.filter(pk=line.pk).update(quantity_received=line.quantity_sent + 1),
            lambda: WarehouseTransferItem.objects.filter(pk=line.pk).update(quantity_received=-1),
            lambda: WarehouseTransferItem.objects.create(transfer=transfer, inventory=line.inventory, quantity_sent=1),
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                broken()

    def test_admin_is_read_only(self, world, admin_client):
        transfer = sent(world)
        assert admin_client.get('/mgmt-panel/warehouse/warehousetransfer/').status_code == 200
        response = admin_client.get(f'/mgmt-panel/warehouse/warehousetransfer/{transfer["id"]}/change/')
        assert response.status_code == 200 and b'name="_save"' not in response.content
        assert admin_client.get('/mgmt-panel/warehouse/warehousetransfer/add/').status_code == 403


# ---------------------------------------------------------------------------
# Review round
# ---------------------------------------------------------------------------

BELL = chr(7)


class TestUnprintableText:
    @pytest.mark.parametrize('bad', [BELL, chr(0x202E), chr(0x200B)])
    def test_the_api_refuses_it_in_every_note(self, world, bad):
        text = f'x{bad}y'
        assert send(world, notes=text).status_code == 400
        transfer = sent(world)
        lines = reception((world.helmet, 9), (world.cable, '5.5'))
        assert act(world.keeper_a, transfer, 'receive', {**lines, 'note': text}).status_code == 400
        lines['items'][0]['line_note'] = text
        assert act(world.keeper_a, transfer, 'receive', {**lines, 'note': 'ok'}).status_code == 400
        assert act(world.central_keeper, transfer, 'cancel', {'reason': text}).status_code == 400
        receive_short(world, transfer)
        assert act(world.chief, transfer, 'resolve-difference', {'action': 'WRITE_OFF', 'note': text}).status_code == 400

    def test_line_breaks_are_fine(self, world):
        assert send(world, notes='línea 1\nlínea 2').status_code == 201

    def test_one_already_stored_does_not_break_the_exports(self, world):
        transfer = sent(world, notes='x')
        MovementGroup.objects.filter(pk=transfer['out_group_id']).update(notes=f'=1{BELL}+1')
        WarehouseTransfer.objects.filter(pk=transfer['id']).update(notes=f'{BELL}=2+2')
        client = client_for(world.chief)
        for url in (
            f'{BASE}inventory/movement-summary/export/?include_movements=true',
            f'{BASE}movements/export/?layout=excel_pcc', f'{BASE}movements/export/',
            f'{URL}export/',
        ):
            response = client.get(url)
            assert response.status_code == 200, url
            book = openpyxl.load_workbook(io.BytesIO(response.content))
            assert not any(
                cell.data_type == 'f' for sheet in book for row in sheet.iter_rows() for cell in row
            ), url


class TestSeparationOfDuties:
    BODY = {'action': 'WRITE_OFF', 'note': 'x'}

    @pytest.mark.parametrize('sender, receiver, resolver', [
        ('supervisor', 'keeper_a', 'supervisor'),
        ('central_keeper', 'supervisor', 'supervisor'),
        ('chief', 'chief', 'chief'),
    ])
    def test_who_took_part_cannot_settle_it(self, world, sender, receiver, resolver):
        transfer = sent(world, user=getattr(world, sender), lines=[(world.helmet, 5)])
        act(getattr(world, receiver), transfer, 'receive', reception((world.helmet, 0), note='x'))
        user = getattr(world, resolver)

        assert client_for(user).get(f'{URL}{transfer["id"]}/').json()['can_resolve'] is False
        body = error(act(user, transfer, 'resolve-difference', self.BODY), 403, 'RESOLUTION_REQUIRES_OTHER_PERSON')
        assert 'otro Jefe o Supervisor' in body['detail']
        assert not WarehouseTransfer.objects.get().resolution

        other = world.chief if resolver != 'chief' else world.supervisor
        assert client_for(other).get(f'{URL}{transfer["id"]}/').json()['can_resolve'] is True
        assert act(other, transfer, 'resolve-difference', self.BODY).status_code == 200


class TestTrace:
    def test_export_has_one_row_per_line_with_who_did_what(self, world):
        different = receive_short(world, sent(world))
        act(world.chief, different, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'Se perdió'})
        cancelled = sent(world, user=world.keeper_a, origin=world.a, destination=world.b, lines=[(world.helmet, 1)])
        act(world.keeper_a, cancelled, 'cancel', {'reason': 'No salió'})

        def rows(user, query=''):
            response = client_for(user).get(f'{URL}export/?{query}')
            assert response.status_code == 200
            values = list(openpyxl.load_workbook(io.BytesIO(response.content)).active.iter_rows(values_only=True))
            return [dict(zip(values[0], row)) for row in values[1:]]

        everything = rows(world.chief)
        assert [r['N° de traslado'] for r in everything] == [
            cancelled['transfer_number'], different['transfer_number'], different['transfer_number'],
        ]
        line = everything[1]
        assert (line['Enviado'], line['Recibido'], line['Diferencia']) == (10, 7, 3)
        assert line['Conciliación'] == 'Dar de baja' and line['Nota de la conciliación'] == 'Se perdió'
        assert (line['Enviado por'], line['Recibido por'], line['Conciliado por']) == (
            'T_Central Prueba', 'T_Keeper_A Prueba', 'T_Chief Prueba',
        )
        assert line['N° de guía'] == different['guide_number']
        assert everything[0]['Motivo de anulación'] == 'No salió' and everything[0]['Recibido'] is None
        assert [r['N° de traslado'] for r in rows(world.chief, 'status=CANCELLED')] == [cancelled['transfer_number']]
        assert rows(world.keeper_b) == [everything[0]]
        assert client_for(world.requester).get(f'{URL}export/').status_code == 403

    def test_units_pending_resolution(self, world):
        different = receive_short(world, sent(world))

        def pending(user):
            return client_for(user).get(f'{BASE}inventory/summary/').json()['pending_resolution_units']

        assert [pending(u) for u in (world.chief, world.central_keeper, world.keeper_a, world.keeper_b)] == [3, 3, 3, 0]
        act(world.chief, different, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'})
        assert pending(world.chief) == 0

    def test_todays_counters_leave_transfers_apart(self, world):
        transfer = sent(world)
        act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, '5.5')))
        data = client_for(world.chief).get(f'{BASE}inventory/summary/').json()
        assert (data['today_entries'], data['today_exits']) == (3, 0)            # the initial loads
        assert (data['today_transfer_entries'], data['today_transfer_exits']) == (2, 2)

    def test_the_summary_sheet_names_the_transfers(self, world):
        client = client_for(world.chief)

        def header():
            response = client.get(f'{BASE}inventory/movement-summary/export/')
            return [c.value for c in openpyxl.load_workbook(io.BytesIO(response.content)).active[1]]

        assert not any('TRASLADOS' in str(h) for h in header())
        sent(world)
        assert header()[-1] == 'TRASLADOS ENVIADOS (EN EGRESOS)'


class TestOptionsAndSources:
    @pytest.mark.parametrize('path', [
        '', 'summary/', 'export/', '1/', '1/guide-pdf/', '1/receive/', '1/cancel/', '1/resolve-difference/',
    ])
    def test_options(self, world, path):
        sent(world)
        response = client_for(world.chief).options(f'{URL}{path}')
        assert response.status_code == 200

    @pytest.mark.parametrize('endpoint', ['entry', 'batch-entry'])
    def test_manual_transfer_in_only_in_the_central(self, world, endpoint):
        def enter(user, warehouse):
            line = {'inventory': world.helmet.pk, 'quantity': '1'}
            body = {'warehouse': warehouse.pk, 'source_type': 'TRANSFER_IN'}
            body.update({'items': [line]} if endpoint == 'batch-entry' else line)
            return client_for(user).post(f'{BASE}movements/{endpoint}/', body, format='json')

        body = error(enter(world.keeper_a, world.a), 400, 'USE_TRANSFER_ENDPOINT')
        assert 'Por recibir' in body['detail'] and stock(world.a, world.helmet) == 8
        assert enter(world.central_keeper, world.central).status_code == 201


class TestSafetyNets:
    def test_stock_limit_on_reception_leaves_nothing(self, world):
        InventoryStock.objects.filter(warehouse=world.a, inventory=world.helmet).update(
            quantity=Decimal('999999999'),
        )
        transfer = sent(world, lines=[(world.helmet, 5)])
        before = MovementGroup.objects.count()

        error(act(world.keeper_a, transfer, 'receive', reception((world.helmet, 5))), 400, 'STOCK_LIMIT_EXCEEDED')

        assert MovementGroup.objects.count() == before
        assert WarehouseTransfer.objects.get().status == 'IN_TRANSIT'

    def test_a_failure_after_the_exit_burns_no_guide(self, world):
        first = sent(world, lines=[(world.helmet, 1)])
        with mock.patch.object(WarehouseTransferItem.objects, 'bulk_create', side_effect=RuntimeError('boom')):
            client = client_for(world.chief)
            client.raise_request_exception = False
            response = client.post(URL, payload(world.central, world.a, (world.helmet, 2)), format='json')
        assert response.status_code == 500
        assert stock(world.central, world.helmet) == 49 and WarehouseTransfer.objects.count() == 1
        second = sent(world, lines=[(world.helmet, 3)])
        assert int(second['guide_number'][-6:]) == int(first['guide_number'][-6:]) + 1

    def test_an_unrelated_integrity_error_is_not_disguised(self, world):
        transfer = sent(world)
        with mock.patch.object(movements, 'register_entry_batch', side_effect=IntegrityError('chk_x')) as entry:
            with pytest.raises(IntegrityError):
                transfers.cancel_transfer(user=world.chief, transfer_id=transfer['id'], reason='x')
        assert entry.call_count == 1

    def test_a_stale_read_cannot_receive_twice(self, world):
        transfer = sent(world)
        stale = WarehouseTransfer.objects.get(pk=transfer['id'])
        body = reception((world.helmet, 10), (world.cable, '5.5'))
        assert act(world.keeper_a, transfer, 'receive', body).status_code == 200
        for action, data in (('receive', body), ('cancel', {'reason': 'x'})):
            fresh = WarehouseTransfer.objects.get(pk=stale.pk)
            fresh.status = 'IN_TRANSIT'     # as if the row lock had not serialized the two
            with mock.patch.object(transfers, '_locked_transfer', return_value=fresh):
                error(act(world.chief, transfer, action, data), 409, 'TRANSFER_NOT_IN_TRANSIT')
        assert (stock(world.a, world.helmet), stock(world.central, world.helmet)) == (18, 40)

    def test_the_database_refuses_incoherent_states(self, world):
        transfer = WarehouseTransfer.objects.get(pk=sent(world)['id'])
        for values in (
            {'status': 'ANYTHING'},
            {'status': 'RECEIVED'},
            {'status': 'CANCELLED'},
            {'difference_note': 'x'},
            {'received_at': timezone.now()},
            {'cancel_reason': 'x'},
            {'resolution_note': 'x'},
            {'return_group_id': transfer.out_group_id},
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                WarehouseTransfer.objects.filter(pk=transfer.pk).update(**values)

    def test_the_guide_prints_plain_quantities_and_signatures(self, world):
        transfer = sent(world)
        response = client_for(world.chief).get(f'{URL}{transfer["id"]}/guide-pdf/')
        text = '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)
        assert '10.000' not in text and '10' in text and '5.5' in text
        for label in ('Entregado por', 'Transportado por', 'Recibido por'):
            assert label in text


def test_a_workbook_import_after_a_transfer_only_adds_its_own_rows(world):
    from .test_import_confirm import confirm, preview
    from .import_workbooks import standard_workbook

    transfer = sent(world)
    in_transit = stock(world.central, world.helmet)

    imported, _already = confirm(preview(standard_workbook(), world.central_keeper), world.central_keeper)

    assert imported.status == 'CONFIRMED'
    assert stock(world.central, world.helmet) == in_transit
    assert client_for(world.chief).get(f'{URL}{transfer["id"]}/').json()['status'] == 'IN_TRANSIT'
    response = act(world.keeper_a, transfer, 'receive', reception((world.helmet, 10), (world.cable, '5.5')))
    assert response.status_code == 200
