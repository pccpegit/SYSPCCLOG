"""
SYSPCC-048 · QA: the books balance with request deliveries travelling as transfers.

Seeded random sequences of deliveries by batches (manual and automatic), receptions (full, short,
zero), reversals, settlements (return with and without adjusting the request, write off), plain
transfers, purchases, exits, the switch and the request moving past the delivery. An independent
model predicts the answer of every request; after EVERY step:

    central + site + in transit + unsettled + written off == purchased - consumed   (per item)
    stock == net of the kardex, never negative
    delivered per request line == model == signed sum of its WarehouseDispatch
    one exit, one guide and one discount per delivery; guides without gaps
"""
import random
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.core.cache.backends.dummy import DummyCache

from apps.core.enums import RoleChoices as R
from apps.core.throttling import ThrottleCacheMixin
from apps.rq.models import Request
from apps.rq.services.request_master import dispatch_aggregates
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    WarehouseDispatch,
    WarehouseTransfer,
)
from apps.warehouse.services import movements, rq_fulfillment
from apps.warehouse.services.dispatch_totals import net_dispatched_by_item

from . import qa7_support as q

pytestmark = pytest.mark.django_db

ZERO = Decimal('0')
STEPS = 150
REVERSIBLE = ('IN_STOCK', 'QUALITY_APPROVED')
ITEMS = ('helmet', 'cable')


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    dummy = DummyCache('qa7', {})
    monkeypatch.setattr(ThrottleCacheMixin, 'cache', property(lambda self: dummy))
    monkeypatch.setattr(rq_fulfillment, 'DUPLICATE_DELIVERY_WINDOW', timedelta(0))
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


class Model:
    def __init__(self, w, requests):
        self.w = w
        self.requests = requests            # key -> Request with .lines
        self.status = {k: 'IN_STOCK' for k in requests}
        self.switch = True
        self.stock = defaultdict(Decimal)   # (store, item)
        self.purchased = defaultdict(Decimal)
        self.consumed = defaultdict(Decimal)
        self.written_off = defaultdict(Decimal)
        self.delivered = defaultdict(Decimal)   # request_item pk
        self.transfers = []
        self.deliveries = []
        self.exits = 0

    def item_of(self, line):
        return 'helmet' if line.inventory_item_id == self.w.helmet.pk else 'cable'

    def obj(self, name):
        return getattr(self.w, name)

    def travel(self, origin, destination, quantities, *, request=None, creator):
        response_id = WarehouseTransfer.objects.order_by('-pk').values_list('pk', flat=True)[0]
        transfer = {
            'id': response_id, 'origin': origin, 'destination': destination,
            'lines': dict(quantities), 'got': {}, 'status': 'IN_TRANSIT', 'resolution': None,
            'request': request, 'creator': creator,
        }
        self.transfers.append(transfer)
        return transfer

    def record_delivery(self, key, lines, dispatch_id):
        """``lines`` = [(request_item, quantity)] that left the Central."""
        totals = defaultdict(Decimal)
        for line, quantity in lines:
            name = self.item_of(line)
            self.stock['central', name] -= quantity
            self.delivered[line.pk] += quantity
            totals[name] += quantity
        self.exits += 1
        transfer = None
        if self.switch:
            transfer = self.travel('central', 'store', totals, request=key, creator='keeper')
        else:
            for name, quantity in totals.items():
                self.consumed[name] += quantity
        self.deliveries.append({
            'id': dispatch_id, 'request': key, 'lines': list(lines), 'transfer': transfer,
            'reversal': None,
        })


def _amount(rng, name, ceiling):
    step = Decimal('1') if name == 'helmet' else Decimal('0.5')
    return step * rng.randint(1, max(int(ceiling / step), 1))


def _expect(response, status, code=None):
    body = response.json()
    assert response.status_code == status, (status, code, response.status_code, body)
    if code:
        assert body['code'] == code, (code, body)
    return body


# ── operations ───────────────────────────────────────────────────────────────

def op_purchase(rng, m):
    store, name = rng.choice(('central', 'central', 'store')), rng.choice(ITEMS)
    quantity = _amount(rng, name, Decimal('10'))
    q.load(m.w, m.obj(store), m.obj(name), quantity)
    m.stock[store, name] += quantity
    m.purchased[name] += quantity
    return 'purchase'


def op_consume(rng, m):
    store, name = rng.choice(('central', 'store')), rng.choice(ITEMS)
    available = m.stock[store, name]
    if available < 1:
        return 'noop'
    quantity = _amount(rng, name, available)
    response = q.client_for(m.w.chief).post(f'{q.API}movements/batch-exit/', {
        'warehouse': m.obj(store).pk, 'destination_type': 'ADJUSTMENT',
        'destination_detail': 'ajuste',
        'items': [{'inventory': m.obj(name).pk, 'quantity': str(quantity)}],
    }, format='json')
    _expect(response, 201)
    m.stock[store, name] -= quantity
    m.consumed[name] += quantity
    m.exits += 1
    return 'consume'


def op_deliver(rng, m):
    key = rng.choice(list(m.requests))
    rq = m.requests[key]
    chosen = rng.sample(rq.lines, rng.randint(1, len(rq.lines)))
    wanted = []
    for line in chosen:
        remaining = line.quantity - m.delivered[line.pk]
        over = remaining <= 0 or rng.random() < 0.05
        wanted.append((line, remaining + 1 if over else _amount(rng, m.item_of(line), remaining)))
    response = q.deliver(m.w, rq, *wanted)
    if m.status[key] not in REVERSIBLE:
        _expect(response, 409, 'INVALID_STATE')
        return 'deliver_closed'
    left = {name: m.stock['central', name] for name in ITEMS}
    invalid = False
    for line, quantity in sorted(wanted, key=lambda pair: pair[0].line_number):
        name = m.item_of(line)
        if quantity > line.quantity - m.delivered[line.pk] or quantity > left[name]:
            invalid = True
        else:
            left[name] -= quantity
    if invalid:
        _expect(response, 409, 'DELIVERY_LINES_INVALID')
        return 'deliver_refused'
    body = _expect(response, 201)
    assert bool(body['transfer']) is m.switch
    m.record_delivery(key, wanted, body['delivery']['id'])
    return 'deliver_transfer' if m.switch else 'deliver_consumption'


def op_auto_dispatch(rng, m):
    keys = [k for k in m.requests if m.status[k] == 'IN_STOCK']
    if not keys:
        return 'noop'
    key = rng.choice(keys)
    rq = m.requests[key]
    left = {name: m.stock['central', name] for name in ITEMS}
    planned = []
    for line in rq.lines:
        name = m.item_of(line)
        take = min(line.quantity - m.delivered[line.pk], left[name])
        if take > 0:
            planned.append((line, take))
            left[name] -= take
    rq.refresh_from_db()
    q.engine(rq, m.w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')
    m.status[key] = 'DISPATCHED_TO_SITE'
    if planned:
        dispatch = WarehouseDispatch.objects.filter(request=rq).order_by('-pk').first()
        m.record_delivery(key, planned, dispatch.pk)
    return 'auto_dispatch'


def op_move_request(rng, m):
    key = rng.choice(list(m.requests))
    status = rng.choice(('IN_STOCK', 'IN_STOCK', 'IN_STOCK', 'DISPATCHED_TO_SITE'))
    q.set_status(m.requests[key], status)
    m.status[key] = status
    return 'move_request'


def op_switch(rng, m):
    m.switch = rng.random() < 0.6
    q.set_switch(m.w.store, m.switch)
    return 'switch'


def op_send(rng, m):
    origin, destination = rng.choice((('central', 'store'), ('store', 'central')))
    name = rng.choice(ITEMS)
    if m.stock[origin, name] < 1:
        return 'noop'
    quantity = _amount(rng, name, m.stock[origin, name])
    response = q.client_for(m.w.chief).post(f'{q.API}transfers/', {
        'origin': m.obj(origin).pk, 'destination': m.obj(destination).pk,
        'items': [{'inventory': m.obj(name).pk, 'quantity': str(quantity)}],
    }, format='json')
    body = _expect(response, 201)
    assert body['request'] is None
    m.stock[origin, name] -= quantity
    m.exits += 1
    m.travel(origin, destination, {name: quantity}, creator='chief')
    return 'send'


def _pick(rng, m, preferred):
    good = [t for t in m.transfers if preferred(t)]
    if good and rng.random() < 0.85:
        return rng.choice(good)
    return rng.choice(m.transfers) if m.transfers else None


def op_receive(rng, m):
    t = _pick(rng, m, lambda t: t['status'] == 'IN_TRANSIT')
    if t is None:
        return 'noop'
    received = {}
    short = rng.random() < 0.6
    for name, quantity in t['lines'].items():
        if not short or rng.random() < 0.3:
            received[name] = quantity
        else:
            received[name] = rng.choice((ZERO, _amount(rng, name, quantity)))
    user = m.w.site_keeper if t['destination'] == 'store' else m.w.keeper
    response = q.receive(
        m.w, t['id'], {m.obj(n): v for n, v in received.items()}, user=user)
    if t['status'] != 'IN_TRANSIT':
        _expect(response, 409, 'TRANSFER_NOT_IN_TRANSIT')
        return 'receive_closed'
    _expect(response, 200)
    for name, quantity in received.items():
        m.stock[t['destination'], name] += quantity
    t['got'] = received
    t['status'] = 'RECEIVED' if received == t['lines'] else 'RWD'
    return 'receive_short' if t['status'] == 'RWD' else 'receive_full'


def op_cancel(rng, m):
    t = _pick(rng, m, lambda t: t['status'] == 'IN_TRANSIT')
    if t is None:
        return 'noop'
    response = q.client_for(m.w.chief).post(
        f'{q.API}transfers/{t["id"]}/cancel/', {'reason': 'no salió'}, format='json')
    if t['request'] is not None:
        _expect(response, 409, 'TRANSFER_LINKED_TO_REQUEST')
        return 'cancel_linked'
    if t['status'] != 'IN_TRANSIT':
        _expect(response, 409, 'TRANSFER_NOT_IN_TRANSIT')
        return 'cancel_closed'
    _expect(response, 200)
    for name, quantity in t['lines'].items():
        m.stock[t['origin'], name] += quantity
    t['status'] = 'CANCELLED'
    return 'cancel'


def op_resolve(rng, m):
    t = _pick(rng, m, lambda t: t['status'] == 'RWD' and not t['resolution'])
    if t is None:
        return 'noop'
    action = rng.choice(('RETURN_TO_ORIGIN', 'RETURN_TO_ORIGIN', 'WRITE_OFF'))
    # Never who created nor who received it.
    response = q.resolve(m.w, t['id'], action, user=m.w.supervisor)
    if t['status'] != 'RWD':
        _expect(response, 409, 'TRANSFER_HAS_NO_DIFFERENCE')
        return 'resolve_nothing'
    if t['resolution']:
        _expect(response, 409, 'DIFFERENCE_ALREADY_RESOLVED')
        return 'resolve_again'
    body = _expect(response, 200)
    t['resolution'] = action
    missing = {n: v - t['got'][n] for n, v in t['lines'].items() if v > t['got'][n]}
    for name, quantity in missing.items():
        if action == 'WRITE_OFF':
            m.written_off[name] += quantity
        else:
            m.stock[t['origin'], name] += quantity
    key = t['request']
    if key is None:
        return f'plain_{action}'
    adjusted = action == 'RETURN_TO_ORIGIN' and m.status[key] in REVERSIBLE
    assert body['request_delivery_adjusted'] is adjusted, (action, m.status[key], body)
    if not adjusted:
        return 'linked_write_off' if action == 'WRITE_OFF' else 'linked_return_closed'
    delivery = next(d for d in m.deliveries if d['transfer'] is t)
    left = dict(missing)
    back = []
    for line, sent in sorted(delivery['lines'], key=lambda p: -p[0].line_number):
        name = m.item_of(line)
        take = min(left.get(name, ZERO), sent)
        if take > 0:
            left[name] -= take
            m.delivered[line.pk] -= take
            back.append((line, take))
    delivery['reversal'] = back
    return 'linked_return_adjusted'


def op_reverse(rng, m):
    if not m.deliveries:
        return 'noop'
    good = [
        d for d in m.deliveries
        if d['reversal'] is None and (not d['transfer'] or d['transfer']['status'] == 'IN_TRANSIT')
    ]
    d = rng.choice(good if good and rng.random() < 0.7 else m.deliveries)
    key, t = d['request'], d['transfer']
    response = q.reverse(m.w, m.requests[key], d['id'])
    reversible = m.status[key] in REVERSIBLE
    if t is not None and t['status'] == 'CANCELLED':
        _expect(response, 409, 'ALREADY_REVERSED')
        return 'reverse_again'
    if t is not None and t['status'] != 'IN_TRANSIT':
        _expect(response, 409, 'DELIVERY_ALREADY_RECEIVED')
        return 'reverse_received'
    if not reversible:
        _expect(response, 409, 'RQ_NOT_REVERSIBLE_STATE')
        return 'reverse_closed'
    if d['reversal'] is not None:
        _expect(response, 409, 'ALREADY_REVERSED')
        return 'reverse_again'
    _expect(response, 201)
    for line, quantity in d['lines']:
        name = m.item_of(line)
        m.stock['central', name] += quantity
        m.delivered[line.pk] -= quantity
        if t is None:
            m.consumed[name] -= quantity
    d['reversal'] = list(d['lines'])
    if t is not None:
        t['status'] = 'CANCELLED'
    return 'reverse_transfer' if t else 'reverse_consumption'


OPERATIONS = (
    (op_purchase, 10), (op_consume, 5), (op_deliver, 26), (op_auto_dispatch, 5),
    (op_move_request, 14), (op_switch, 9), (op_send, 8), (op_receive, 24), (op_cancel, 4),
    (op_resolve, 20), (op_reverse, 14),
)


# ── invariants ───────────────────────────────────────────────────────────────

def check_books(m):
    assert not InventoryStock.objects.filter(quantity__lt=0).exists()
    for name in ITEMS:
        item = m.obj(name)
        for store in ('central', 'store'):
            assert q.stock(m.obj(store), item) == m.stock[store, name], (store, name)
            net = sum(
                (quantity if kind == 'ENTRY' else -quantity)
                for kind, quantity in InventoryMovement.objects.filter(
                    inventory=item, warehouse_obj=m.obj(store),
                ).values_list('movement_type', 'quantity')
            )
            assert net == m.stock[store, name], ('kardex', store, name)
        pending = sum(
            (t['lines'][name] - t['got'][name] for t in m.transfers
             if t['status'] == 'RWD' and not t['resolution'] and name in t['lines']), ZERO)
        everywhere = sum(
            InventoryStock.objects.filter(inventory=item).values_list('quantity', flat=True))
        assert everywhere + q.in_transit(item) + pending + m.written_off[name] == (
            m.purchased[name] - m.consumed[name]), ('conservation', name)

    lines = [line for rq in m.requests.values() for line in rq.lines]
    ids = [line.pk for line in lines]
    net = net_dispatched_by_item(ids)
    master = dispatch_aggregates(ids)
    signed = defaultdict(Decimal)
    for dispatch in WarehouseDispatch.objects.prefetch_related('items'):
        for row in dispatch.items.all():
            signed[row.request_item_id] += (
                -row.quantity_dispatched if dispatch.reverses_id else row.quantity_dispatched)
    for line in lines:
        expected = m.delivered[line.pk]
        assert ZERO <= expected <= line.quantity
        assert net.get(line.pk, ZERO) == expected == signed[line.pk], ('delivered', line.pk)
        assert (master[line.pk].net if line.pk in master else ZERO) == expected
    for key, rq in m.requests.items():
        assert Request.objects.get(pk=rq.pk).status == m.status[key]

    for d in m.deliveries:
        dispatch = WarehouseDispatch.objects.select_related('movement_group').get(pk=d['id'])
        group = dispatch.movement_group
        assert dispatch.dispatch_guide_number == group.internal_guide_number
        # One exit per delivery, for exactly what it says.
        assert sorted(x.quantity for x in group.movements.all()) == sorted(
            quantity for _, quantity in d['lines'])
        linked = WarehouseTransfer.objects.filter(out_group=group)
        assert [t.pk for t in linked] == ([d['transfer']['id']] if d['transfer'] else [])
    for t in m.transfers:
        row = WarehouseTransfer.objects.get(pk=t['id'])
        status = 'RECEIVED_WITH_DIFFERENCE' if t['status'] == 'RWD' else t['status']
        assert (row.status, row.resolution or None) == (status, t['resolution'])
    assert WarehouseTransfer.objects.count() == len(m.transfers)

    guides = sorted(
        int(number.rsplit('-', 1)[1])
        for number in MovementGroup.objects.filter(movement_type='EXIT')
        .values_list('internal_guide_number', flat=True))
    assert guides == list(range(1, m.exits + 1)), 'guides with gaps or duplicates'



def _run(seed):
    rng = random.Random(seed)
    w = q.build_world(stock=0)
    q.set_switch(w.store)
    requests = {
        'a': q.make_rq(w, 'RQ-2026-0901', lines=((30, 'helmet'), (20, 'cable'), (15, 'helmet'))),
        'b': q.make_rq(w, 'RQ-2026-0902', lines=((25, 'helmet'), (12, 'cable'))),
        'c': q.make_rq(w, 'RQ-2026-0903', lines=((40, 'cable'),)),
    }
    m = Model(w, requests)
    for name in ITEMS:
        q.load(w, w.central, m.obj(name), 60)
        m.stock['central', name] += 60
        m.purchased[name] += 60
    done = Counter()
    functions = [f for f, _ in OPERATIONS]
    weights = [weight for _, weight in OPERATIONS]
    for step in range(STEPS):
        operation = rng.choices(functions, weights)[0]
        try:
            done[operation(rng, m)] += 1
            check_books(m)
        except AssertionError as exc:
            raise AssertionError(
                f'seed={seed} step={step} op={operation.__name__} done={dict(done)}\n{exc}'
            ) from exc
    return done


# The seeds together must walk every accounting path (checked inside one test, parallel safe).
@pytest.mark.parametrize('seeds', [(0, 1, 2), (3, 4, 5), (6, 7, 8)])
def test_random_request_deliveries_never_unbalance_the_books(seeds):
    from django.db import transaction

    total = Counter()
    for seed in seeds:
        with transaction.atomic():
            savepoint = transaction.savepoint()
            total += _run(seed)
            transaction.savepoint_rollback(savepoint)
    for kind in (
        'deliver_transfer', 'deliver_consumption', 'auto_dispatch', 'receive_full',
        'receive_short', 'reverse_transfer', 'reverse_consumption', 'reverse_received',
        'linked_return_adjusted', 'linked_return_closed', 'linked_write_off', 'send',
        'consume', 'purchase',
    ):
        assert total[kind] > 0, (seeds, kind, dict(total))
