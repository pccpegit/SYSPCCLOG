"""
SYSPCC-048 · QA: the management workflow is the same with the switch off and on.

Each path is walked end to end through ``POST /requests/{id}/action/`` twice. Every step records
who acted and where the request ended, and two other roles try the same action (refused alike).
Only the warehouse side may differ.
"""
from decimal import Decimal

import pytest

from apps.core.enums import RoleChoices as R
from apps.warehouse.models import WarehouseDispatch, WarehouseTransfer

from . import qa7_support as q

pytestmark = pytest.mark.django_db

WITHIN = {'classification': 'BC_WITHIN_PROPOSAL'}

# (user attribute, role, action, extra_data, expected status)
TO_VALIDATED = [
    ('requester', R.REQUESTER, 'SUBMITTED', None, 'SUBMITTED'),
    ('resident', R.PROJECT_RESIDENT, 'TECHNICAL_APPROVED', None, 'TECHNICAL_APPROVED'),
    ('control', R.PROJECT_CONTROL, 'BUDGET_CLASSIFIED', WITHIN, 'VALIDATED'),
]
DISPATCH_FROM_STOCK = ('keeper', R.CENTRAL_WAREHOUSE, 'DISPATCHED', None, 'DISPATCHED_TO_SITE')
DISPATCH_PURCHASE = (
    'coordinator', R.LOGISTICS_COORDINATOR, 'DISPATCHED', None, 'DISPATCHED_TO_SITE')
SITE = ('site_keeper', R.SITE_WAREHOUSE, 'WAREHOUSE_RECORDS_UPDATED', None, 'DELIVERED')
CONFORMITY = [
    ('requester', R.REQUESTER, 'USER_CONFIRMED', None, 'USER_CONFORMITY'),
    ('coordinator', R.LOGISTICS_COORDINATOR, 'CLOSED', None, 'CLOSED'),
]


def _coord(action, status, extra=None):
    return ('coordinator', R.LOGISTICS_COORDINATOR, action, extra, status)


FROM_STOCK = TO_VALIDATED + [
    _coord('STOCK_CHECKED', 'IN_STOCK', {'has_stock': True}),
    DISPATCH_FROM_STOCK, SITE, *CONFORMITY,
]
PURCHASE_UNTIL_QUALITY = TO_VALIDATED + [
    _coord('STOCK_CHECKED', 'REQUIRES_PURCHASE', {'has_stock': False}),
    _coord('QUOTE_REQUESTED', 'QUOTING'),
    _coord('QUOTE_COMPARED', 'QUOTE_COMPARISON'),
    _coord('QUOTE_SELECTED', 'QUOTE_SELECTED'),
    ('control', R.PROJECT_CONTROL, 'QUOTE_COST_APPROVED', None, 'QUOTE_COST_APPROVED'),
    _coord('PO_GENERATED', 'PO_GENERATED'),
    _coord('RECEIVED', 'RECEIVING'),
    _coord('QUALITY_APPROVED', 'QUALITY_APPROVED'),
]
CLAIM_CYCLE = [
    _coord('SUPPLIER_CLAIM_SENT', 'SUPPLIER_CLAIM_SENT'),
    _coord('SUPPLIER_REPLACEMENT_RECEIVED', 'SUPPLIER_REPLACEMENT_RECEIVED'),
    _coord('QUALITY_APPROVED', 'QUALITY_APPROVED'),
    DISPATCH_PURCHASE, SITE,
]
PATHS = {
    'from_stock': FROM_STOCK,
    'purchase': PURCHASE_UNTIL_QUALITY + [DISPATCH_PURCHASE, SITE, *CONFORMITY],
    'quality_rejected': PURCHASE_UNTIL_QUALITY[:-1] + [
        _coord('QUALITY_REJECTED', 'QUALITY_REJECTED'), *CLAIM_CYCLE, *CONFORMITY],
    'user_claim': PURCHASE_UNTIL_QUALITY + [
        DISPATCH_PURCHASE, SITE,
        ('requester', R.REQUESTER, 'USER_CLAIMED', None, 'CLAIM_IN_REVIEW'),
        *CLAIM_CYCLE, *CONFORMITY],
    'cancelled_on_the_way': TO_VALIDATED + [
        _coord('STOCK_CHECKED', 'IN_STOCK', {'has_stock': True}),
        DISPATCH_FROM_STOCK,
        ('requester', R.REQUESTER, 'CANCELLED', None, 'CANCELLED')],
}


def _walk(w, rq, steps):
    trace = []
    for index, (who, role, action, extra, expected) in enumerate(steps):
        # Somebody else, with their own role, is refused (CANCELLED has its own rule).
        refused = []
        if action != 'CANCELLED':
            for other, other_role in (
                ('site_keeper', R.SITE_WAREHOUSE), ('supervisor', R.LOGISTICS_SUPERVISOR),
            ):
                if other_role != role:
                    response = q.act(w, rq, getattr(w, other), other_role, action,
                                     **({'extra_data': extra} if extra else {}))
                    refused.append(response.status_code)
                    assert response.status_code in (400, 403, 404), (index, action, other)
        response = q.act(w, rq, getattr(w, who), role, action,
                         **({'extra_data': extra} if extra else {}))
        assert response.status_code == 200, (index, action, response.content)
        rq.refresh_from_db()
        assert rq.status == expected, (index, action, rq.status)
        trace.append((who, role, action, rq.status, rq.current_step, tuple(refused)))
    return trace


@pytest.mark.parametrize('path', PATHS)
def test_same_roles_and_states_with_the_switch_off_and_on(path):
    w = q.build_world()
    traces, transfers = {}, {}
    for number, on in (('RQ-2026-0810', False), ('RQ-2026-0811', True)):
        q.set_switch(w.store, on)
        rq = q.make_rq(w, number, status='DRAFT', lines=((3, 'helmet'), (2, 'cable')))
        before = WarehouseTransfer.objects.count()
        traces[on] = _walk(w, rq, PATHS[path])
        transfers[on] = WarehouseTransfer.objects.count() - before
        # Delivered once, whatever the loops of the path.
        assert sorted(
            (i.request_item_id, i.quantity_dispatched)
            for d in WarehouseDispatch.objects.filter(request=rq) for i in d.items.all()
        ) == [(rq.lines[0].pk, Decimal('3')), (rq.lines[1].pk, Decimal('2'))]

    assert traces[False] == traces[True]
    assert transfers == {False: 0, True: 1}
    # The transfer is still in transit: no transition waited for the reception.
    transfer = WarehouseTransfer.objects.get()
    assert transfer.status == 'IN_TRANSIT'
    assert q.stock(w.store, w.helmet) == 0
    # ...and it can be received whatever the request ended as (W-3).
    response = q.receive(w, transfer.pk, {w.helmet: 3, w.cable: 2})
    assert response.status_code == 200, response.content
    assert q.stock(w.store, w.helmet) == 3


@pytest.mark.parametrize('cancel_at', ['IN_STOCK', 'DISPATCHED_TO_SITE'])
def test_cancelling_a_request_leaves_its_transfer_to_the_warehouse(cancel_at):
    w = q.build_world()
    q.set_switch(w.store)
    rq = q.make_rq(w)
    assert q.deliver(w, rq, (rq.lines[0], 4)).status_code == 201
    if cancel_at == 'DISPATCHED_TO_SITE':
        q.engine(rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')
    response = q.act(w, rq, w.requester, R.REQUESTER, 'CANCELLED')
    assert response.status_code == 200, response.content

    assert set(WarehouseTransfer.objects.values_list('status', flat=True)) == {'IN_TRANSIT'}
    assert q.stock(w.central, w.helmet) + q.in_transit(w.helmet) == 100


def test_the_dispatch_action_twice_dispatches_once():
    w = q.build_world()
    q.set_switch(w.store)
    rq = q.make_rq(w)
    body = {'expected_destination_mode': 'TRANSFER'}

    first = q.act(w, rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED', **body)
    second = q.act(w, rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED', **body)

    assert (first.status_code, second.status_code) == (200, 400), second.content
    assert WarehouseTransfer.objects.count() == 1
    assert q.stock(w.central, w.helmet) == 90
