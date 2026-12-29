"""
SYSPCC-047 · QA: frontend <-> backend. Each call of ``frontend/src/api/almacen.js`` used by the
transfer screens, with exactly the parameters and body types the screens send, and the fields they
read back.
"""
import json
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone

from apps.warehouse.models import InventoryStock

from .qa6_support import BASE, URL, client_for, load, pdf_text, qa_world, sheet_dicts

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db):
    w = qa_world()
    load(w, w.central, w.helmet, 40)
    load(w, w.central, w.cable, '20.5')
    return w


def create_like_the_screen(world, user=None, **body):
    """``TransferSendForm``: ids and quantities as JSON NUMBERS; notes/date only when filled."""
    payload = {
        'origin': world.central.pk, 'destination': world.a.pk,
        'items': [{'inventory': world.helmet.pk, 'quantity': 10}, {'inventory': world.cable.pk, 'quantity': 5.5}],
        **body,
    }
    return client_for(user or world.central_keeper).post(
        URL, json.dumps(payload), content_type='application/json',
    )


def post_json(user, path, body):
    return client_for(user).post(path, json.dumps(body), content_type='application/json')


def get(user, path, params=None):
    return client_for(user).get(f'{BASE}{path}', params or {})


def test_send_form_loads_destinations_and_stock_then_sends(world):
    destinations = get(world.central_keeper, 'warehouses/destinations/').json()
    assert [set(w) >= {'id', 'name'} for w in destinations] == [True, True, True]

    items = get(world.central_keeper, 'inventory/', {'no_page': True, 'warehouse': world.central.pk}).json()
    items = items['results'] if isinstance(items, dict) else items
    row = next(i for i in items if i['id'] == world.cable.pk)
    assert Decimal(str(row['scope_stock'])) == Decimal('20.5')
    assert (row['product_code'], row['unit']) == ('TRF-002', 'M') and row['description']

    data = create_like_the_screen(world, notes='Para obra', movement_date=timezone.localdate().isoformat()).json()
    assert data['transfer_number'].startswith('TR-') and data['guide_number'].startswith('GR-')
    assert data['destination']['name'] == world.a.name
    assert isinstance(data['id'], int) and isinstance(data['out_group_id'], int)
    assert [line['quantity_sent'] for line in data['items']] == ['10.000', '5.500']


def test_insufficient_stock_has_the_shape_the_form_marks_lines_with(world):
    response = create_like_the_screen(world, items=[
        {'inventory': world.helmet.pk, 'quantity': 41}, {'inventory': world.cable.pk, 'quantity': 1},
    ])
    body = response.json()
    assert (response.status_code, body['code']) == (409, 'INSUFFICIENT_STOCK')
    assert body['items'] == [
        {'inventory': world.helmet.pk, 'product_code': 'TRF-001', 'available': '40.000', 'requested': '41.000'},
    ]
    assert isinstance(body['detail'], str) and 'TRF-001' in body['detail']


@pytest.mark.parametrize('params', [
    # «Por recibir», «Enviados», «Historial», «Diferencias por conciliar»
    {'direction': 'incoming', 'status': 'IN_TRANSIT', 'ordering': 'created_at'},
    {'direction': 'outgoing'},
    {},
    {'status': 'IN_TRANSIT', 'direction': 'outgoing', 'date_from': '2000-01-01', 'date_to': '2100-01-01',
     'search': 'TRF-001'},
])
@pytest.mark.parametrize('all_warehouses', [False, True])
def test_lists_with_the_params_of_each_tab(world, params, all_warehouses):
    create_like_the_screen(world)
    incoming = params.get('direction') == 'incoming'
    user, store = (world.keeper_a, world.a) if incoming else (world.central_keeper, world.central)
    query = {**params, 'page': 1, 'page_size': 25}
    if not all_warehouses:
        query['warehouse'] = store.pk
    response = get(world.chief if all_warehouses else user, 'transfers/', query)

    assert response.status_code == 200, response.json()
    body = response.json()
    assert body['count'] == 1
    row = body['results'][0]
    for key in (
        'id', 'transfer_number', 'guide_number', 'movement_date', 'items_count', 'status',
        'status_display', 'can_receive', 'difference',
    ):
        assert key in row, key
    assert row['origin']['name'] == world.central.name and row['destination']['name'] == world.a.name
    assert row['items_count'] == 2
    assert row['can_receive'] is (incoming or all_warehouses)


def test_pending_differences_list_and_pagination(world):
    pks = []
    for quantity in range(1, 28):
        pks.append(create_like_the_screen(world, items=[{'inventory': world.helmet.pk, 'quantity': 1}],
                                          notes=str(quantity)).json()['id'])
        if quantity == 13:                                    # stay under the 30/min of the sender
            break
    for pk in pks[:2]:
        post_json(world.keeper_a, f'{URL}{pk}/receive/',
                  {'items': [{'inventory': world.helmet.pk, 'quantity_received': 0}], 'note': 'x'})
    body = get(world.chief, 'transfers/', {
        'pending_resolution': 'true', 'ordering': 'created_at', 'page': 1, 'page_size': 25,
        'warehouse': world.central.pk,
    }).json()
    assert [r['id'] for r in body['results']] == pks[:2]
    page2 = get(world.chief, 'transfers/', {'page': 2, 'page_size': 10}).json()
    assert (page2['count'], len(page2['results'])) == (13, 3)


def test_badges_dashboard_and_entry_warning(world):
    create_like_the_screen(world)
    badge = get(world.keeper_a, 'transfers/summary/', {'warehouse': world.a.pk}).json()
    assert badge == {'incoming_in_transit': 1, 'outgoing_in_transit': 0, 'pending_resolution': 0}
    assert set(get(world.chief, 'transfers/summary/').json()) == set(badge)

    data = get(world.keeper_a, 'inventory/summary/', {'warehouse': world.a.pk}).json()
    assert (data['incoming_in_transit_units'], data['outgoing_in_transit_units']) == (15.5, 0.0)
    assert data['pending_resolution_units'] == 0.0


def test_detail_receive_and_resolve_with_the_bodies_of_the_screens(world):
    pk = create_like_the_screen(world).json()['id']
    detail = get(world.keeper_a, f'transfers/{pk}/').json()
    for key in (
        'transfer_number', 'guide_number', 'status', 'origin', 'destination', 'created_by', 'created_at',
        'movement_date', 'notes', 'received_by', 'received_at', 'reception_date', 'difference_note',
        'cancelled_by', 'cancelled_at', 'cancel_reason', 'difference', 'items', 'out_group_id',
        'can_receive', 'can_cancel', 'can_resolve',
    ):
        assert key in detail, key
    assert detail['created_by'] == {'id': world.central_keeper.pk, 'full_name': 'T_Central Prueba'}
    assert set(detail['items'][0]) >= {
        'inventory', 'quantity_sent', 'quantity_received', 'difference', 'line_note', 'origin_location',
    }

    received = post_json(world.keeper_a, f'{URL}{pk}/receive/', {
        'items': [
            {'inventory': world.helmet.pk, 'quantity_received': 8},
            {'inventory': world.cable.pk, 'quantity_received': 5.5},
        ],
        'note': 'Faltaron 2', 'reception_date': timezone.localdate().isoformat(),
    })
    assert received.status_code == 200, received.json()
    body = received.json()
    assert body['difference'] == {
        'has_difference': True, 'resolved': False, 'resolution': None, 'resolution_note': '',
        'resolved_by': None, 'resolved_at': None,
    }
    assert body['received_by']['id'] == world.keeper_a.pk

    resolved = post_json(world.supervisor, f'{URL}{pk}/resolve-difference/',
                         {'action': 'RETURN_TO_ORIGIN', 'note': 'Regresó'})
    assert resolved.status_code == 200, resolved.json()
    difference = resolved.json()['difference']
    assert difference['resolved_by']['full_name'] and difference['resolved_at']
    assert difference['resolution'] == 'RETURN_TO_ORIGIN'


def test_cancel_body_of_the_dialog(world):
    pk = create_like_the_screen(world).json()['id']
    response = post_json(world.central_keeper, f'{URL}{pk}/cancel/', {'reason': 'No salió'})
    body = response.json()
    assert response.status_code == 200, body
    assert (body['status'], body['cancel_reason']) == ('CANCELLED', 'No salió')
    assert body['cancelled_by']['full_name'] and body['cancelled_at']


def test_stale_screen_gets_the_codes_the_frontend_reloads_on(world):
    pk = create_like_the_screen(world).json()['id']
    post_json(world.central_keeper, f'{URL}{pk}/cancel/', {'reason': 'x'})
    lines = {'items': [{'inventory': world.helmet.pk, 'quantity_received': 10}]}
    for path, body, code, user in (
        ('receive', lines, 'TRANSFER_NOT_IN_TRANSIT', world.keeper_a),
        ('cancel', {'reason': 'x'}, 'TRANSFER_NOT_IN_TRANSIT', world.chief),
        ('resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'}, 'TRANSFER_HAS_NO_DIFFERENCE', world.chief),
    ):
        response = post_json(user, f'{URL}{pk}/{path}/', body)
        assert (response.status_code, response.json()['code']) == (409, code), path
        assert isinstance(response.json()['detail'], str)


def test_history_export_with_the_filters_of_the_list_and_errors_readable_from_a_blob(world):
    create_like_the_screen(world)
    params = {'status': 'IN_TRANSIT', 'direction': 'outgoing', 'search': 'casco', 'warehouse': world.central.pk}
    response = get(world.central_keeper, 'transfers/export/', params)
    assert len(sheet_dicts(response)) == 2
    assert response['Content-Disposition'].endswith('.xlsx"')
    refused = get(world.keeper_b, 'transfers/export/', {'warehouse': world.central.pk})
    assert refused.status_code == 403 and refused.json()['code'] == 'WAREHOUSE_FORBIDDEN'


def test_guide_pdf_route(world):
    data = create_like_the_screen(world).json()
    response = get(world.keeper_a, f'transfers/{data["id"]}/guide-pdf/')
    assert data['guide_number'] in pdf_text(response)


def test_movements_kardex_voucher_and_movement_export_carry_the_transfer(world):
    pk = create_like_the_screen(world).json()['id']
    detail = post_json(world.keeper_a, f'{URL}{pk}/receive/', {'items': [
        {'inventory': world.helmet.pk, 'quantity_received': 10},
        {'inventory': world.cable.pk, 'quantity_received': 5.5},
    ]}).json()

    rows = get(world.keeper_a, 'movements/', {
        'transfers': 'true', 'page': 1, 'page_size': 25, 'warehouse': world.a.pk,
    }).json()['results']
    assert len(rows) == 2
    for row in rows:
        transfer = row['transfer']
        assert (transfer['id'], transfer['transfer_number'], transfer['kind'], transfer['label']) == (
            pk, detail['transfer_number'], 'RECEIVED', 'Traslado recibido',
        )
        assert transfer['warehouse']['name'] == world.central.name

    kardex = get(world.central_keeper, f'inventory/{world.helmet.pk}/kardex/', {'warehouse': world.central.pk}).json()
    assert kardex['movements'][-1]['transfer']['kind'] == 'SENT'
    assert kardex['movements'][0]['transfer'] is None

    movement = kardex['movements'][-1]
    voucher = get(world.central_keeper, f'movements/{movement["id"]}/voucher/').json()
    assert voucher['destination_type'] == 'WAREHOUSE'
    assert voucher['transfer']['warehouse']['name'] == world.a.name

    exported = get(world.keeper_a, 'movements/export/', {'transfers': 'true', 'warehouse': world.a.pk})
    assert len(sheet_dicts(exported)) == 2


def test_location_of_the_origin_follows_the_site_store(world):
    load(world, world.a, world.helmet, 5)
    InventoryStock.objects.filter(warehouse=world.a, inventory=world.helmet).update(site_location='Rack 7')
    data = create_like_the_screen(
        world, user=world.keeper_a, origin=world.a.pk, destination=world.central.pk,
        items=[{'inventory': world.helmet.pk, 'quantity': 1}],
    ).json()
    assert data['items'][0]['origin_location'] == 'Rack 7'
    assert get(world.central_keeper, f'transfers/{data["id"]}/').json()['items'][0]['origin_location'] is None


def test_a_rate_limited_action_answers_429(world, monkeypatch):
    from apps.warehouse.throttling import WarehouseTransferThrottle

    monkeypatch.setattr(WarehouseTransferThrottle, 'THROTTLE_RATES', {'warehouse_transfer': '1/min'})
    pk = create_like_the_screen(world).json()['id']
    assert post_json(world.central_keeper, f'{URL}{pk}/cancel/', {'reason': 'x'}).status_code == 429
    # Reading is not an action: the screens keep working.
    for path in ('transfers/', f'transfers/{pk}/', 'transfers/summary/', 'warehouses/destinations/'):
        assert get(world.central_keeper, path).status_code == 200, path
