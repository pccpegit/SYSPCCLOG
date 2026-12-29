"""
SYSPCC-048 · QA: the delicate points of the reviews (S6-1/W-2, W-1, W-3, mid-course switch,
``expected_destination_mode`` and ``can_reverse`` against what the server really allows).
"""
from decimal import Decimal

import pytest
from django.db import transaction

from apps.core.enums import RoleChoices as R
from apps.warehouse.models import WarehouseDispatch, WarehouseTransfer
from apps.warehouse.services.dispatch_totals import net_dispatched_by_item

from . import qa7_support as q

pytestmark = pytest.mark.django_db

API = q.API


@pytest.fixture
def w():
    world = q.build_world()
    q.set_switch(world.store)
    return world


def delivered(item) -> Decimal:
    return net_dispatched_by_item([item.pk]).get(item.pk, Decimal('0'))


def send(w, rq, *lines):
    response = q.deliver(w, rq, *lines)
    assert response.status_code == 201, response.content
    body = response.json()
    return body['delivery']['id'], WarehouseTransfer.objects.get(pk=body['transfer']['id'])


def settle(w, transfer, action='RETURN_TO_ORIGIN'):
    response = q.resolve(w, transfer.pk, action)
    assert response.status_code == 200, response.content
    return response.json()


def got(w, transfer, **quantities):
    response = q.receive(w, transfer.pk, {getattr(w, k): v for k, v in quantities.items()})
    assert response.status_code == 200, response.content


# ── S6-1 / W-2 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('status', ['IN_STOCK', 'QUALITY_APPROVED'])
@pytest.mark.parametrize('sent, received', [
    ('10', '8'), ('10', '0'), ('2.5', '0'), ('2.5', '2'),
])
def test_returning_the_shortfall_frees_exactly_that_much(w, status, sent, received):
    rq = q.make_rq(w, status=status)
    line = rq.lines[0]
    user = w.keeper if status == 'IN_STOCK' else w.coordinator
    response = q.deliver(w, rq, (line, sent), user=user)
    assert response.status_code == 201, response.content
    transfer = WarehouseTransfer.objects.get()
    got(w, transfer, helmet=received)
    missing = Decimal(sent) - Decimal(received)

    body = settle(w, transfer)

    assert body['request_delivery_adjusted'] is True
    assert delivered(line) == Decimal(received)
    assert q.stock(w.central, w.helmet) == 100 - Decimal(received)
    assert q.stock(w.store, w.helmet) == Decimal(received)
    remaining = 10 - Decimal(received)
    over = q.deliver(w, rq, (line, remaining + 1), user=user)
    assert over.status_code == 409 and over.json()['code'] == 'DELIVERY_LINES_INVALID'
    assert q.deliver(w, rq, (line, remaining), user=user).status_code == 201
    assert delivered(line) == 10 and missing > 0


@pytest.mark.parametrize('status', [
    'DISPATCHED_TO_SITE', 'DELIVERED', 'USER_CONFORMITY', 'CLAIM_IN_REVIEW', 'CLOSED', 'CANCELLED',
])
def test_a_request_past_the_delivery_keeps_its_quantities(w, status):
    rq = q.make_rq(w)
    _, transfer = send(w, rq, (rq.lines[0], 10))
    got(w, transfer, helmet=8)
    q.set_status(rq, status)

    body = settle(w, transfer)

    assert body['request_delivery_adjusted'] is False
    assert q.stock(w.central, w.helmet) == 92
    assert delivered(rq.lines[0]) == 10
    assert WarehouseDispatch.objects.filter(request=rq).count() == 1
    rq.refresh_from_db()
    assert rq.status == status


def test_the_shortfall_of_a_product_on_two_lines_is_charged_to_the_last_one(w):
    rq = q.make_rq(w, lines=((4, 'helmet'), (6, 'helmet')))
    one, two = rq.lines
    _, transfer = send(w, rq, (one, 4), (two, 6))
    got(w, transfer, helmet=1)

    settle(w, transfer)

    assert (delivered(one), delivered(two)) == (Decimal('1'), Decimal('0'))
    assert q.stock(w.central, w.helmet) == 99


def test_the_automatic_dispatch_sends_only_what_was_returned_and_the_lists_see_it(w):
    rq = q.make_rq(w, lines=((10, 'helmet'), (4, 'cable')))
    _, transfer = send(w, rq, (rq.lines[0], 10), (rq.lines[1], 4))
    listed = q.client_for(w.keeper).get(f'{API}pending-requests/deliverable/').json()
    assert rq.pk not in [row['id'] for row in listed['results']]
    got(w, transfer, helmet=7, cable=4)
    settle(w, transfer)

    listed = q.client_for(w.keeper).get(f'{API}pending-requests/deliverable/').json()
    assert rq.pk in [row['id'] for row in listed['results']]
    q.engine(rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')

    second = WarehouseTransfer.objects.exclude(pk=transfer.pk).get()
    assert list(second.items.values_list('inventory_id', 'quantity_sent')) == [
        (w.helmet.pk, Decimal('3'))]
    assert q.stock(w.central, w.helmet) == 90


# ── W-1: claim cycle with the original delivery already received ─────────────

def test_claim_cycle_after_the_reception_cannot_redeliver_through_the_request(w):
    """
    Known limitation (W-1), pinned so a change is noticed: the original delivery cannot be
    reversed, the new dispatch moves nothing and the replacement reaches the site only with a
    transfer that is not linked to the request. The workflow itself does not get stuck.
    """
    rq = q.make_rq(w)
    dispatch_id, transfer = send(w, rq, (rq.lines[0], 10))
    q.engine(rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')
    got(w, transfer, helmet=10)
    q.engine(rq, w.site_keeper, R.SITE_WAREHOUSE, 'WAREHOUSE_RECORDS_UPDATED')
    q.engine(rq, w.requester, R.REQUESTER, 'USER_CLAIMED')
    for action in ('SUPPLIER_CLAIM_SENT', 'SUPPLIER_REPLACEMENT_RECEIVED', 'QUALITY_APPROVED'):
        q.engine(rq, w.coordinator, R.LOGISTICS_COORDINATOR, action)

    refused = q.reverse(w, rq, dispatch_id)
    assert refused.status_code == 409
    assert refused.json()['code'] == 'DELIVERY_ALREADY_RECEIVED'
    over = q.deliver(w, rq, (rq.lines[0], 1), user=w.coordinator)
    assert over.status_code == 409 and over.json()['code'] == 'DELIVERY_LINES_INVALID'

    assert q.engine(rq, w.coordinator, R.LOGISTICS_COORDINATOR, 'DISPATCHED') == (
        'DISPATCHED_TO_SITE')
    assert WarehouseTransfer.objects.count() == 1 and q.stock(w.central, w.helmet) == 90
    manual = q.client_for(w.chief).post(f'{API}transfers/', {
        'origin': w.central.pk, 'destination': w.store.pk,
        'items': [{'inventory': w.helmet.pk, 'quantity': '1'}],
    }, format='json')
    assert manual.status_code == 201 and manual.json()['request'] is None


# ── W-3: in transit while the request moved on ───────────────────────────────

@pytest.mark.parametrize('status', ['CANCELLED', 'CLAIM_IN_REVIEW', 'CLOSED', 'DELIVERED'])
def test_in_transit_of_a_closed_request_can_be_received_and_settled(w, status):
    rq = q.make_rq(w)
    dispatch_id, transfer = send(w, rq, (rq.lines[0], 5))
    q.set_status(rq, status)

    refused = q.reverse(w, rq, dispatch_id).json()
    assert refused['code'] == 'RQ_NOT_REVERSIBLE_STATE'
    assert 'aunque sea cero' in refused['detail']
    cancel = q.client_for(w.chief).post(
        f'{API}transfers/{transfer.pk}/cancel/', {'reason': 'x'}, format='json').json()
    assert cancel['code'] == 'TRANSFER_LINKED_TO_REQUEST'
    # Both texts end in the way out that does work: receive (even zero) and settle.
    assert 'aunque sea cero' in cancel['detail']

    got(w, transfer, helmet=0)
    settle(w, transfer)
    assert q.stock(w.central, w.helmet) == 100
    store = q.client_for(w.chief).patch(
        f'{API}warehouses/{w.store.pk}/', {'is_active': False}, format='json')
    assert store.status_code == 200, store.content


def test_an_open_delivery_blocks_the_deactivation_but_not_the_switch(w):
    rq = q.make_rq(w)
    _, transfer = send(w, rq, (rq.lines[0], 5))
    url = f'{API}warehouses/{w.store.pk}/'

    blocked = q.client_for(w.chief).patch(url, {'is_active': False}, format='json')
    assert blocked.status_code == 409, blocked.content
    off = q.client_for(w.chief).patch(
        url, {'receives_request_deliveries': False}, format='json')
    assert off.status_code == 200
    got(w, transfer, helmet=5)
    assert q.stock(w.store, w.helmet) == 5


# ── switching between batches and halfway ────────────────────────────────────

@pytest.mark.parametrize('pattern', [
    (True, False, True), (False, True, False), (False, False, True), (True, True, False),
])
def test_stock_after_switching_between_batches(pattern):
    w = q.build_world()
    rq = q.make_rq(w)
    travelled = Decimal('0')
    for quantity, on in zip((2, 3, 5), pattern):
        q.set_switch(w.store, on)
        response = q.deliver(w, rq, (rq.lines[0], quantity))
        assert response.status_code == 201, response.content
        assert bool(response.json()['transfer']) is on
        travelled += quantity if on else 0
    q.set_switch(w.store, False)
    for transfer in WarehouseTransfer.objects.order_by('pk'):
        got(w, transfer, helmet=transfer.items.get().quantity_sent)

    assert q.stock(w.central, w.helmet) == 90
    assert q.stock(w.store, w.helmet) == travelled
    assert delivered(rq.lines[0]) == 10


# ── expected_destination_mode ────────────────────────────────────────────────

@pytest.mark.parametrize('on', [True, False])
def test_without_the_expected_mode_nothing_is_checked(on):
    w = q.build_world()
    q.set_switch(w.store, on)
    rq = q.make_rq(w)

    assert q.deliver(w, rq, (rq.lines[0], 3)).status_code == 201
    response = q.act(w, rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')

    assert response.status_code == 200, response.content
    assert WarehouseTransfer.objects.count() == (2 if on else 0)


def test_an_invalid_mode_on_the_delivery_is_a_400(w):
    rq = q.make_rq(w)
    response = q.deliver(w, rq, (rq.lines[0], 3), expected_destination_mode='OTHER')
    assert response.status_code == 400
    assert not WarehouseDispatch.objects.exists()


@pytest.mark.parametrize('user, role, status, code', [
    ('site_keeper', R.SITE_WAREHOUSE, 'IN_STOCK', 403),
    ('keeper', R.CENTRAL_WAREHOUSE, 'DISPATCHED_TO_SITE', 400),
    ('keeper', R.CENTRAL_WAREHOUSE, 'VALIDATED', 400),
])
def test_a_wrong_mode_never_hides_the_answer_of_the_workflow(w, user, role, status, code):
    rq = q.make_rq(w, status=status)

    response = q.act(
        w, rq, getattr(w, user), role, 'DISPATCHED', expected_destination_mode='CONSUMPTION')

    assert response.status_code == code, response.content
    assert response.json().get('code') != 'DELIVERY_DESTINATION_CHANGED'


def test_the_mode_is_ignored_on_any_other_action(w):
    rq = q.make_rq(w, status='VALIDATED')
    response = q.act(
        w, rq, w.coordinator, R.LOGISTICS_COORDINATOR, 'STOCK_CHECKED',
        extra_data={'has_stock': True}, expected_destination_mode='CONSUMPTION')
    assert response.status_code == 200, response.content


@pytest.mark.parametrize('on, expected', [(True, 'CONSUMPTION'), (False, 'TRANSFER')])
def test_the_dispatch_of_a_purchase_also_checks_the_mode(on, expected):
    w = q.build_world()
    q.set_switch(w.store, on)
    rq = q.make_rq(w, status='QUALITY_APPROVED')
    body = {'expected_destination_mode': expected}

    refused = q.act(w, rq, w.coordinator, R.LOGISTICS_COORDINATOR, 'DISPATCHED', **body)

    assert refused.status_code == 409, refused.content
    payload = refused.json()
    assert payload['error'] is True and payload['status_code'] == 409
    assert payload['code'] == 'DELIVERY_DESTINATION_CHANGED'
    rq.refresh_from_db()
    assert rq.status == 'QUALITY_APPROVED' and not WarehouseDispatch.objects.exists()
    # Confirming the new mode goes through.
    again = q.act(
        w, rq, w.coordinator, R.LOGISTICS_COORDINATOR, 'DISPATCHED',
        expected_destination_mode=payload['delivery_destination']['mode'])
    assert again.status_code == 200, again.content


# ── can_reverse says what the server does ────────────────────────────────────

def _delivery_in(w, state):
    """A request with one delivery left in ``state``; returns ``(rq, dispatch_id)``."""
    rq = q.make_rq(w)
    if state == 'consumption':
        q.set_switch(w.store, False)
        response = q.deliver(w, rq, (rq.lines[0], 4))
        return rq, response.json()['delivery']['id']
    dispatch_id, transfer = send(w, rq, (rq.lines[0], 4))
    if state == 'reversed':
        assert q.reverse(w, rq, dispatch_id).status_code == 201
    elif state != 'in_transit':
        received = {'received': 4, 'zero': 0}.get(state, 3)
        got(w, transfer, helmet=received)
        if state == 'returned':
            settle(w, transfer)
        elif state == 'written_off':
            settle(w, transfer, 'WRITE_OFF')
    return rq, dispatch_id


DELIVERY_STATES = (
    'consumption', 'in_transit', 'received', 'zero', 'short', 'returned', 'written_off', 'reversed',
)
RQ_STATUSES = (
    'IN_STOCK', 'QUALITY_APPROVED', 'DISPATCHED_TO_SITE', 'DELIVERED', 'CLOSED', 'CANCELLED',
    'CLAIM_IN_REVIEW',
)


@pytest.mark.parametrize('switch_now', [True, False])
@pytest.mark.parametrize('state', DELIVERY_STATES)
def test_can_reverse_matches_the_server_in_every_state(w, state, switch_now):
    rq, dispatch_id = _delivery_in(w, state)
    q.set_switch(w.store, switch_now)
    seen = set()
    for status in RQ_STATUSES:
        q.set_status(rq, status)
        for who in ('keeper', 'chief', 'coordinator'):
            user = getattr(w, who)
            listing = q.client_for(user).get(f'{API}pending-requests/{rq.pk}/picking/')
            offered = False
            if listing.status_code == 200:
                row = next(d for d in listing.json()['deliveries'] if d['id'] == dispatch_id)
                offered = row['can_reverse']
            with transaction.atomic():
                savepoint = transaction.savepoint()
                response = q.reverse(w, rq, dispatch_id, user=user)
                transaction.savepoint_rollback(savepoint)
            assert response.status_code in (201, 403, 409), response.content
            assert offered is (response.status_code == 201), (status, who, response.content)
            seen.add(offered)
    assert seen == ({True, False} if state in ('consumption', 'in_transit') else {False})
