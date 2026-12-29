"""
SYSPCC-047 · QA: the books always balance.

Model-based test: seeded random sequences of entries, exits, transfers, receptions (full and
short), cancellations and settlements (return / write off), including the ones the server must
refuse. An independent model predicts the status and code of every request; after EVERY step the
database has to agree with the model:

    stock(all warehouses) + in transit + pending settlement + written off
        == external entries - external exits                               (per item)

    stock(warehouse, item) == entries - exits of its movements  (kardex), never negative
"""
import random
from collections import Counter, defaultdict
from decimal import Decimal
from unittest import mock

import pytest
from django.core.cache.backends.dummy import DummyCache
from django.db.models import Sum
from django.utils import timezone

from apps.core.throttling import ThrottleCacheMixin
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    WarehouseTransfer,
    WarehouseTransferItem,
)
from apps.warehouse.services import movements
from apps.warehouse.services.scope import stock_rows_q

from .qa6_support import BASE, LOGISTICS, REACH, URL, act, client_for, create, load, qa_world, reception

pytestmark = pytest.mark.django_db

ZERO = Decimal('0')
STORES = ('central', 'a', 'b', 'legacy')
DESTINATIONS = ('central', 'a', 'b')
ACTORS = ('chief', 'supervisor', 'coordinator', 'central_keeper', 'keeper_a', 'keeper_b', 'keeper_ab')
STEPS = 130


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    # Hundreds of requests from the same users inside one test: no rate limits here.
    dummy = DummyCache('qa6', {})
    monkeypatch.setattr(ThrottleCacheMixin, 'cache', property(lambda self: dummy))
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


class Model:
    """What the books should say. Knows nothing about the implementation."""

    def __init__(self, world):
        self.world = world
        self.items = {'helmet': world.helmet, 'cable': world.cable}
        self.stock = defaultdict(Decimal)            # (store, item) -> quantity
        self.purchased = defaultdict(Decimal)        # external entries, per item
        self.consumed = defaultdict(Decimal)         # external exits, per item
        self.written_off = defaultdict(Decimal)
        self.sent = defaultdict(Decimal)             # (store of the voucher, item)
        self.received = defaultdict(Decimal)
        self.returned = defaultdict(Decimal)
        self.transfers = []

    def store(self, name):
        return getattr(self.world, name)

    def in_transit(self, item, *, side=None, stores=None):
        return sum((
            quantity
            for t in self.transfers if t['status'] == 'IN_TRANSIT'
            for name, quantity in t['lines'].items()
            if (item is None or name == item) and (stores is None or t[side] in stores)
        ), ZERO)

    def pending(self, item, *, stores=None):
        return sum((
            t['lines'][name] - t['got'][name]
            for t in self.transfers if t['status'] == 'RWD' and not t['resolution']
            for name in t['lines']
            if (item is None or name == item)
            and (stores is None or t['origin'] in stores or t['destination'] in stores)
        ), ZERO)


# ---------------------------------------------------------------------------
# Operations: each one performs the request, checks the answer and updates the model
# ---------------------------------------------------------------------------

def _quantity(rng, item, ceiling):
    """A valid quantity of ``item`` in [1, ceiling] (integers for helmets, halves for cable)."""
    step = Decimal('1') if item == 'helmet' else Decimal('0.5')
    top = int(ceiling / step)
    return step * rng.randint(1, max(top, 1))


def _expect(response, status, code=None):
    body = response.json()
    assert response.status_code == status, (status, code, response.status_code, body)
    if code:
        assert body['code'] == code, (code, body)


def op_purchase(rng, model):
    store, item = rng.choice(STORES), rng.choice(list(model.items))
    quantity = _quantity(rng, item, Decimal('12'))
    load(model.world, model.store(store), model.items[item], quantity)
    model.stock[store, item] += quantity
    model.purchased[item] += quantity
    return 'purchase'


def op_consume(rng, model):
    store, item = rng.choice(STORES), rng.choice(list(model.items))
    available = model.stock[store, item]
    over = available < 1 or rng.random() < 0.15
    quantity = available + 1 if over else _quantity(rng, item, available)
    response = client_for(model.world.chief).post(f'{BASE}movements/batch-exit/', {
        'warehouse': model.store(store).pk, 'destination_type': 'ADJUSTMENT',
        'destination_detail': 'ajuste', 'items': [{'inventory': model.items[item].pk, 'quantity': str(quantity)}],
    }, format='json')
    if quantity > available:
        _expect(response, 400)
        return 'consume_refused'
    _expect(response, 201)
    model.stock[store, item] -= quantity
    model.consumed[item] += quantity
    return 'consume'


def op_send(rng, model):
    stocked = [s for s in STORES if any(model.stock[s, i] > 0 for i in model.items)]
    origin = rng.choice(stocked or STORES)
    destination = rng.choice([d for d in DESTINATIONS if d != origin])
    names = rng.sample(list(model.items), rng.randint(1, 2))
    lines = {}
    for name in names:
        available = model.stock[origin, name]
        over = available < Decimal('1') or rng.random() < 0.1
        lines[name] = available + 1 if over else _quantity(rng, name, available)
    allowed = [a for a in ACTORS if origin in REACH[a]]
    actor = rng.choice(allowed if rng.random() < 0.9 else ACTORS)
    response = create(
        model.world, getattr(model.world, actor), model.store(origin), model.store(destination),
        *[(model.items[n], q) for n, q in lines.items()],
    )
    if origin not in REACH[actor]:
        _expect(response, 403, 'WAREHOUSE_FORBIDDEN')
        return 'send_forbidden'
    if any(q > model.stock[origin, n] for n, q in lines.items()):
        _expect(response, 409, 'INSUFFICIENT_STOCK')
        return 'send_short_stock'
    _expect(response, 201)
    for name, quantity in lines.items():
        model.stock[origin, name] -= quantity
        model.sent[origin, name] += quantity
    model.transfers.append({
        'id': response.json()['id'], 'origin': origin, 'destination': destination, 'lines': lines,
        'got': {}, 'status': 'IN_TRANSIT', 'resolution': None, 'creator': actor, 'receiver': None,
    })
    return 'send'


def _pick(rng, model, preferred):
    """Mostly a transfer the operation applies to; sometimes any one (must be refused)."""
    good = [t for t in model.transfers if preferred(t)]
    if good and rng.random() < 0.8:
        return rng.choice(good)
    return rng.choice(model.transfers) if model.transfers else None


def _sees(actor, t):
    return t['origin'] in REACH[actor] or t['destination'] in REACH[actor]


def op_receive(rng, model):
    t = _pick(rng, model, lambda t: t['status'] == 'IN_TRANSIT')
    if t is None:
        return 'noop'
    allowed = [a for a in ACTORS if t['destination'] in REACH[a]]
    actor = rng.choice(allowed if rng.random() < 0.85 else ACTORS)
    short = rng.random() < 0.55
    got = {}
    for name, quantity in t['lines'].items():
        if not short or rng.random() < 0.4:
            got[name] = quantity
        else:
            got[name] = rng.choice([ZERO, _quantity(rng, name, quantity)])
    different = got != t['lines']
    note = 'faltó' if different and rng.random() > 0.1 else ''
    response = act(getattr(model.world, actor), t['id'], 'receive', reception(
        *[(model.items[n], q) for n, q in got.items()], note=note,
    ))
    if not _sees(actor, t):
        _expect(response, 404)
        return 'receive_hidden'
    if t['destination'] not in REACH[actor]:
        _expect(response, 403, 'WAREHOUSE_FORBIDDEN')
        return 'receive_forbidden'
    if t['status'] != 'IN_TRANSIT':
        _expect(response, 409, 'TRANSFER_NOT_IN_TRANSIT')
        return 'receive_closed'
    if different and not note:
        _expect(response, 400, 'DIFFERENCE_NOTE_REQUIRED')
        return 'receive_no_note'
    _expect(response, 200)
    for name, quantity in got.items():
        model.stock[t['destination'], name] += quantity
        model.received[t['destination'], name] += quantity
    t.update(got=got, receiver=actor, status='RWD' if different else 'RECEIVED')
    return 'receive_short' if different else 'receive_full'


def op_cancel(rng, model):
    t = _pick(rng, model, lambda t: t['status'] == 'IN_TRANSIT')
    if t is None:
        return 'noop'
    allowed = [a for a in ACTORS if t['origin'] in REACH[a]]
    actor = rng.choice(allowed if rng.random() < 0.85 else ACTORS)
    response = act(getattr(model.world, actor), t['id'], 'cancel', {'reason': 'no salió'})
    if not _sees(actor, t):
        _expect(response, 404)
        return 'cancel_hidden'
    if not (t['origin'] in REACH[actor] or actor == 'chief'):
        _expect(response, 403, 'WAREHOUSE_FORBIDDEN')
        return 'cancel_forbidden'
    if t['status'] != 'IN_TRANSIT':
        _expect(response, 409, 'TRANSFER_NOT_IN_TRANSIT')
        return 'cancel_closed'
    _expect(response, 200)
    for name, quantity in t['lines'].items():
        model.stock[t['origin'], name] += quantity
        model.returned[t['origin'], name] += quantity
    t['status'] = 'CANCELLED'
    return 'cancel'


def op_resolve(rng, model):
    t = _pick(rng, model, lambda t: t['status'] == 'RWD' and not t['resolution'])
    if t is None:
        return 'noop'
    actor = rng.choice(['chief', 'supervisor', 'chief', 'supervisor', 'coordinator', 'keeper_a'])
    action = rng.choice(['RETURN_TO_ORIGIN', 'WRITE_OFF'])
    response = act(getattr(model.world, actor), t['id'], 'resolve-difference', {'action': action, 'note': 'acta'})
    if actor not in ('chief', 'supervisor'):
        _expect(response, 403, 'WAREHOUSE_FORBIDDEN')
        return 'resolve_forbidden'
    if t['status'] != 'RWD':
        _expect(response, 409, 'TRANSFER_HAS_NO_DIFFERENCE')
        return 'resolve_nothing'
    if t['resolution']:
        _expect(response, 409, 'DIFFERENCE_ALREADY_RESOLVED')
        return 'resolve_again'
    if actor in (t['creator'], t['receiver']):
        _expect(response, 403, 'RESOLUTION_REQUIRES_OTHER_PERSON')
        return 'resolve_own'
    _expect(response, 200)
    for name, quantity in t['lines'].items():
        missing = quantity - t['got'][name]
        if action == 'RETURN_TO_ORIGIN':
            model.stock[t['origin'], name] += missing
            model.returned[t['origin'], name] += missing
        else:
            model.written_off[name] += missing
    t['resolution'] = action
    return 'return' if action == 'RETURN_TO_ORIGIN' else 'write_off'


OPERATIONS = (
    (op_purchase, 10), (op_consume, 8), (op_send, 30), (op_receive, 26), (op_cancel, 9), (op_resolve, 20),
)


# ---------------------------------------------------------------------------
# Invariants
# ---------------------------------------------------------------------------

def _stock(store, item) -> Decimal:
    total = InventoryStock.objects.filter(stock_rows_q([store]), inventory=item).aggregate(t=Sum('quantity'))['t']
    return total or ZERO


def check_books(model):
    """Database against model: cheap enough to run after every single step."""
    assert not InventoryStock.objects.filter(quantity__lt=0).exists()
    for name, item in model.items.items():
        for store in STORES:
            assert _stock(model.store(store), item) == model.stock[store, name], (store, name)
            totals = defaultdict(Decimal)
            for kind, quantity in InventoryMovement.objects.filter(
                inventory=item, warehouse_obj=model.store(store),
            ).values_list('movement_type', 'quantity'):
                totals[kind] += quantity
            assert totals['ENTRY'] - totals['EXIT'] == model.stock[store, name], ('kardex', store, name)

        lines = WarehouseTransferItem.objects.filter(inventory=item)
        transit = lines.filter(transfer__status='IN_TRANSIT').aggregate(t=Sum('quantity_sent'))['t'] or ZERO
        unsettled = lines.filter(
            transfer__status='RECEIVED_WITH_DIFFERENCE', transfer__resolution='',
        ).values_list('quantity_sent', 'quantity_received')
        lost = lines.filter(transfer__resolution='WRITE_OFF').values_list('quantity_sent', 'quantity_received')
        assert transit == model.in_transit(name)
        assert sum((s - r for s, r in unsettled), ZERO) == model.pending(name)
        assert sum((s - r for s, r in lost), ZERO) == model.written_off[name]

        everywhere = InventoryStock.objects.filter(inventory=item).aggregate(t=Sum('quantity'))['t'] or ZERO
        assert everywhere + transit + model.pending(name) + model.written_off[name] == (
            model.purchased[name] - model.consumed[name]
        ), ('conservation', name)

    guides = sorted(
        int(number.rsplit('-', 1)[1])
        for number in MovementGroup.objects.filter(movement_type='EXIT')
        .values_list('internal_guide_number', flat=True)
    )
    assert guides == list(range(1, len(guides) + 1)), 'guides with gaps or duplicates'
    assert WarehouseTransfer.objects.count() == len(model.transfers)


def check_api(model):
    """What the screens show: counters, inventory summary, kardex and movement summary."""
    world = model.world
    for actor in ('chief', 'keeper_a', 'keeper_b', 'central_keeper', 'keeper_ab'):
        client = client_for(getattr(world, actor))
        scope = None if actor in LOGISTICS else REACH[actor]
        params = '' if actor != 'keeper_ab' else f'?warehouse={world.a.pk}'
        if actor == 'keeper_ab':
            scope = frozenset({'a'})
        stores = scope or frozenset(STORES)

        data = client.get(f'{BASE}inventory/summary/{params}').json()
        assert data['incoming_in_transit_units'] == float(model.in_transit(None, side='destination', stores=stores)), actor
        assert data['outgoing_in_transit_units'] == float(model.in_transit(None, side='origin', stores=stores)), actor
        assert data['pending_resolution_units'] == float(model.pending(None, stores=stores)), actor
        assert data['total_units'] == float(sum(
            model.stock[s, i] for s in stores for i in model.items
        )), actor

        badge = client.get(f'{URL}summary/{params}').json()
        open_ = [t for t in model.transfers if t['status'] == 'IN_TRANSIT']
        unsettled = [t for t in model.transfers if t['status'] == 'RWD' and not t['resolution']]
        assert badge == {
            'incoming_in_transit': sum(t['destination'] in stores for t in open_),
            'outgoing_in_transit': sum(t['origin'] in stores for t in open_),
            'pending_resolution': sum(t['origin'] in stores or t['destination'] in stores for t in unsettled),
        }, actor

    chief = client_for(world.chief)
    for name, item in model.items.items():
        everywhere = sum(model.stock[s, name] for s in STORES)
        kardex = chief.get(f'{BASE}inventory/{item.pk}/kardex/').json()
        assert kardex['closing_stock'] == float(everywhere), name
        for store in STORES:
            pk = model.store(store).pk
            kardex = chief.get(f'{BASE}inventory/{item.pk}/kardex/?warehouse={pk}').json()
            assert kardex['closing_stock'] == float(model.stock[store, name]), (store, name)
            if kardex['movements']:
                assert kardex['movements'][-1]['balance_after'] == float(model.stock[store, name])
            linked = [m for m in kardex['movements'] if m['transfer']]
            assert -sum(m['delta'] for m in linked if m['delta'] < 0) == float(model.sent[store, name])
            assert sum(m['delta'] for m in linked if m['delta'] > 0) == float(
                model.received[store, name] + model.returned[store, name]
            )

            summary = chief.get(f'{BASE}inventory/movement-summary/?warehouse={pk}&page_size=50').json()
            row = next((r for r in summary['results'] if r['inventory_id'] == item.pk), None)
            if row is None:
                assert model.stock[store, name] == 0 and model.sent[store, name] == 0
                continue
            assert row['closing_stock'] == row['current_stock'] == float(model.stock[store, name])
            assert row['transfers_sent'] == float(model.sent[store, name])
            assert row['transfers_received'] == float(model.received[store, name])
            assert row['transfers_returned'] == float(model.returned[store, name])

    # Entries and exits, once the transfer columns are taken out, are only external movements.
    summary = chief.get(f'{BASE}inventory/movement-summary/?page_size=50').json()
    for name, item in model.items.items():
        row = next((r for r in summary['results'] if r['inventory_id'] == item.pk), None)
        if row is None:
            continue
        external_in = row['entries'] - row['transfers_received'] - row['transfers_returned']
        external_out = row['exits'] - row['transfers_sent']
        initial = row['closing_stock'] - row['entries'] + row['exits']
        assert external_in + initial == float(model.purchased[name]), (name, row)
        assert external_out == float(model.consumed[name]), (name, row)


@pytest.mark.parametrize('seed', range(6))
def test_random_operations_never_unbalance_the_books(seed):
    rng = random.Random(seed)
    world = qa_world()
    model = Model(world)
    for store in STORES:
        for name, item in model.items.items():
            load(world, model.store(store), item, 15)
            model.stock[store, name] += 15
            model.purchased[name] += 15
    done = Counter()
    functions = [f for f, _ in OPERATIONS]
    weights = [w for _, w in OPERATIONS]

    for step in range(STEPS):
        operation = rng.choices(functions, weights)[0]
        try:
            done[operation(rng, model)] += 1
            check_books(model)
            if step % 40 == 39:
                check_api(model)
        except AssertionError as exc:
            raise AssertionError(f'seed={seed} step={step} op={operation.__name__} done={dict(done)}\n{exc}') from exc
    check_api(model)

    # The sequence has to be worth something: every accounting path really ran.
    for kind in ('send', 'receive_full', 'receive_short', 'cancel', 'return', 'write_off'):
        assert done[kind] > 0, (seed, kind, dict(done))


def test_counters_of_today_never_count_a_transfer_twice():
    world = qa_world()
    load(world, world.central, world.helmet, 30)
    client = client_for(world.chief)
    for quantity in (1, 2, 3):
        create(world, world.chief, world.central, world.a, (world.helmet, quantity))
    first, second, third = WarehouseTransfer.objects.order_by('pk')
    act(world.keeper_a, first.pk, 'receive', reception((world.helmet, 1)))
    act(world.keeper_a, second.pk, 'receive', reception((world.helmet, 0), note='x'))
    act(world.supervisor, second.pk, 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'})
    act(world.chief, third.pk, 'cancel', {'reason': 'x'})

    data = client.get(f'{BASE}inventory/summary/').json()
    assert (data['today_entries'], data['today_exits']) == (1, 0)            # the initial load
    assert (data['today_transfer_entries'], data['today_transfer_exits']) == (3, 3)
    assert InventoryMovement.objects.filter(movement_date=timezone.localdate()).count() == 7
    assert movements.DUPLICATE_EXIT_WINDOW.total_seconds() == 0            # fixtures, not production
