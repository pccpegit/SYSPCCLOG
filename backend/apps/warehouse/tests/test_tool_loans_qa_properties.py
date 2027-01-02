"""
SYSPCC-052 (QA): long seeded sequences of lend / return / cancel, valid and refused, checked
against an independent model. After EVERY step: what the row says is lent or unserviceable is what
the open loans and pending records add up to, existences never move, no document is created and a
refusal writes nothing. Names are invented.
"""
import random
from collections import defaultdict
from decimal import Decimal

import pytest
from rest_framework.exceptions import APIException

from apps.core.models import Personal
from apps.warehouse.models import InventoryStock, ToolLoan, ToolOutOfService
from apps.warehouse.services import tool_loans

from .tool_loan_world import (
    D,
    assert_invariants,
    give_back,
    lend,
    loan_world,
    snapshot,
)
from .transfer_world import load

pytestmark = pytest.mark.django_db

ZERO = Decimal('0')
STEPS = 150


def expected_exists(value):
    return value if value is not None else ZERO


class Model:
    """The rules written a second time, over plain dictionaries."""

    def __init__(self, world):
        self.world = world
        self.stock = {
            (r.warehouse_id, r.inventory_id): r.quantity for r in InventoryStock.objects.all()
        }
        self.loans = {}
        self.broken = defaultdict(lambda: ZERO)
        self.keeper = {world.central.pk: world.central_keeper.pk, world.a.pk: world.keeper_a.pk}

    def lent(self, key):
        return sum(
            (l['qty'] - l['closed'] for l in self.loans.values() if l['key'] == key and l['open']),
            ZERO,
        )

    def available(self, key):
        return expected_exists(self.stock.get(key)) - self.lent(key) - self.broken[key]

    def whole(self, item, quantity):
        return item.unit != 'UND' or quantity == quantity.to_integral_value()

    def can_lend(self, user, warehouse, lines, worker_ok):
        if self.keeper[warehouse.pk] != user.pk or not worker_ok or not lines:
            return False
        if any(q <= 0 for _item, q in lines):
            return False
        totals = defaultdict(lambda: ZERO)
        for item, q in lines:
            totals[item] += q
        for item, q in totals.items():
            if item.serial_number and q != 1:
                return False
            if not self.whole(item, q) or q > self.available((warehouse.pk, item.pk)):
                return False
        return True

    def can_return(self, user, warehouse, lines):
        if self.keeper[warehouse.pk] != user.pk or not lines:
            return False
        seen, totals = set(), defaultdict(lambda: ZERO)
        for pk, q, condition, note in lines:
            loan = self.loans[pk]
            if q <= 0 or (pk, condition) in seen or (condition != 'OK' and not note):
                return False
            if loan['key'][0] != warehouse.pk or not loan['open'] or not self.whole(loan['item'], q):
                return False
            seen.add((pk, condition))
            totals[pk] += q
        return all(q <= self.loans[pk]['qty'] - self.loans[pk]['closed'] for pk, q in totals.items())

    def check(self):
        for row in InventoryStock.objects.all():
            key = (row.warehouse_id, row.inventory_id)
            assert row.quantity == self.stock[key], key           # existences never move
            assert (row.loaned_quantity, row.unserviceable_quantity) == (
                self.lent(key), self.broken[key]), key
            assert row.available_quantity >= 0, key
        assert InventoryStock.objects.count() == len(self.stock)
        assert ToolLoan.objects.count() == len(self.loans)
        for loan in ToolLoan.objects.all():
            expected = self.loans[loan.pk]
            assert loan.is_open == expected['open'], loan.pk
            if not loan.is_open:
                assert loan.pending_quantity == 0
                assert loan.closed_quantity == (ZERO if loan.cancelled_at else loan.quantity)
        assert sum(r.quantity for r in ToolOutOfService.objects.all()) == sum(
            self.broken.values(), ZERO)


@pytest.fixture
def world():
    w = loan_world()
    load(w, w.a, w.cable, '7.5')
    w.worker2 = Personal.objects.create(dni='90000003', apellidos_nombres='PERENGANA PRUEBA, Ana')
    return w


def pick_quantity(rng, item):
    choices = ['1', '1', '1', '2', '3', '5', '11', '0', '-1']
    if item.unit != 'UND':
        choices += ['0.5', '2.25', '7.125', '20.5']
    else:
        choices += ['1.5']
    return D(rng.choice(choices))


@pytest.mark.parametrize('seed', [1, 7, 2026, 51, 52, 977])
def test_random_sequences_keep_the_books(world, seed):
    rng = random.Random(seed)
    model = Model(world)
    stores = [world.central, world.a]
    items = [world.grinder, world.grinder, world.cable, world.drill, world.helmet]
    people = [
        ({'personal_id': world.worker.pk}, True),
        ({'personal_id': world.worker2.pk}, True),
        ({'worker_name': 'José de Prueba'}, True),
        ({'worker_name': '  jose   DE  prueba '}, True),
        ({'personal_id': world.ceased.pk}, False),
    ]
    documents = snapshot()[-2:]
    accepted, refused = defaultdict(int), defaultdict(int)

    def user_for(warehouse):
        if rng.random() < 0.1:
            return rng.choice([world.chief, world.keeper_b,
                               world.keeper_a if warehouse == world.central else world.central_keeper])
        return world.central_keeper if warehouse == world.central else world.keeper_a

    def run(kind, predicted, action, on_success):
        before = snapshot()
        try:
            result = action()
        except APIException as error:       # anything else (IntegrityError...) fails the test
            assert not predicted, (kind, error.default_code, error.detail)
            assert snapshot() == before, (kind, error.default_code)
            refused[kind] += 1
        else:
            assert predicted, (kind, 'accepted although the rules refuse it')
            accepted[kind] += 1
            on_success(result)

    for _step in range(STEPS):
        warehouse = rng.choice(stores)
        user = user_for(warehouse)
        open_ids = [pk for pk, l in model.loans.items() if l['open']]
        operation = rng.choice(['lend', 'lend', 'return', 'return', 'cancel'])
        if operation == 'lend' or not model.loans:
            lines = [(item, pick_quantity(rng, item))
                     for item in (rng.choice(items) for _ in range(rng.choice([1, 1, 2, 3])))]
            worker, worker_ok = rng.choice(people)

            def created(batch, warehouse=warehouse):
                for loan in batch.loans:
                    model.loans[loan.pk] = {
                        'key': (warehouse.pk, loan.inventory_id), 'item': loan.inventory,
                        'qty': loan.quantity, 'closed': ZERO, 'open': True, 'returned': False,
                    }

            run('lend', model.can_lend(user, warehouse, lines, worker_ok),
                lambda: lend(world, *lines, user=user, warehouse=warehouse, **worker), created)
        elif operation == 'return':
            pool = open_ids if open_ids and rng.random() < 0.85 else list(model.loans)
            lines = []
            for pk in rng.sample(pool, min(len(pool), rng.choice([1, 1, 2, 3]))):
                if rng.random() < 0.8 and pool is open_ids:
                    warehouse = stores[0] if model.loans[pk]['key'][0] == world.central.pk else stores[1]
                pending = model.loans[pk]['qty'] - model.loans[pk]['closed']
                for condition in rng.sample(['OK', 'DAMAGED', 'LOST'], rng.choice([1, 1, 2])):
                    quantity = rng.choice([pending, D(1), D('0.5'), pending + 1, ZERO])
                    note = '' if rng.random() < 0.08 else 'nota de prueba'
                    lines.append((pk, quantity, condition, note))
            user = user_for(warehouse)

            def returned(_batch, lines=lines):
                for pk, q, condition, _note in lines:
                    loan = model.loans[pk]
                    loan['closed'] += q
                    loan['returned'] = True
                    loan['open'] = loan['closed'] < loan['qty']
                    if condition != 'OK':
                        model.broken[loan['key']] += q

            args = [(ToolLoan.objects.get(pk=pk), q, c, n) for pk, q, c, n in lines]
            run('return', model.can_return(user, warehouse, lines),
                lambda: give_back(world, *args, user=user, warehouse=warehouse), returned)
        else:
            pk = rng.choice(open_ids if open_ids and rng.random() < 0.8 else list(model.loans))
            loan = model.loans[pk]
            warehouse = stores[0] if loan['key'][0] == world.central.pk else stores[1]
            user = user_for(warehouse)
            reason = '' if rng.random() < 0.1 else 'motivo de prueba'
            predicted = (model.keeper[warehouse.pk] == user.pk and bool(reason)
                         and loan['open'] and not loan['returned'])
            run('cancel', predicted,
                lambda: tool_loans.cancel_loan(user=user, loan_id=pk, reason=reason),
                lambda _result, loan=loan: loan.update(open=False))
        model.check()
        assert_invariants()
        assert snapshot()[-2:] == documents          # no movement, voucher nor guide

    # The sequence really exercised both outcomes of every operation.
    assert all(accepted[k] and refused[k] for k in ('lend', 'return', 'cancel')), (accepted, refused)
