"""
SYSPCC-054: unserviceable units (``services/tool_loans.py``): mark from the shelf, repair, write
off and their reads. Every rule with its ``code``, everything untouched on a refusal, and the
invariants after every operation. All names are invented.
"""
import datetime
import logging

import pytest
from django.utils import timezone

from apps.core.enums import RoleChoices
from apps.core.models import User
from apps.warehouse.models import Inventory, InventoryMovement, ToolOutOfService
from apps.warehouse.services import movements, tool_loans
from apps.warehouse.services.kardex import annotate_movement_summary

from .conftest import make_user
from .tool_loan_world import (
    D,
    assert_invariants,
    figures,
    give_back,
    lend,
    loan_world,
    snapshot,
)
from .transfer_world import load

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(db):
    return loan_world()


def days(n):
    return tool_loans.today() + datetime.timedelta(days=n)


def records():
    return list(ToolOutOfService.objects.order_by('pk').values_list(
        'pk', 'quantity', 'resolution', 'resolved_by', 'adjustment', 'warehouse',
    ))


def refused(code, function, *args, **kwargs):
    before = snapshot(), records()
    with pytest.raises(Exception) as error:
        function(*args, **kwargs)
    assert getattr(error.value, 'default_code', None) == code, repr(error.value)
    assert (snapshot(), records()) == before
    return error.value


def mark(world, item=None, quantity=1, *, user=None, warehouse=None, **kwargs):
    values = {'reason': 'DAMAGED', 'note': 'carbón gastado', **kwargs}
    return tool_loans.mark_out_of_service(
        user=user or world.central_keeper, warehouse=warehouse or world.central,
        inventory_id=(item or world.grinder).pk, quantity=quantity, **values,
    )


def repair(world, record, quantity=None, *, user=None, note='reparado en taller'):
    return tool_loans.repair_out_of_service(
        user=user or world.central_keeper, record_id=record.pk, quantity=quantity, note=note,
    )


def write_off(world, record, quantity=None, *, user=None, note='sin arreglo'):
    return tool_loans.write_off_out_of_service(
        user=user or world.chief, record_id=record.pk, quantity=quantity, note=note,
    )


def kardex(item, warehouse):
    row = annotate_movement_summary(
        Inventory.objects.filter(pk=item.pk), warehouse=[warehouse],
    ).get()
    return row.entries, row.exits, row.closing_stock, row.current_stock


class TestMark:
    def test_moves_available_units_to_unserviceable(self, world):
        before = InventoryMovement.objects.count()
        record = mark(world, quantity=3, note='  golpeado  ')
        assert figures(world.central, world.grinder) == (10, 0, 3)
        assert InventoryMovement.objects.count() == before
        assert (record.quantity, record.reason, record.note, record.reported_on) == (
            3, 'DAMAGED', 'golpeado', days(0),
        )
        assert record.reported_by == world.central_keeper
        assert tool_loans.record_status(record) == 'open'
        assert tool_loans.record_source(record) == 'SHELF'
        assert tool_loans.record_loan(record) is None
        assert_invariants()

    def test_fractions_of_a_measured_item_and_past_date(self, world):
        record = mark(world, world.cable, '2.5', reason='LOST', reported_on=days(-3))
        assert (record.quantity, record.reported_on) == (D('2.5'), days(-3))
        assert_invariants()

    @pytest.mark.parametrize('user', ['central_keeper', 'coordinator', 'supervisor', 'chief'])
    def test_who_may_mark_in_the_central(self, world, user):
        mark(world, user=getattr(world, user))
        assert_invariants()

    @pytest.mark.parametrize('user', ['keeper_a', 'coordinator', 'chief'])
    def test_who_may_mark_in_a_site_warehouse(self, world, user):
        mark(world, user=getattr(world, user), warehouse=world.a)
        assert figures(world.a, world.grinder) == (10, 0, 1)

    @pytest.mark.parametrize('user', ['keeper_a', 'keeper_b', 'requester', 'superuser'])
    def test_who_may_not_mark(self, world, user):
        if user == 'superuser':
            actor = User.objects.create_superuser('root_x', 'root_x@test.com', 'TestPass2026!')
        else:
            actor = getattr(world, user)
        refused('WAREHOUSE_FORBIDDEN', mark, world, user=actor)

    @pytest.mark.parametrize('kwargs, code', [
        ({'quantity': 0}, 'invalid'),
        ({'quantity': -1}, 'invalid'),
        ({'quantity': '0.0001'}, 'invalid'),
        ({'quantity': 'NaN'}, 'invalid'),
        ({'quantity': '1.5'}, 'QUANTITY_MUST_BE_INTEGER'),
        ({'quantity': 11}, 'INSUFFICIENT_AVAILABLE_STOCK'),
        ({'reason': 'OTHER'}, 'invalid'),
        ({'note': '   '}, 'OUT_OF_SERVICE_NOTE_REQUIRED'),
        ({'note': None}, 'OUT_OF_SERVICE_NOTE_REQUIRED'),
        ({'note': 'x' * 301}, 'invalid'),
        ({'reported_on': 'future'}, 'invalid'),
    ])
    def test_refused(self, world, kwargs, code):
        values = dict(kwargs)
        if values.get('reported_on') == 'future':
            values['reported_on'] = days(1)
        refused(code, mark, world, **values)

    def test_unknown_item_and_item_without_stock(self, world):
        ghost = Inventory(pk=987654)
        refused('ITEM_NOT_FOUND', mark, world, ghost)
        empty = Inventory.objects.create(product_code='TL-009', description='SIN STOCK', unit='UND')
        refused('INSUFFICIENT_AVAILABLE_STOCK', mark, world, empty)

    def test_lent_units_cannot_be_marked(self, world):
        lend(world, (world.grinder, 8))
        error = refused('INSUFFICIENT_AVAILABLE_STOCK', mark, world, quantity=3)
        assert error.items[0]['available'] == '2.000' and error.items[0]['loaned'] == '8.000'
        mark(world, quantity=2)
        assert figures(world.central, world.grinder) == (10, 8, 2)
        assert_invariants()

    def test_double_submit(self, world, real_exit_guards):
        mark(world, quantity=10)
        refused('DUPLICATE_OUT_OF_SERVICE', mark, world, quantity=10)

    def test_a_different_mark_is_not_a_duplicate(self, world, real_exit_guards):
        mark(world, quantity=2)
        mark(world, quantity=1)
        mark(world, quantity=2, reason='LOST')
        mark(world, quantity=2, user=world.chief)                   # another user
        mark(world, quantity=2, note='disco roto')                  # only the note differs
        refused('DUPLICATE_OUT_OF_SERVICE', mark, world, quantity=2, note='  disco roto ')
        assert_invariants()

    def test_the_resolved_half_of_a_split_is_not_a_duplicate(self, world, real_exit_guards):
        record = mark(world, quantity=5)
        repair(world, record, 2)
        mark(world, quantity=2)
        assert_invariants()


class TestRepair:
    def test_the_whole_record(self, world):
        record = mark(world, quantity=3)
        before = InventoryMovement.objects.count()
        result = repair(world, record, note=' cambiado el disco ')
        assert result.remaining is None and result.resolved.pk == record.pk
        resolved = result.resolved
        assert (resolved.resolution, resolved.resolution_note, resolved.resolved_on) == (
            'REPAIRED', 'cambiado el disco', days(0),
        )
        assert resolved.resolved_by == world.central_keeper and resolved.adjustment is None
        assert tool_loans.record_status(resolved) == 'repaired'
        assert figures(world.central, world.grinder) == (10, 0, 0)
        assert InventoryMovement.objects.count() == before
        assert_invariants()

    def test_a_part_keeps_the_id_on_what_is_pending(self, world):
        record = mark(world, quantity=5, reason='LOST', reported_on=days(-2))
        result = repair(world, record, 2)
        assert result.remaining.pk == record.pk and result.resolved.pk != record.pk
        assert (result.remaining.quantity, result.remaining.resolution) == (3, '')
        assert result.resolved.quantity == 2
        for name in ('warehouse_id', 'inventory_id', 'reason', 'note', 'reported_on',
                     'reported_by_id', 'source_return_id'):
            assert getattr(result.resolved, name) == getattr(record, name), name
        assert figures(world.central, world.grinder) == (10, 0, 3)
        assert_invariants()
        # Then the rest.
        assert repair(world, record).remaining is None
        assert figures(world.central, world.grinder) == (10, 0, 0)
        assert_invariants()

    def test_a_record_that_came_from_a_return(self, world):
        loan = lend(world, (world.grinder, 4)).loans[0]
        record = give_back(world, (loan, 3, 'DAMAGED', 'quemado')).out_of_service[0]
        assert tool_loans.record_source(record) == 'RETURN'
        assert tool_loans.record_loan(record).pk == loan.pk
        result = repair(world, record, 1)
        assert tool_loans.record_loan(result.resolved).pk == loan.pk
        assert figures(world.central, world.grinder) == (10, 1, 2)
        assert_invariants()

    def test_a_fraction_that_is_the_whole_record(self, world):
        record = mark(world, world.cable, '2.5')
        world.cable.unit = 'UND'
        world.cable.save(update_fields=['unit'])
        refused('QUANTITY_MUST_BE_INTEGER', repair, world, record, '1.5')
        assert repair(world, record, '2.5').remaining is None
        assert_invariants()

    @pytest.mark.parametrize('quantity, note, code', [
        (4, 'ok', 'QUANTITY_EXCEEDS_RECORD'),
        (0, 'ok', 'invalid'),
        (-1, 'ok', 'invalid'),
        ('1.5', 'ok', 'QUANTITY_MUST_BE_INTEGER'),
        (None, '  ', 'OUT_OF_SERVICE_NOTE_REQUIRED'),
        (None, 'x' * 301, 'invalid'),
    ])
    def test_refused(self, world, quantity, note, code):
        record = mark(world, quantity=3)
        refused(code, repair, world, record, quantity, note=note)

    def test_already_resolved(self, world):
        record = mark(world)
        repair(world, record)
        refused('OUT_OF_SERVICE_RESOLVED', repair, world, record)
        refused('OUT_OF_SERVICE_RESOLVED', write_off, world, record)

    def test_double_submit_of_a_part(self, world, real_exit_guards):
        record = mark(world, quantity=4)
        repair(world, record, 2)
        # Without the guard the second click would take the remaining 2.
        refused('DUPLICATE_RESOLUTION', repair, world, record, 2)
        repair(world, record, 1)
        assert_invariants()

    @pytest.mark.parametrize('user', ['central_keeper', 'coordinator', 'supervisor', 'chief'])
    def test_who_may_repair_in_the_central(self, world, user):
        repair(world, mark(world), user=getattr(world, user))
        assert_invariants()

    def test_site_records(self, world):
        record = mark(world, warehouse=world.a, user=world.keeper_a)
        for user in (world.keeper_b, world.central_keeper, world.requester):
            refused('OUT_OF_SERVICE_NOT_FOUND', repair, world, record, user=user)
        repair(world, record, user=world.keeper_a)
        assert figures(world.a, world.grinder) == (10, 0, 0)

    def test_unknown_record(self, world):
        refused('OUT_OF_SERVICE_NOT_FOUND', repair, world, ToolOutOfService(pk=987654))


class TestResolutionLabel:
    @pytest.mark.parametrize('reason, operation, label', [
        ('LOST', repair, 'Recuperado'),
        ('DAMAGED', repair, 'Reparado'),
        ('LOST', write_off, 'Dado de baja'),
        ('DAMAGED', write_off, 'Dado de baja'),
    ])
    def test_label_and_refusal_of_a_closed_record(self, world, reason, operation, label):
        record = mark(world, quantity=2, reason=reason)
        assert tool_loans.resolution_label(record) == ''
        result = operation(world, record)
        assert tool_loans.resolution_label(result.resolved) == label
        assert result.resolved.resolution == (
            'REPAIRED' if operation is repair else 'WRITTEN_OFF'
        )
        error = refused('OUT_OF_SERVICE_RESOLVED', repair, world, record)
        assert f'«{label}»' in str(error.detail)


class TestOperationalDates:
    """Nothing before 2000-01-01, like every operational date of the module."""

    OLD = datetime.date(1999, 12, 31)
    FIRST = datetime.date(2000, 1, 1)

    def test_reported_on(self, world):
        for value in (datetime.date(1, 1, 1), self.OLD):
            error = refused('invalid', mark, world, reported_on=value)
            assert 'reported_on' in error.detail
        assert mark(world, reported_on=self.FIRST).reported_on == self.FIRST

    @pytest.mark.parametrize('field', ['loan_date', 'due_date'])
    def test_loan_dates(self, world, field):
        values = {'loan_date': self.FIRST, field: self.OLD}
        error = refused('invalid', lend, world, (world.grinder, 1), **values)
        assert field in error.detail and '01/01/2000' in str(error.detail[field])
        lend(world, (world.grinder, 1), loan_date=self.FIRST, due_date=self.FIRST)

    def test_returned_on(self, world):
        loan = lend(world, (world.grinder, 1), loan_date=self.FIRST).loans[0]
        error = refused('invalid', give_back, world, (loan, 1), returned_on=self.OLD)
        assert '01/01/2000' in str(error.detail['returned_on'])
        give_back(world, (loan, 1), returned_on=self.FIRST)


class TestResolutionBrake:
    """``DUPLICATE_RESOLUTION`` is about the record acted on, not about what it looks like."""

    @pytest.fixture
    def clock(self, monkeypatch):
        moment = [timezone.now()]
        monkeypatch.setattr(timezone, 'now', lambda: moment[0])

        def advance(seconds):
            moment[0] += datetime.timedelta(seconds=seconds)

        return advance

    @pytest.mark.parametrize('operation', [repair, write_off])
    def test_twin_records(self, world, real_exit_guards, clock, operation):
        first = mark(world, quantity=4)
        clock(16)                                   # two genuine marks of identical data
        second = mark(world, quantity=4)
        operation(world, first, 2)
        operation(world, second, 2)
        refused('DUPLICATE_RESOLUTION', operation, world, first, 2)
        refused('DUPLICATE_RESOLUTION', operation, world, second, 2)
        assert figures(world.central, world.grinder)[2] == 4
        assert_invariants()

    @pytest.mark.parametrize('operation', [repair, write_off])
    def test_the_window(self, world, real_exit_guards, clock, operation):
        record = mark(world, quantity=6)
        operation(world, record, 2)
        clock(15)
        refused('DUPLICATE_RESOLUTION', operation, world, record, 2)
        clock(0.001)
        operation(world, record, 2)
        assert figures(world.central, world.grinder)[2] == 2
        assert_invariants()

    @pytest.mark.parametrize('operation, other', [(repair, 'supervisor'), (write_off, 'supervisor')])
    def test_another_user_is_never_braked(self, world, real_exit_guards, operation, other):
        record = mark(world, quantity=6)
        operation(world, record, 2)
        operation(world, record, 2, user=getattr(world, other))
        assert_invariants()


class TestWriteOff:
    def test_lowers_existences_with_a_linked_adjustment(self, world):
        lend(world, (world.grinder, 2))
        record = mark(world, quantity=3)
        assert kardex(world.grinder, world.central) == (10, 0, 10, 10)
        before = InventoryMovement.objects.count()

        result = write_off(world, record, note='motor fundido')

        assert result.remaining is None and result.resolved.pk == record.pk
        assert figures(world.central, world.grinder) == (7, 2, 0)
        assert figures(world.a, world.grinder) == (10, 0, 0)
        assert InventoryMovement.objects.count() == before + 1
        movement = result.resolved.adjustment
        assert (movement.movement_type, movement.destination_type, movement.quantity) == (
            'ADJUSTMENT', 'ADJUSTMENT', 3,
        )
        assert movement.warehouse_obj_id == world.central.pk
        assert movement.inventory_id == world.grinder.pk and movement.registered_by == world.chief
        assert movement.notes == (
            f'Baja definitiva de inoperativo {record.pk} (motivo: Dañado): motor fundido'
        )
        assert movement.movement_date == days(0)
        assert tool_loans.record_status(result.resolved) == 'written_off'
        assert kardex(world.grinder, world.central) == (10, 3, 7, 7)
        assert_invariants()

    def test_a_part_then_repair_the_rest(self, world):
        record = mark(world, quantity=5)
        result = write_off(world, record, 2)
        assert result.remaining.pk == record.pk and result.remaining.quantity == 3
        assert result.resolved.adjustment.quantity == 2 and result.remaining.adjustment is None
        # The kardex names the record that was written off, not only the one it came from.
        assert result.resolved.adjustment.notes == (
            f'Baja definitiva de inoperativo {result.resolved.pk}, parte del registro {record.pk} '
            '(motivo: Dañado): sin arreglo'
        )
        assert list(result.resolved.adjustment.out_of_service_write_offs.all()) == [result.resolved]
        assert figures(world.central, world.grinder) == (8, 0, 3)
        assert_invariants()
        write_off(world, record, 1)
        repair(world, record)
        assert figures(world.central, world.grinder) == (7, 0, 0)
        assert kardex(world.grinder, world.central) == (10, 3, 7, 7)
        assert_invariants()

    def test_everything_the_warehouse_has(self, world):
        record = mark(world, quantity=10)
        write_off(world, record)
        assert figures(world.central, world.grinder) == (0, 0, 0)

    def test_site_warehouse_of_a_return(self, world):
        loan = lend(world, (world.grinder, 2), user=world.keeper_a, warehouse=world.a).loans[0]
        record = give_back(
            world, (loan, 2, 'LOST', 'no apareció'), user=world.keeper_a, warehouse=world.a,
        ).out_of_service[0]
        result = write_off(world, record, user=world.supervisor)
        assert result.resolved.adjustment.project_id == world.project_a.pk
        assert 'Perdido' in result.resolved.adjustment.notes
        assert figures(world.a, world.grinder) == (8, 0, 0)
        assert figures(world.central, world.grinder) == (10, 0, 0)
        assert_invariants()

    @pytest.mark.parametrize('user', ['central_keeper', 'coordinator', 'keeper_a'])
    def test_other_roles_may_not(self, world, user):
        record = mark(world, user=world.chief, warehouse=world.a)
        actor = getattr(world, user)
        code = 'WRITE_OFF_FORBIDDEN' if user != 'central_keeper' else 'OUT_OF_SERVICE_NOT_FOUND'
        refused(code, write_off, world, record, user=actor)

    def test_central_keeper_and_superuser_without_roles(self, world):
        record = mark(world, user=world.chief)
        refused('WRITE_OFF_FORBIDDEN', write_off, world, record, user=world.central_keeper)
        root = User.objects.create_superuser('root_x', 'root_x@test.com', 'TestPass2026!')
        refused('OUT_OF_SERVICE_NOT_FOUND', write_off, world, record, user=root)
        refused('OUT_OF_SERVICE_NOT_FOUND', write_off, world, record, user=world.requester)

    def test_never_who_reported_it(self, world):
        record = mark(world, quantity=2, user=world.chief)
        refused('WRITE_OFF_REQUIRES_OTHER_PERSON', write_off, world, record, user=world.chief)
        part = write_off(world, record, 1, user=world.supervisor)
        # The split keeps who reported it: still not him.
        refused('WRITE_OFF_REQUIRES_OTHER_PERSON', write_off, world, part.remaining, user=world.chief)
        other_chief = make_user('t_chief_2', RoleChoices.LOGISTICS_CHIEF)
        write_off(world, record, user=other_chief)
        assert_invariants()

    @pytest.mark.parametrize('quantity, note, code', [
        (4, 'ok', 'QUANTITY_EXCEEDS_RECORD'),
        (0, 'ok', 'invalid'),
        ('0.5', 'ok', 'QUANTITY_MUST_BE_INTEGER'),
        (None, '', 'OUT_OF_SERVICE_NOTE_REQUIRED'),
    ])
    def test_refused(self, world, quantity, note, code):
        record = mark(world, quantity=3)
        refused(code, write_off, world, record, quantity, note=note)

    def test_double_submit_of_a_part(self, world, real_exit_guards):
        record = mark(world, quantity=4)
        write_off(world, record, 2)
        refused('DUPLICATE_RESOLUTION', write_off, world, record, 2)

    def test_a_failing_adjustment_rolls_everything_back(self, world, monkeypatch):
        record = mark(world, quantity=2)

        def boom(*args, **kwargs):
            raise RuntimeError('boom')

        monkeypatch.setattr(movements, 'register_adjustment', boom)
        before = snapshot(), records()
        with pytest.raises(RuntimeError):
            write_off(world, record)
        assert (snapshot(), records()) == before

    def test_a_stock_row_that_does_not_add_up(self, world):
        record = mark(world, quantity=2)
        ToolOutOfService.objects.filter(pk=record.pk).update(quantity=3)
        refused('OUT_OF_SERVICE_STOCK_MISMATCH', write_off, world, record)


class TestSerialEquipment:
    def test_mark_repair_write_off_and_enter_again(self, world):
        refused('SERIALIZED_ITEM_SINGLE_UNIT', mark, world, world.drill, 2)
        refused('SERIALIZED_ITEM_SINGLE_UNIT', mark, world, world.drill, '0.5')
        record = mark(world, world.drill, 1)
        refused('SERIALIZED_ITEM_SINGLE_UNIT', repair, world, record, '0.5')
        repair(world, record, 1)
        assert figures(world.central, world.drill) == (1, 0, 0)

        record = mark(world, world.drill, 1, reason='LOST')
        # While it is only unserviceable it still exists: no second unit.
        refused('SERIALIZED_ITEM_SINGLE_UNIT', load, world, world.central, world.drill, 1)
        write_off(world, record)
        assert figures(world.central, world.drill) == (0, 0, 0)
        assert_invariants()

        load(world, world.central, world.drill, 1)          # it was found again
        assert figures(world.central, world.drill) == (1, 0, 0)
        assert kardex(world.drill, world.central) == (2, 1, 1, 1)
        assert_invariants()

    def test_from_a_return(self, world):
        loan = lend(world, (world.drill, 1)).loans[0]
        record = give_back(world, (loan, 1, 'DAMAGED', 'caída')).out_of_service[0]
        write_off(world, record)
        assert figures(world.central, world.drill) == (0, 0, 0)
        assert_invariants()


class TestReads:
    def test_scope_filters_and_order(self, world):
        old = mark(world, quantity=1, reported_on=days(-5), note='mango roto')
        drill = mark(world, world.drill, 1, reason='LOST')
        site = mark(world, user=world.keeper_a, warehouse=world.a)
        repair(world, old)

        def ids(user, warehouse=None, **params):
            queryset = tool_loans.visible_out_of_service(user, warehouse)
            return [r.pk for r in tool_loans.filter_out_of_service(queryset, params)]

        assert ids(world.chief) == [site.pk, drill.pk]
        assert ids(world.chief, status='all') == [site.pk, drill.pk, old.pk]
        assert ids(world.chief, status='resolved') == [old.pk]
        assert ids(world.chief, status='resolved', resolution='REPAIRED') == [old.pk]
        assert ids(world.chief, status='resolved', resolution='WRITTEN_OFF') == []
        assert ids(world.chief, reason='LOST') == [drill.pk]
        assert ids(world.chief, inventory=str(world.grinder.pk)) == [site.pk]
        assert ids(world.chief, search='zz-991') == [drill.pk]
        assert ids(world.chief, search='tl-001') == [site.pk]
        assert ids(world.chief, search='taladro') == [drill.pk]
        assert ids(world.chief, status='all', search='MANGO') == [old.pk]
        assert ids(world.chief, search='a\x00') == []
        assert ids(world.chief, world.a) == [site.pk]
        assert ids(world.central_keeper) == [drill.pk]
        assert ids(world.keeper_a) == [site.pk]
        assert ids(world.keeper_a, world.central) == []
        assert ids(world.keeper_b) == [] and ids(world.requester) == []
        assert tool_loans.get_out_of_service(world.keeper_a, site.pk).pk == site.pk
        refused('OUT_OF_SERVICE_NOT_FOUND', tool_loans.get_out_of_service, world.keeper_b, site.pk)

    def test_resolved_lists_the_latest_resolution_first(self, world):
        # Reported: a (oldest) ... d (newest). Resolved: d three days ago, a today, b and c yesterday.
        a, b, c, d = (
            mark(world, reported_on=days(-n), note=str(n)) for n in (9, 7, 5, 3)
        )
        pending = mark(world, note='pendiente', reported_on=days(-1))
        for record, ago in ((d, 3), (a, 0), (b, 1), (c, 1)):
            repair(world, record)
            ToolOutOfService.objects.filter(pk=record.pk).update(resolved_on=days(-ago))

        def ids(status):
            queryset = tool_loans.visible_out_of_service(world.chief)
            return [r.pk for r in tool_loans.filter_out_of_service(queryset, {'status': status})]

        assert ids('resolved') == [a.pk, c.pk, b.pk, d.pk]
        assert ids('open') == [pending.pk]
        assert ids('all') == [pending.pk, d.pk, c.pk, b.pk, a.pk]       # by report, as before
        queryset = tool_loans.filter_out_of_service(
            tool_loans.visible_out_of_service(world.chief), {'status': 'resolved'},
        )
        pages = [[r.pk for r in queryset[start:start + 2]] for start in (0, 2)]
        assert pages == [[a.pk, c.pk], [b.pk, d.pk]]

    @pytest.mark.parametrize('params', [
        {'status': 'x'}, {'reason': 'x'}, {'resolution': 'x'}, {'inventory': 'x'},
    ])
    def test_invalid_filters(self, world, params):
        refused(
            'invalid', tool_loans.filter_out_of_service,
            tool_loans.visible_out_of_service(world.chief), params,
        )

    def test_no_query_per_record(self, world, django_assert_num_queries):
        loan = lend(world, (world.grinder, 3)).loans[0]
        give_back(world, (loan, 1, 'DAMAGED', 'x'))
        written = mark(world, quantity=2)
        write_off(world, written, 1)
        permissions = tool_loans.OutOfServicePermissions(world.supervisor)
        queryset = tool_loans.filter_out_of_service(
            tool_loans.visible_out_of_service(world.chief), {'status': 'all'},
        )
        with django_assert_num_queries(1):
            for record in queryset[:50]:
                _ = (
                    record.inventory.serial_number, record.warehouse.project,
                    record.reported_by.full_name,
                    record.resolved_by and record.resolved_by.full_name,
                    record.adjustment and record.adjustment.movement_number,
                    tool_loans.record_loan(record) and tool_loans.record_loan(record).worker_name,
                    permissions.can_repair(record), permissions.can_write_off(record),
                )

    def test_permissions_say_what_the_operations_allow(self, world):
        root = User.objects.create_superuser('root_x', 'root_x@test.com', 'TestPass2026!')
        actors = [
            world.chief, world.supervisor, world.coordinator, world.central_keeper,
            world.keeper_a, world.keeper_b, world.requester, root,
        ]
        made = [
            mark(world, user=world.chief),
            mark(world, user=world.central_keeper),
            mark(world, user=world.supervisor, warehouse=world.a),
        ]
        closed = mark(world, user=world.coordinator)
        repair(world, closed)

        def allowed(operation, user, record):
            from django.db import transaction

            with transaction.atomic():
                try:
                    operation(world, record, user=user)
                    return True
                except Exception as error:  # noqa: BLE001
                    assert getattr(error, 'default_code', None), repr(error)
                    return False
                finally:
                    transaction.set_rollback(True)

        for user in actors:
            permissions = tool_loans.OutOfServicePermissions(user)
            for record in [*made, ToolOutOfService.objects.get(pk=closed.pk)]:
                assert permissions.can_repair(record) == allowed(repair, user, record), user
                assert permissions.can_write_off(record) == allowed(write_off, user, record), user

    def test_summary_counts_pending_records(self, world):
        record = mark(world, quantity=4)
        mark(world, world.drill, 1)
        mark(world, user=world.keeper_a, warehouse=world.a)
        repair(world, record, 1)                       # split: still one pending
        assert tool_loans.summary(world.chief)['out_of_service_open'] == 3
        assert tool_loans.summary(world.central_keeper)['out_of_service_open'] == 2
        write_off(world, record)
        assert tool_loans.summary(world.chief)['out_of_service_open'] == 2


def test_logs_carry_no_names_nor_notes(world, caplog):
    logger = logging.getLogger('apps')
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO):
            loan = lend(world, (world.grinder, 2)).loans[0]
            record = give_back(world, (loan, 2, 'DAMAGED', 'NOTA-SECRETA-1')).out_of_service[0]
            repair(world, record, 1, note='NOTA-SECRETA-2')
            write_off(world, record, note='NOTA-SECRETA-3')
            shelf = mark(world, note='NOTA-SECRETA-4', user=world.chief)
            with pytest.raises(tool_loans.WriteOffRequiresOtherPerson):
                write_off(world, shelf)
    finally:
        logger.removeHandler(caplog.handler)
    text = caplog.text
    for event in ('marked', 'repaired', 'written_off', 'denied'):
        assert f'warehouse.out_of_service.{event}' in text
    for secret in ('ZUTANO', 'NOTA-SECRETA', '90000001', 'Prueba', 't_chief'):
        assert secret not in text
