"""
SYSPCC-048 · QA: each new or changed call of ``frontend/src/api/`` with exactly the parameters the
screens send, and the fields they read.
"""
import datetime

import pytest

from apps.core.enums import RoleChoices as R
from apps.warehouse.models import WarehouseTransfer

from . import qa7_support as q

pytestmark = pytest.mark.django_db

API = q.API


@pytest.fixture
def w():
    world = q.build_world()
    world.rq = q.make_rq(world, lines=((10, 'helmet'), (4, 'cable')))
    return world


def ok(response, status=200):
    assert response.status_code == status, response.content
    return response.json()


def test_warehouses_list_and_switch(w):
    """getWarehouses({page}) and updateWarehouse(id, {receives_request_deliveries})."""
    client = q.client_for(w.chief)
    rows = ok(client.get(f'{API}warehouses/', {'page': 1}))['results']
    site = next(row for row in rows if row['id'] == w.store.pk)
    assert (site['kind'], site['is_active'], site['receives_request_deliveries']) == (
        'PROJECT', True, False)
    updated = ok(client.patch(
        f'{API}warehouses/{w.store.pk}/', {'receives_request_deliveries': True}, format='json'))
    assert updated['receives_request_deliveries'] is True
    error = client.patch(
        f'{API}warehouses/{w.central.pk}/', {'receives_request_deliveries': True}, format='json')
    assert error.status_code == 400 and error.json()['code'] == 'REQUEST_DELIVERIES_PROJECT_ONLY'


def test_picking_deliver_and_reverse(w):
    """getRqPicking, deliverRqItems (with date, notes and mode) and reverseRqDelivery."""
    q.set_switch(w.store)
    client = q.client_for(w.keeper)
    base = f'{API}pending-requests/{w.rq.pk}/'
    notice = ok(client.get(base + 'picking/'))['delivery_destination']
    assert notice['mode'] == 'TRANSFER' and notice['warehouse']['name'] == w.store.name

    created = ok(client.post(base + 'deliver/', {
        'lines': [{'request_item_id': w.rq.lines[0].pk, 'quantity': '3'}],
        'movement_date': datetime.date.today().isoformat(), 'notes': 'Tanda 1',
        'expected_destination_mode': notice['mode'],
    }, format='json'), 201)
    transfer = WarehouseTransfer.objects.get()
    assert created['transfer']['id'] == transfer.pk
    assert created['transfer']['transfer_number'] == transfer.transfer_number
    assert created['transfer']['destination']['name'] == w.store.name
    assert created['picking']['delivery_destination']['mode'] == 'TRANSFER'
    row = created['picking']['deliveries'][0]
    assert row['transfer'] == {
        'id': transfer.pk, 'transfer_number': transfer.transfer_number,
        'status': 'IN_TRANSIT', 'status_display': 'En tránsito',
    }
    assert row['can_reverse'] is True

    ok(client.post(
        f'{base}deliveries/{row["id"]}/reverse/',
        {'reason': 'Error de conteo', 'movement_date': datetime.date.today().isoformat()},
        format='json'), 201)
    again = client.post(
        f'{base}deliveries/{row["id"]}/reverse/', {'reason': 'Otra vez'}, format='json')
    assert again.status_code == 409 and again.json()['code'] == 'ALREADY_REVERSED'


def test_the_refusals_the_screens_explain(w):
    """`delivery_destination` with DELIVERY_DESTINATION_CHANGED; `transfer` with a refusal."""
    q.set_switch(w.store)
    changed = q.deliver(
        w, w.rq, (w.rq.lines[0], 1), expected_destination_mode='CONSUMPTION')
    assert changed.status_code == 409
    body = changed.json()
    assert body['code'] == 'DELIVERY_DESTINATION_CHANGED'
    assert body['delivery_destination']['warehouse']['name'] == w.store.name

    created = ok(q.deliver(w, w.rq, (w.rq.lines[0], 1)), 201)
    ok(q.receive(w, created['transfer']['id'], {w.helmet: 1}))
    refused = q.reverse(w, w.rq, created['delivery']['id'])
    body = refused.json()
    assert (refused.status_code, body['code']) == (409, 'DELIVERY_ALREADY_RECEIVED')
    assert body['transfer']['status'] == 'RECEIVED' and body['detail']


@pytest.mark.parametrize('screen', ['warehouse_action', 'logistics_action', 'pendientes'])
def test_perform_action_as_each_screen_sends_it(w, screen):
    q.set_switch(w.store)
    body = {'action': 'DISPATCHED', 'expected_destination_mode': 'TRANSFER'}
    if screen == 'logistics_action':
        rq = q.make_rq(w, 'RQ-2026-0720', status='QUALITY_APPROVED')
        body.update(acting_role=R.LOGISTICS_COORDINATOR,
                    comments='Materiales despachados a Almacén de Obra.')
        user = w.coordinator
    else:
        rq, user = w.rq, w.keeper
        body.update(acting_role=R.CENTRAL_WAREHOUSE, comments='Despachado. Guia: 001.')

    ok(q.client_for(user).post(f'{q.RQ_API}{rq.pk}/action/', body, format='json'))

    assert WarehouseTransfer.objects.filter(request=rq).count() == 1


def test_transfers_of_a_request_list_detail_cancel_and_settle(w):
    """getTransfers({request, page, page_size}), getTransfer, cancelTransfer, resolve."""
    q.set_switch(w.store)
    created = ok(q.deliver(w, w.rq, (w.rq.lines[0], 10)), 201)
    pk = created['transfer']['id']
    ref = {'id': w.rq.pk, 'request_number': w.rq.rq_number}
    client = q.client_for(w.chief)
    listed = ok(client.get(
        f'{API}transfers/', {'request': str(w.rq.pk), 'page': 1, 'page_size': 20}))
    assert [(row['id'], row['request']) for row in listed['results']] == [(pk, ref)]
    detail = ok(client.get(f'{API}transfers/{pk}/'))
    assert detail['request'] == ref and detail['can_cancel'] is False
    assert detail.get('request_delivery_adjusted') is None
    cancel = client.post(f'{API}transfers/{pk}/cancel/', {'reason': 'x'}, format='json')
    assert cancel.json()['code'] == 'TRANSFER_LINKED_TO_REQUEST' and cancel.json()['detail']

    ok(q.receive(w, pk, {w.helmet: 9}))
    settled = ok(client.post(
        f'{API}transfers/{pk}/resolve-difference/',
        {'action': 'RETURN_TO_ORIGIN', 'note': 'acta'}, format='json'))
    assert settled['request_delivery_adjusted'] is True and settled['request_delivery_message']
    assert settled['difference']['resolution'] == 'RETURN_TO_ORIGIN'
    again = ok(client.get(f'{API}transfers/{pk}/'))
    assert again['request_delivery_adjusted'] is True


def test_request_detail_and_stock_availability(w):
    """getRequest (site_transfers, delivery_destination) and getStockAvailability."""
    q.set_switch(w.store)
    q.load(w, w.store, w.helmet, '7.5')
    created = ok(q.deliver(w, w.rq, (w.rq.lines[0], 3)), 201)
    ok(q.receive(w, created['transfer']['id'], {w.helmet: 2}))
    detail = ok(q.client_for(w.requester).get(f'{q.RQ_API}{w.rq.pk}/'))
    row = detail['site_transfers'][0]
    assert set(row) == {
        'id', 'transfer_number', 'guide_number', 'status', 'status_display', 'destination_name',
        'sent_at', 'received_at', 'has_difference', 'resolution', 'missing_units'}
    assert (row['has_difference'], row['missing_units'], row['resolution']) == (True, '1.000', None)
    assert datetime.datetime.fromisoformat(row['sent_at'])
    assert detail['delivery_destination']['warehouse']['name'] == w.store.name

    items = ok(q.client_for(w.chief).get(f'{q.RQ_API}{w.rq.pk}/stock-availability/'))['items']
    assert [item['project_warehouse_stock'] for item in items] == ['9.500', '0.000']
