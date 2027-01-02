"""
SYSPCC-054 (QA): long seeded sequences of lend / return / cancel / mark / repair / write-off, valid
and refused, over several items and two warehouses, checked against an independent model.

After EVERY step: lent and unserviceable are what the open loans and pending records add up to,
existences only move with write-offs (and by exactly what was written off), nothing is available
below zero, each write-off has exactly one adjustment and each adjustment its record, the movement
summary still adds up and a refusal writes nothing. Names are invented.
"""
import random
from collections import Counter, defaultdict
from decimal import Decimal

import pytest
from rest_framework.exceptions import APIException

from apps.core.models import Personal
from apps.warehouse.models import (
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    ToolLoan,
    ToolOutOfService,
)
from apps.warehouse.services import tool_loans
from apps.warehouse.services.kardex import annotate_movement_summary

from .tool_loan_world import D, assert_invariants, give_back, lend, loan_world, snapshot
from .transfer_world import load

pytestmark = pytest.mark.django_db

ZERO = Decimal('0')
STEPS = 320


def records_state():
    return list(ToolOutOfService.objects.order_by('pk').values_list(
        'pk', 'quantity', 'resolution', 'resolved_by', 'resolved_on', 'resolution_note',
        'adjustment', 'warehouse',
    ))


class Model:
    """The rules written a second time, over plain dictionaries."""

    def __init__(self, world):
        self.world = world
        self.stock = {
            (r.warehouse_id, r.inventory_id): r.quantity for r in InventoryStock.objects.all()
        }
        self.entries = dict(self.stock)
        self.written = defaultdict(lambda: ZERO)
        self.loans = {}
        self.records = {}
        self.splits = Counter()
        self.keepers = {world.central.pk: {world.central_keeper.pk}, world.a.pk: {world.keeper_a.pk}}
        self.logistics = {world.chief.pk, world.supervisor.pk, world.coordinator.pk}
        self.writers_off = {world.chief.pk, world.supervisor.pk}

    # -- figures ---------------------------------------------------------------

    def lent(self, key):
        return sum(
            (l['qty'] - l['closed'] for l in self.loans.values() if l['key'] == key and l['open']),
            ZERO,
        )

    def broken(self, key):
        return sum(
            (r['qty'] for r in self.records.values() if r['key'] == key and not r['resolution']),
            ZERO,
        )

    def available(self, key):
        return self.stock.get(key, ZERO) - self.lent(key) - self.broken(key)

    @staticmethod
    def whole(item, quantity):
        return item.unit != 'UND' or quantity == quantity.to_integral_value()

    def operates(self, user, warehouse_id):
        return user.pk in self.keepers[warehouse_id] or user.pk in self.logistics

    # -- predictions -----------------------------------------------------------

    def can_lend(self, user, warehouse, lines):
        if user.pk not in self.keepers[warehouse.pk]:
            return False
        totals = defaultdict(lambda: ZERO)
        for item, q in lines:
            if q <= 0:
                return False
            totals[item] += q
        return all(
            not (item.serial_number and q != 1) and self.whole(item, q)
            and q <= self.available((warehouse.pk, item.pk))
            for item, q in totals.items()
        )

    def can_return(self, user, warehouse, lines):
        if user.pk not in self.keepers[warehouse.pk]:
            return False
        totals, seen = defaultdict(lambda: ZERO), set()
        for pk, q, condition, note in lines:
            loan = self.loans[pk]
            if q <= 0 or (pk, condition) in seen or (condition != 'OK' and not note):
                return False
            if loan['key'][0] != warehouse.pk or not loan['open'] or not self.whole(loan['item'], q):
                return False
            seen.add((pk, condition))
            totals[pk] += q
        return all(q <= self.loans[pk]['qty'] - self.loans[pk]['closed'] for pk, q in totals.items())

    def can_mark(self, user, warehouse, item, quantity, note):
        return (
            self.operates(user, warehouse.pk) and quantity > 0 and bool(note)
            and not (item.serial_number and quantity != 1) and self.whole(item, quantity)
            and quantity <= self.available((warehouse.pk, item.pk))
        )

    def can_resolve(self, user, pk, quantity, note, *, write_off):
        record = self.records[pk]
        if not self.operates(user, record['key'][0]):
            return False
        if write_off and (user.pk not in self.writers_off or user.pk == record['reporter']):
            return False
        if not note or record['resolution'] or (quantity is not None and quantity <= 0):
            return False
        quantity = record['qty'] if quantity is None else quantity
        if quantity > record['qty']:
            return False
        if quantity != record['qty']:
            return not record['item'].serial_number and self.whole(record['item'], quantity)
        return True

    # -- effects ---------------------------------------------------------------

    def resolve(self, pk, quantity, result, resolution):
        record = self.records[pk]
        quantity = record['qty'] if quantity is None else quantity
        if quantity == record['qty']:
            assert result.remaining is None and result.resolved.pk == pk
            record['resolution'] = resolution
        else:
            # The original keeps its id and stays pending; the resolved part is a new record.
            assert result.remaining.pk == pk and result.resolved.pk not in self.records
            record['qty'] -= quantity
            self.splits[resolution] += 1
            self.records[result.resolved.pk] = {**record, 'qty': quantity, 'resolution': resolution}
        if resolution == 'WRITTEN_OFF':
            self.stock[record['key']] -= quantity
            self.written[record['key']] += quantity

    # -- checks ----------------------------------------------------------------

    def check(self):
        assert InventoryStock.objects.count() == len(self.stock)
        for row in InventoryStock.objects.all():
            key = (row.warehouse_id, row.inventory_id)
            assert row.quantity == self.stock[key], ('existences', key)
            assert (row.loaned_quantity, row.unserviceable_quantity) == (
                self.lent(key), self.broken(key)), key
            assert row.available_quantity >= 0, key

        rows = {r.pk: r for r in ToolOutOfService.objects.select_related('adjustment')}
        assert set(rows) == set(self.records)
        linked = []
        for pk, row in rows.items():
            expected = self.records[pk]
            assert (row.quantity, row.resolution, row.reported_by_id) == (
                expected['qty'], expected['resolution'], expected['reporter']), pk
            assert (row.warehouse_id, row.inventory_id) == expected['key'], pk
            assert bool(row.resolution) == bool(row.resolved_by_id) == bool(row.resolved_on), pk
            if row.resolution == 'WRITTEN_OFF':
                movement = row.adjustment
                linked.append(movement.pk)
                assert (movement.quantity, movement.inventory_id, movement.warehouse_obj_id,
                        movement.registered_by_id) == (
                    row.quantity, row.inventory_id, row.warehouse_id, row.resolved_by_id), pk
                assert movement.destination_type == 'ADJUSTMENT'
            else:
                assert row.adjustment_id is None, pk
        adjustments = set(InventoryMovement.objects.filter(
            movement_type='ADJUSTMENT').values_list('pk', flat=True))
        assert len(linked) == len(set(linked)) and set(linked) == adjustments
        assert MovementGroup.objects.count() == self.groups

    def check_summary(self):
        """Opening + entries - exits = stock, and the exits are the write-offs."""
        for warehouse_id in {key[0] for key in self.stock}:
            warehouse = self.warehouses[warehouse_id]
            items = [item for (w, item) in self.stock if w == warehouse_id]
            for row in annotate_movement_summary(
                Inventory.objects.filter(pk__in=items), warehouse=[warehouse],
            ):
                key = (warehouse_id, row.pk)
                assert (row.entries, row.exits, row.closing_stock, row.current_stock) == (
                    self.entries[key], self.written[key], self.stock[key], self.stock[key]), key


@pytest.fixture
def world():
    w = loan_world()
    load(w, w.a, w.cable, '30.5')
    load(w, w.a, w.drill.__class__.objects.create(
        product_code='TL-003', description='ROTOMARTILLO DE PRUEBA', unit='UND',
        serial_number='ZZ-992'), 1)
    for warehouse in (w.central, w.a):
        load(w, warehouse, w.grinder, 30)
    w.worker2 = Personal.objects.create(dni='90000003', apellidos_nombres='PERENGANA PRUEBA, Ana')
    return w


def pick_quantity(rng, item):
    choices = ['1', '1', '1', '2', '2', '3', '5', '50', '0', '-1']
    choices += ['0.5', '2.25', '7.125'] if item.unit != 'UND' else ['1.5']
    return D(rng.choice(choices))


@pytest.mark.parametrize('seed', [3, 11, 54, 2027, 8080, 4242])
def test_random_sequences_keep_the_books(world, seed):
    rng = random.Random(seed)
    model = Model(world)
    model.groups = MovementGroup.objects.count()
    stores = {w.pk: w for w in (world.central, world.a)}
    model.warehouses = stores
    hammer = Inventory.objects.get(product_code='TL-003')
    items = {
        world.central.pk: [world.grinder, world.grinder, world.cable, world.drill],
        world.a.pk: [world.grinder, world.grinder, world.cable, hammer],
    }
    people = [world.worker.pk, world.worker2.pk]
    everyone = [
        world.chief, world.supervisor, world.coordinator, world.central_keeper, world.keeper_a,
        world.keeper_b, world.requester,
    ]
    accepted, refused = Counter(), Counter()

    def keeper_of(warehouse):
        return world.central_keeper if warehouse == world.central else world.keeper_a

    def hand_user(warehouse):
        return rng.choice(everyone) if rng.random() < 0.08 else keeper_of(warehouse)

    def run(kind, predicted, action, on_success):
        before = snapshot(), records_state()
        try:
            result = action()
        except APIException as error:       # anything else (IntegrityError...) fails the test
            assert not predicted, (kind, error.default_code, error.detail)
            assert (snapshot(), records_state()) == before, (kind, error.default_code)
            refused[kind] += 1
        else:
            assert predicted, (kind, 'accepted although the rules refuse it')
            accepted[kind] += 1
            on_success(result)

    def new_record(record, key, item, reporter):
        model.records[record.pk] = {
            'key': key, 'item': item, 'qty': record.quantity, 'resolution': '',
            'reporter': reporter,
        }

    for step in range(STEPS):
        warehouse = rng.choice(list(stores.values()))
        open_loans = [pk for pk, l in model.loans.items() if l['open']]
        operation = rng.choice(
            ['lend', 'lend', 'return', 'return', 'cancel', 'mark', 'mark', 'repair', 'repair',
             'write_off', 'write_off'])

        if operation == 'lend' or (operation in ('return', 'cancel') and not model.loans):
            user = hand_user(warehouse)
            lines = [(item, pick_quantity(rng, item)) for item in (
                rng.choice(items[warehouse.pk]) for _ in range(rng.choice([1, 1, 2])))]

            def lent(batch, warehouse=warehouse):
                for loan in batch.loans:
                    model.loans[loan.pk] = {
                        'key': (warehouse.pk, loan.inventory_id), 'item': loan.inventory,
                        'qty': loan.quantity, 'closed': ZERO, 'open': True, 'returned': False,
                    }

            worker = rng.choice(people)
            run('lend', model.can_lend(user, warehouse, lines),
                lambda: lend(world, *lines, user=user, warehouse=warehouse, personal_id=worker),
                lent)

        elif operation == 'return':
            pool = open_loans if open_loans and rng.random() < 0.88 else list(model.loans)
            chosen = rng.sample(pool, min(len(pool), rng.choice([1, 1, 2])))
            if rng.random() < 0.9:
                warehouse = stores[model.loans[chosen[0]]['key'][0]]
            user = hand_user(warehouse)
            lines = []
            for pk in chosen:
                pending = model.loans[pk]['qty'] - model.loans[pk]['closed']
                for condition in rng.sample(['OK', 'DAMAGED', 'LOST'], rng.choice([1, 1, 2])):
                    quantity = rng.choice([pending, pending, D(1), D('0.5'), pending + 1])
                    note = '' if rng.random() < 0.06 else 'nota de prueba'
                    lines.append((pk, quantity, condition, note))

            def returned(batch, lines=lines, user=user):
                fresh = iter(batch.out_of_service)
                for pk, q, condition, _note in lines:
                    loan = model.loans[pk]
                    loan['closed'] += q
                    loan['returned'] = True
                    loan['open'] = loan['closed'] < loan['qty']
                    if condition != 'OK':
                        record = next(fresh)
                        assert record.quantity == q
                        new_record(record, loan['key'], loan['item'], user.pk)
                assert next(fresh, None) is None

            args = [(ToolLoan.objects.get(pk=pk), q, c, n) for pk, q, c, n in lines]
            run('return', model.can_return(user, warehouse, lines),
                lambda: give_back(world, *args, user=user, warehouse=warehouse), returned)

        elif operation == 'cancel':
            pk = rng.choice(
                open_loans if open_loans and rng.random() < 0.8 else list(model.loans))
            loan = model.loans[pk]
            user = hand_user(stores[loan['key'][0]])
            run('cancel',
                user.pk in model.keepers[loan['key'][0]] and loan['open'] and not loan['returned'],
                lambda: tool_loans.cancel_loan(user=user, loan_id=pk, reason='motivo de prueba'),
                lambda _result, loan=loan: loan.update(open=False))

        elif operation == 'mark' or not model.records:
            item = rng.choice(items[warehouse.pk])
            quantity = pick_quantity(rng, item)
            user = rng.choice(everyone) if rng.random() < 0.3 else keeper_of(warehouse)
            note = '' if rng.random() < 0.06 else rng.choice(['rota', 'sin motor'])
            reason = rng.choice(['DAMAGED', 'LOST'])
            run('mark', model.can_mark(user, warehouse, item, quantity, note),
                lambda: tool_loans.mark_out_of_service(
                    user=user, warehouse=warehouse, inventory_id=item.pk, quantity=quantity,
                    reason=reason, note=note),
                lambda record, warehouse=warehouse, item=item, user=user: new_record(
                    record, (warehouse.pk, item.pk), item, user.pk))

        else:
            write_off = operation == 'write_off'
            pending = [pk for pk, r in model.records.items() if not r['resolution']]
            pk = rng.choice(
                pending if pending and rng.random() < 0.85 else list(model.records))
            record = model.records[pk]
            good = [world.chief, world.supervisor] if write_off else [
                world.coordinator, keeper_of(stores[record['key'][0]])]
            user = rng.choice(everyone) if rng.random() < 0.25 else rng.choice(good)
            quantity = rng.choice(
                [None, None, D(1), D(1), D('0.5'), record['qty'], record['qty'] + 1, ZERO])
            note = '' if rng.random() < 0.06 else 'revisado'
            function = (tool_loans.write_off_out_of_service if write_off
                        else tool_loans.repair_out_of_service)
            resolution = 'WRITTEN_OFF' if write_off else 'REPAIRED'
            run(operation,
                model.can_resolve(user, pk, quantity, note, write_off=write_off),
                lambda: function(user=user, record_id=pk, note=note, quantity=quantity),
                lambda result, pk=pk, quantity=quantity, resolution=resolution: model.resolve(
                    pk, quantity, result, resolution))

        model.check()
        assert_invariants()
        if step % 20 == 19:
            model.check_summary()

    model.check_summary()
    kinds = ('lend', 'return', 'cancel', 'mark', 'repair', 'write_off')
    assert all(accepted[k] and refused[k] for k in kinds), (accepted, refused)
    assert sum(model.written.values()) > 0
    # Both kinds of partial resolution happened.
    assert model.splits['REPAIRED'] and model.splits['WRITTEN_OFF'], model.splits
