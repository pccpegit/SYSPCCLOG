"""
SYSPCC-052: the loan service (``services/tool_loans.py``). Every rule with its ``code``, the stock
row and the tables untouched on a refusal, and the invariants after every operation.
All names are invented.
"""
import datetime
import logging
import uuid

import pytest

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.core.models import Personal
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import make_item as make_line, make_request
from apps.warehouse.models import InventoryMovement, ToolLoan, ToolOutOfService, ToolReturn
from apps.warehouse.services import movements, tool_loans, transfers, warehouses
from apps.warehouse.services.legacy_assignment import assign_legacy_site_warehouse
from apps.warehouse.services.rq_fulfillment import DeliveryError, deliver_request_items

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


def today():
    return tool_loans.today()


def days(n):
    return today() + datetime.timedelta(days=n)


def refused(code, function, *args, **kwargs):
    """``function`` raises an API error with ``code`` and writes nothing."""
    before = snapshot()
    with pytest.raises(Exception) as error:
        function(*args, **kwargs)
    assert getattr(error.value, 'default_code', None) == code, repr(error.value)
    assert snapshot() == before
    return error.value


# ---------------------------------------------------------------------------
# Lend
# ---------------------------------------------------------------------------

class TestLend:
    def test_raises_the_lent_quantity_only(self, world):
        exits = InventoryMovement.objects.count()
        batch = lend(world, (world.grinder, 3), (world.cable, '2.5'))
        assert batch.created and len(batch.loans) == 2
        assert figures(world.central, world.grinder) == (10, 3, 0)
        assert figures(world.central, world.cable) == (D('20.5'), D('2.5'), 0)
        assert InventoryMovement.objects.count() == exits       # no movement, voucher nor guide
        loan = batch.loans[0]
        assert (loan.worker_name, loan.worker_position, loan.worker_key) == (
            'ZUTANO PRUEBA, Fulano', 'Soldador', f'p:{world.worker.pk}',
        )
        assert (loan.kind, loan.loan_date, loan.due_date) == ('REGULAR', today(), None)
        assert loan.registered_by == world.central_keeper
        assert tool_loans.loan_status(loan) == 'open' and tool_loans.worker_is_active(loan)
        assert_invariants()

    def test_repeated_lines_are_added_up(self, world):
        batch = tool_loans.create_loans(
            user=world.central_keeper, warehouse=world.central, request_key=uuid.uuid4(),
            personal_id=world.worker.pk,
            items=[
                {'inventory_id': world.grinder.pk, 'quantity': D(2), 'note': 'con disco'},
                {'inventory_id': world.grinder.pk, 'quantity': D(1), 'note': 'con disco'},
            ],
        )
        assert [(l.quantity, l.note) for l in batch.loans] == [(3, 'con disco')]
        assert_invariants()

    def test_free_name_and_daily_kind(self, world):
        loan = lend(
            world, (world.grinder, 1), worker_name='  José Ñandú Prueba ', worker_position='Peón',
            kind='DAILY', loan_date=days(-2),
        ).loans[0]
        assert (loan.personal_id, loan.worker_name, loan.worker_key) == (
            None, 'José Ñandú Prueba', 'jose nandu prueba',
        )
        assert loan.due_date == loan.loan_date == days(-2)
        assert tool_loans.is_overdue(loan) and tool_loans.worker_is_active(loan)

    @pytest.mark.parametrize('kwargs, code', [
        ({'personal_id': None}, 'WORKER_REQUIRED'),
        ({'personal_id': None, 'worker_name': '   '}, 'WORKER_REQUIRED'),
        ({'personal_id': None, 'worker_name': '...'}, 'WORKER_REQUIRED'),
        ({'personal_id': 1, 'worker_name': 'Otro Nombre'}, 'WORKER_REQUIRED'),     # both
        ({'personal_id': 987654}, 'WORKER_NOT_FOUND'),
        ({'personal_id': 'ceased'}, 'WORKER_INACTIVE'),
        ({'kind': 'WEEKLY'}, 'invalid'),
        ({'loan_date': 'future'}, 'invalid'),
        ({'due_date': 'past'}, 'invalid'),
        ({'request_key': 'no-es-uuid'}, 'invalid'),
    ])
    def test_refused_submissions(self, world, kwargs, code):
        values = dict(kwargs)
        if values.get('personal_id') == 'ceased':
            values['personal_id'] = world.ceased.pk
        if values.get('loan_date') == 'future':
            values['loan_date'] = days(1)
        if values.get('due_date') == 'past':
            values['due_date'] = days(-1)
        refused(code, lend, world, (world.grinder, 1), **values)

    @pytest.mark.parametrize('lines, code', [
        ([], 'TOOL_LOAN_EMPTY'),
        ([('grinder', 0)], 'TOOL_LOAN_EMPTY'),
        ([('grinder', -1)], 'TOOL_LOAN_EMPTY'),
        ([('grinder', '0.0001')], 'invalid'),
        ([('grinder', 'NaN')], 'invalid'),
        ([('grinder', '1.5')], 'QUANTITY_MUST_BE_INTEGER'),
        ([('drill', 2)], 'SERIALIZED_ITEM_SINGLE_UNIT'),
        ([('drill', 1), ('drill', 1)], 'SERIALIZED_ITEM_SINGLE_UNIT'),
        ([('grinder', 11)], 'INSUFFICIENT_AVAILABLE_STOCK'),
        ([('grinder', 1), ('helmet', 1)], 'INSUFFICIENT_AVAILABLE_STOCK'),
    ])
    def test_refused_lines(self, world, lines, code):
        refused(code, lend, world, *[(getattr(world, name), q) for name, q in lines])

    def test_unknown_item(self, world):
        refused(
            'ITEM_NOT_FOUND', tool_loans.create_loans, user=world.central_keeper,
            warehouse=world.central, request_key=uuid.uuid4(), personal_id=world.worker.pk,
            items=[{'inventory_id': 987654, 'quantity': D(1)}],
        )

    def test_insufficient_detail_per_line(self, world):
        lend(world, (world.grinder, 4))
        broken = lend(world, (world.grinder, 1)).loans[0]
        give_back(world, (broken, 1, 'DAMAGED', 'sin carbones'))
        error = refused(
            'INSUFFICIENT_AVAILABLE_STOCK', lend, world, (world.grinder, 6), (world.helmet, 1),
        )
        assert error.status_code == 400
        assert error.items == [
            {'inventory': world.helmet.pk, 'product_code': 'TRF-001', 'quantity': '0.000',
             'loaned': '0.000', 'unserviceable': '0.000', 'available': '0.000',
             'requested': '1.000'},
            {'inventory': world.grinder.pk, 'product_code': 'TL-001', 'quantity': '10.000',
             'loaned': '4.000', 'unserviceable': '1.000', 'available': '5.000',
             'requested': '6.000'},
        ]
        assert 'Disponible: 5 (prestado: 4, inoperativo: 1), solicitado: 6.' in str(error.detail)
        lend(world, (world.grinder, 5))                          # exactly the available
        assert_invariants()

    def test_inactive_warehouse(self, world):
        world.a.is_active = False
        world.a.save(update_fields=['is_active'])
        refused(
            'WAREHOUSE_INACTIVE', lend, world, (world.grinder, 1),
            user=world.keeper_a, warehouse=world.a,
        )


class TestIdempotency:
    def test_same_key_returns_what_was_created(self, world):
        key = uuid.uuid4()
        first = lend(world, (world.grinder, 10), request_key=key)
        before = snapshot()
        again = lend(world, (world.grinder, 10), request_key=str(key))     # nothing left: still ok
        assert again.created is False and snapshot() == before
        assert [l.pk for l in again.loans] == [l.pk for l in first.loans]

    def test_retry_after_the_worker_ceased(self, world):
        key = uuid.uuid4()
        lend(world, (world.grinder, 1), request_key=key)
        type(world.worker).objects.filter(pk=world.worker.pk).update(estado='CESADO')
        assert lend(world, (world.grinder, 1), request_key=key).created is False

    @pytest.mark.parametrize('change', ['quantity', 'item', 'worker', 'user', 'warehouse'])
    def test_same_key_with_another_submission(self, world, change):
        key = uuid.uuid4()
        lend(world, (world.grinder, 1), request_key=key)
        line = (world.cable, 1) if change == 'item' else (world.grinder, 2 if change == 'quantity' else 1)
        kwargs = {}
        if change == 'worker':
            kwargs['worker_name'] = 'Otra Persona'
        if change == 'user':
            kwargs['user'] = make_user('tl_central_2', RoleChoices.CENTRAL_WAREHOUSE)
        if change == 'warehouse':
            kwargs.update(user=world.keeper_a, warehouse=world.a)
        error = refused('REQUEST_KEY_REUSED', lend, world, line, request_key=key, **kwargs)
        assert error.status_code == 409


# ---------------------------------------------------------------------------
# Return
# ---------------------------------------------------------------------------

class TestReturn:
    def test_partial_then_total(self, world):
        loan = lend(world, (world.grinder, 5)).loans[0]
        result = give_back(world, (loan, 2))
        assert figures(world.central, world.grinder) == (10, 3, 0)
        assert result.loans[0].closed_at is None and result.loans[0].pending_quantity == 3
        assert result.out_of_service == []
        assert_invariants()
        result = give_back(world, (loan, 3))
        assert figures(world.central, world.grinder) == (10, 0, 0)
        assert tool_loans.loan_status(result.loans[0]) == 'closed'
        assert_invariants()

    def test_mixed_fine_damaged_and_lost(self, world):
        loan = lend(world, (world.grinder, 6)).loans[0]
        result = give_back(
            world, (loan, 2), (loan, 3, 'DAMAGED', 'cable roto'), (loan, 1, 'LOST', 'se perdió'),
        )
        assert figures(world.central, world.grinder) == (10, 0, 4)
        assert result.loans[0].closed_quantity == 6 and result.loans[0].closed_at
        assert len(result.returns) == 3
        assert sorted((o.reason, o.quantity, o.note) for o in result.out_of_service) == [
            ('DAMAGED', 3, 'cable roto'), ('LOST', 1, 'se perdió'),
        ]
        record = result.out_of_service[0]
        assert record.source_return.loan_id == loan.pk and record.reported_by == world.central_keeper
        assert (record.warehouse_id, record.reported_on, record.resolution) == (
            world.central.pk, today(), '',
        )
        assert_invariants()

    def test_batch_of_several_loans(self, world):
        first = lend(world, (world.grinder, 2), (world.drill, 1)).loans
        second = lend(world, (world.grinder, 3), worker_name='Otra Persona').loans[0]
        give_back(world, (first[0], 2), (first[1], 1), (second, 1))
        assert figures(world.central, world.grinder) == (10, 2, 0)
        assert figures(world.central, world.drill) == (1, 0, 0)
        assert_invariants()

    @pytest.mark.parametrize('lines, code', [
        ([(3,)], 'RETURN_EXCEEDS_PENDING'),
        ([(1,), (2, 'DAMAGED', 'x')], 'RETURN_EXCEEDS_PENDING'),        # the sum counts
        ([(1,), (1,)], 'DUPLICATE_RETURN_LINE'),
        ([(1, 'DAMAGED', '  ')], 'RETURN_NOTE_REQUIRED'),
        ([(1, 'LOST', '')], 'RETURN_NOTE_REQUIRED'),
        ([(1, 'BROKEN', 'x')], 'invalid'),
        ([(0,)], 'TOOL_LOAN_EMPTY'),
        ([('0.5',)], 'QUANTITY_MUST_BE_INTEGER'),
    ])
    def test_refused_lines_write_nothing(self, world, lines, code):
        good = lend(world, (world.cable, 2)).loans[0]
        loan = lend(world, (world.grinder, 2)).loans[0]
        # The good line first: all or nothing.
        refused(code, give_back, world, (good, 1), *[(loan, *line) for line in lines])

    @pytest.mark.parametrize('when', [1, -1])
    def test_return_date(self, world, when):
        loan = lend(world, (world.grinder, 1)).loans[0]
        refused('invalid', give_back, world, (loan, 1), returned_on=days(when))

    def test_empty_batch(self, world):
        refused('TOOL_LOAN_EMPTY', give_back, world)

    def test_unknown_loan_or_of_another_warehouse(self, world):
        mine = lend(world, (world.grinder, 1)).loans[0]
        other = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0]
        error = refused('LOAN_NOT_FOUND', give_back, world, (mine, 1), (other, 1))
        assert error.status_code == 404

    def test_closed_and_cancelled_loans(self, world):
        closed, cancelled = lend(world, (world.grinder, 1), (world.cable, 1)).loans
        give_back(world, (closed, 1))
        tool_loans.cancel_loan(user=world.central_keeper, loan_id=cancelled.pk, reason='error')
        for loan in (closed, cancelled):
            error = refused('LOAN_CLOSED', give_back, world, (loan, 1))
            assert error.status_code == 409

    def test_ceased_worker_can_still_return(self, world):
        loan = lend(world, (world.grinder, 1)).loans[0]
        type(world.worker).objects.filter(pk=world.worker.pk).update(estado='CESADO')
        result = give_back(world, (loan, 1))
        assert tool_loans.worker_is_active(result.loans[0]) is False

    def test_identical_event_within_the_window(self, world, real_exit_guards):
        loan = lend(world, (world.grinder, 3)).loans[0]
        give_back(world, (loan, 1))
        error = refused('DUPLICATE_RETURN', give_back, world, (loan, 1))
        assert error.status_code == 409
        give_back(world, (loan, 2))                  # another quantity is another event
        refused('DUPLICATE_RETURN', give_back, world, (loan, 2))   # even if it closed the loan
        assert_invariants()

    def test_double_submit_window_expires(self, world, real_exit_guards):
        loan = lend(world, (world.grinder, 2)).loans[0]
        give_back(world, (loan, 1))
        ToolReturn.objects.update(created_at=ToolReturn.objects.get().created_at - datetime.timedelta(seconds=16))
        give_back(world, (loan, 1))


# ---------------------------------------------------------------------------
# How much of a loan can come back
# ---------------------------------------------------------------------------

class TestReturnQuantity:
    def change(self, item, **fields):
        type(item).objects.filter(pk=item.pk).update(**fields)

    def test_the_whole_pending_is_accepted_after_the_unit_became_whole(self, world):
        loan = lend(world, (world.cable, '2.5')).loans[0]
        self.change(world.cable, unit='UND')
        error = refused('QUANTITY_MUST_BE_INTEGER', give_back, world, (loan, '0.5'))
        assert 'todo lo pendiente (2.5)' in str(error.detail)
        refused('QUANTITY_MUST_BE_INTEGER', give_back, world, (loan, 2), (loan, '0.5', 'LOST', 'x'))
        give_back(world, (loan, 1))                       # a whole part of it
        give_back(world, (loan, '1.5'))                   # exactly what is left
        assert figures(world.central, world.cable) == (D('20.5'), 0, 0)
        assert_invariants()

    def test_the_whole_pending_in_one_line_may_be_damaged(self, world):
        loan = lend(world, (world.cable, '2.5')).loans[0]
        self.change(world.cable, unit='UND')
        give_back(world, (loan, '2.5', 'DAMAGED', 'x'))
        assert figures(world.central, world.cable) == (D('20.5'), 0, D('2.5'))
        assert_invariants()

    @pytest.mark.parametrize('lines', [
        [('0.5',)], [('0.5', 'LOST', 'x')], [('0.5',), ('0.5', 'LOST', 'x')],
    ])
    def test_equipment_with_serial_comes_back_whole(self, world, lines):
        self.change(world.drill, unit='M')
        loan = lend(world, (world.drill, 1)).loans[0]
        error = refused(
            'SERIALIZED_ITEM_SINGLE_UNIT', give_back, world, *[(loan, *line) for line in lines],
        )
        assert error.status_code == 409
        give_back(world, (loan, 1, 'LOST', 'x'))
        assert_invariants()

    def test_a_serial_given_to_a_half_lent_item_does_not_block_its_return(self, world):
        """0.5 lent out of 1, then the item gets a serial: the 0.5 is all that is pending."""
        load(world, world.a, world.cable, 1)
        loan = lend(world, (world.cable, '0.5'), user=world.keeper_a, warehouse=world.a).loans[0]
        self.change(world.cable, serial_number='C-1')
        give_back(world, (loan, '0.5'), user=world.keeper_a, warehouse=world.a)
        assert_invariants()

    def test_cancelling_never_depends_on_the_unit_nor_the_serial(self, world):
        loan = lend(world, (world.cable, '2.5')).loans[0]
        self.change(world.cable, unit='UND', serial_number='C-2')
        tool_loans.cancel_loan(user=world.central_keeper, loan_id=loan.pk, reason='x')
        assert figures(world.central, world.cable) == (D('20.5'), 0, 0)
        assert_invariants()


def test_worker_search_picks_workers_and_counts_all_they_hold(world):
    lend(world, (world.grinder, 1), worker_name='José Ficticio')
    lend(
        world, (world.grinder, 1), worker_name='jose ficticio', loan_date=days(-5), due_date=days(-1),
    )
    lend(world, (world.grinder, 1), worker_name='Otra Persona')
    rows = tool_loans.worker_rows(tool_loans.workers_queryset(world.chief, search='josé'))
    assert [(r['open_loans'], r['overdue_loans'], r['oldest_loan_date']) for r in rows] == [
        (2, 1, days(-5)),
    ]
    listed = tool_loans.filter_loans(tool_loans.visible_loans(world.chief), {'search': 'josé'})
    assert listed.count() == 1          # the list is per loan


def test_workers_are_sorted_by_the_name_they_are_shown_with(world):
    lend(world, (world.grinder, 1), worker_name='Pruébas Juan')
    lend(world, (world.grinder, 1), worker_name='Juan Pruébas')          # the latest: the one shown
    lend(world, (world.grinder, 1), worker_name='Luis Prueba')
    # Same shown name, two workers: the key breaks the tie.
    lend(world, (world.grinder, 1), worker_name='Luis Prueba', user=world.keeper_a, warehouse=world.a)
    lend(world, (world.grinder, 1))
    type(world.worker).objects.filter(pk=world.worker.pk).update(apellidos_nombres='Luis Prueba')
    ToolLoan.objects.filter(personal=world.worker).update(worker_name='Luis Prueba')

    queryset = tool_loans.workers_queryset(world.chief)
    rows = tool_loans.worker_rows(queryset)
    assert [(r['worker']['name'], r['worker']['key'], r['open_loans']) for r in rows] == [
        ('Juan Pruébas', 'juan pruebas', 2),
        ('Luis Prueba', 'luis prueba', 2),
        ('Luis Prueba', f'p:{world.worker.pk}', 1),
    ]
    pages = [tool_loans.worker_rows(queryset[i:i + 1])[0]['worker']['key'] for i in range(3)]
    assert pages == [r['worker']['key'] for r in rows]


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------

class TestCancel:
    def cancel(self, world, loan, user=None, reason='Registro equivocado'):
        return tool_loans.cancel_loan(
            user=user or world.central_keeper, loan_id=loan.pk, reason=reason,
        )

    def test_gives_the_units_back(self, world):
        loan = lend(world, (world.grinder, 4)).loans[0]
        cancelled = self.cancel(world, loan)
        assert figures(world.central, world.grinder) == (10, 0, 0)
        assert tool_loans.loan_status(cancelled) == 'cancelled'
        assert (cancelled.closed_quantity, cancelled.cancel_reason, cancelled.cancelled_by) == (
            0, 'Registro equivocado', world.central_keeper,
        )
        assert cancelled.pending_quantity == 0
        assert_invariants()

    def test_refusals(self, world):
        loan = lend(world, (world.grinder, 2)).loans[0]
        refused('CANCEL_REASON_REQUIRED', self.cancel, world, loan, reason='  ')
        give_back(world, (loan, 1))
        assert refused('LOAN_HAS_RETURNS', self.cancel, world, loan).status_code == 409
        done = lend(world, (world.grinder, 1)).loans[0]
        self.cancel(world, done)
        refused('LOAN_CLOSED', self.cancel, world, done)

    def test_out_of_reach_is_404_and_logistics_is_403(self, world):
        loan = lend(world, (world.grinder, 1)).loans[0]
        refused('LOAN_NOT_FOUND', self.cancel, world, loan, user=world.keeper_a)
        refused('LOAN_NOT_FOUND', self.cancel, world, loan, user=world.requester)
        refused('WAREHOUSE_FORBIDDEN', self.cancel, world, loan, user=world.chief)


# ---------------------------------------------------------------------------
# Who
# ---------------------------------------------------------------------------

class TestScope:
    @pytest.mark.parametrize('who, store', [
        ('chief', 'central'), ('supervisor', 'central'), ('coordinator', 'central'),
        ('requester', 'central'), ('keeper_a', 'central'), ('central_keeper', 'a'),
        ('keeper_b', 'a'),
    ])
    def test_only_the_keeper_of_the_warehouse_writes(self, world, who, store):
        user, warehouse = getattr(world, who), getattr(world, store)
        keeper = world.central_keeper if store == 'central' else world.keeper_a
        loan = lend(world, (world.grinder, 1), user=keeper, warehouse=warehouse).loans[0]
        refused('WAREHOUSE_FORBIDDEN', lend, world, (world.grinder, 1), user=user, warehouse=warehouse)
        refused('WAREHOUSE_FORBIDDEN', give_back, world, (loan, 1), user=user, warehouse=warehouse)

    def test_superuser_has_no_bypass(self, world, superuser):
        refused('WAREHOUSE_FORBIDDEN', lend, world, (world.grinder, 1), user=superuser)
        assert not tool_loans.visible_loans(superuser).exists()

    def test_logistics_who_is_also_a_keeper(self, world):
        from apps.core.models import UserRole

        UserRole.objects.create(user=world.chief, role=RoleChoices.CENTRAL_WAREHOUSE)
        lend(world, (world.grinder, 1), user=world.chief)
        refused(
            'WAREHOUSE_FORBIDDEN', lend, world, (world.grinder, 1), user=world.chief,
            warehouse=world.a,
        )

    def test_reads_follow_the_scope(self, world, django_assert_num_queries):
        central = lend(world, (world.grinder, 2), due_date=today(), loan_date=days(-1)).loans[0]
        site = lend(
            world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a,
            worker_name='Ana Obra Prueba', loan_date=days(-3), due_date=days(-1), kind='FIELD',
        ).loans[0]
        broken = lend(world, (world.cable, 1)).loans[0]
        give_back(world, (broken, 1, 'LOST', 'x'))

        def seen(user, warehouse=None):
            return {l.pk for l in tool_loans.visible_loans(user, warehouse)}

        assert seen(world.chief) == {central.pk, site.pk, broken.pk}
        assert seen(world.chief, world.a) == {site.pk}
        assert seen(world.central_keeper) == {central.pk, broken.pk}
        assert seen(world.central_keeper, world.a) == set()
        assert seen(world.keeper_a) == {site.pk}
        assert seen(world.keeper_b) == seen(world.requester) == set()
        assert tool_loans.get_loan(world.keeper_a, site.pk).pk == site.pk
        with pytest.raises(tool_loans.LoanNotFound):
            tool_loans.get_loan(world.keeper_a, central.pk)

        assert tool_loans.summary(world.chief) == {
            'open': 2, 'overdue': 1, 'lent_today': 1, 'returned_today': 1, 'out_of_service_open': 1,
        }
        assert tool_loans.summary(world.keeper_a) == {
            'open': 1, 'overdue': 1, 'lent_today': 0, 'returned_today': 0, 'out_of_service_open': 0,
        }
        assert set(tool_loans.summary(world.requester).values()) == {0}

        rows = tool_loans.worker_rows(tool_loans.workers_queryset(world.chief))
        assert [(r['worker']['name'], r['open_loans'], r['overdue_loans']) for r in rows] == [
            ('Ana Obra Prueba', 1, 1), ('ZUTANO PRUEBA, Fulano', 1, 0),
        ]
        assert rows[0]['oldest_loan_date'] == days(-3)
        assert tool_loans.worker_rows(tool_loans.workers_queryset(world.keeper_b)) == []
        assert len(tool_loans.workers_queryset(world.chief, search='zutano')) == 1
        with django_assert_num_queries(3):          # roles, rows, latest loans
            tool_loans.worker_rows(tool_loans.workers_queryset(world.chief))

        loans = list(tool_loans.visible_loans(world.chief))
        with django_assert_num_queries(0):
            for loan in loans:
                (loan.warehouse.name, loan.warehouse.project, loan.inventory.product_code,
                 tool_loans.worker_is_active(loan), loan.registered_by.username, loan.cancelled_by)
        detail = tool_loans.get_loan(world.chief, broken.pk)
        with django_assert_num_queries(0):
            assert [r.received_by.username for r in detail.returns.all()] == ['t_central']

    def test_a_typed_name_is_never_a_document(self, world):
        for name in ('90000001', 'FK-7001', 'Ana 1234 Prueba', '123'):
            with pytest.raises(tool_loans.InvalidValue) as error:
                lend(world, (world.grinder, 1), worker_name=name)
            assert list(error.value.detail) == ['worker_name'], name
        assert not tool_loans.visible_loans(world.chief).exists()

        assert lend(world, (world.grinder, 1), worker_name='Cuadrilla 12').created
        Personal.objects.filter(pk=world.worker.pk).update(apellidos_nombres='PRUEBA 123456')
        assert lend(world, (world.grinder, 1)).loans[0].worker_name == 'PRUEBA 123456'

    def test_date_range_and_returns_flag(self, world):
        old = lend(world, (world.grinder, 1), loan_date=days(-5)).loans[0]
        new = lend(world, (world.grinder, 1)).loans[0]

        def found(**params):
            return [
                l.pk for l in
                tool_loans.filter_loans(tool_loans.visible_loans(world.chief), params)
            ]

        assert found(date_from=days(-5).isoformat()) == [new.pk, old.pk]
        assert found(date_from=days(-4).isoformat()) == [new.pk]
        assert found(date_to=days(-5).isoformat()) == [old.pk]
        assert found(date_to=days(-6).isoformat()) == []
        for params in ({'date_from': 'x'}, {'date_from': days(0).isoformat(),
                                            'date_to': days(-1).isoformat()}):
            with pytest.raises(tool_loans.InvalidValue):
                found(**params)

        assert tool_loans.wants_returns({}) is False
        assert tool_loans.wants_returns({'with_returns': 'false'}) is False
        assert tool_loans.wants_returns({'with_returns': 'true'}) is True
        with pytest.raises(tool_loans.InvalidValue):
            tool_loans.wants_returns({'with_returns': '0'})

    def test_filters(self, world):
        old = lend(world, (world.grinder, 1), loan_date=days(-5), due_date=days(-2)).loans[0]
        serial = lend(world, (world.drill, 1), kind='FIELD', worker_name='Beto Campo').loans[0]
        back = lend(world, (world.cable, 1), loan_date=days(-4)).loans[0]
        give_back(world, (back, 1))
        wrong = lend(world, (world.grinder, 1)).loans[0]
        tool_loans.cancel_loan(user=world.central_keeper, loan_id=wrong.pk, reason='x')

        def found(**params):
            return {
                l.pk for l in
                tool_loans.filter_loans(tool_loans.visible_loans(world.chief), params)
            }

        assert found() == found(status='all') == {old.pk, serial.pk, back.pk, wrong.pk}
        assert found(status='open') == {old.pk, serial.pk}
        assert found(status='overdue') == {old.pk}
        assert found(status='closed') == {back.pk}
        assert found(kind='FIELD') == {serial.pk}
        assert found(personal=str(world.worker.pk)) == {old.pk, back.pk, wrong.pk}
        assert found(worker_key='beto campo') == {serial.pk}
        assert found(inventory=str(world.drill.pk)) == {serial.pk}
        assert found(date=today().isoformat()) == {serial.pk, back.pk}    # lent or returned today
        assert found(date=days(-5).isoformat()) == {old.pk}
        for text in ('beto', 'TL-002', 'taladro', 'zz-99'):
            assert found(search=text) == {serial.pk}, text
        assert found(search='a\x00') == set()
        for bad in ({'status': 'x'}, {'kind': 'x'}, {'personal': 'x'}, {'date': '01/01/2027'},
                    {'inventory': '-1'}):
            with pytest.raises(tool_loans.InvalidValue):
                found(**bad)


# ---------------------------------------------------------------------------
# With something really lent, everything else still adds up
# ---------------------------------------------------------------------------

class TestTheRestOfTheWarehouse:
    def test_exit_adjustment_and_transfer_cannot_take_what_is_lent(self, world):
        lend(world, (world.grinder, 8))
        with pytest.raises(ValueError, match=r'Disponible: 2 \(prestado: 8\), solicitado: 3'):
            movements.register_exit_batch(
                [{'inventory_id': world.grinder.pk, 'quantity': D(3)}], world.central, None,
                'EMPLOYEE', 'X', None, None, '', world.central_keeper,
            )
        with pytest.raises(ValueError, match='disponible negativo'):
            movements.register_adjustment(
                world.grinder, D(-3), world.central, None, 'x', world.central_keeper,
            )
        with pytest.raises(transfers.InsufficientStock):
            transfers.create_transfer(
                user=world.central_keeper, origin=world.central, destination=world.a.pk,
                items=[{'inventory': world.grinder, 'quantity': D(3)}],
            )
        assert figures(world.central, world.grinder) == (10, 8, 0)
        assert_invariants()

    def test_request_delivery_and_automatic_dispatch(self, world, requester):
        lend(world, (world.grinder, 8))
        rq = make_request(number='RQ-2027-0001', requester=requester, project=world.project_a)
        rq.status = RQStatusChoices.IN_STOCK
        rq.save(update_fields=['status'])
        line = make_line(rq, 1, quantity=5, inventory_item=world.grinder, confirmed=True)
        with pytest.raises(DeliveryError):
            deliver_request_items(
                rq.pk, world.central_keeper, [{'request_item_id': line.pk, 'quantity': D(3)}],
            )
        WorkflowEngine(rq, world.central_keeper, RoleChoices.CENTRAL_WAREHOUSE).execute('DISPATCHED')
        assert figures(world.central, world.grinder) == (8, 8, 0)
        assert_invariants()

    def test_a_warehouse_with_loans_cannot_be_deactivated(self, world):
        loan = lend(world, (world.grinder, 10), user=world.keeper_a, warehouse=world.a).loans[0]
        with pytest.raises(warehouses.WarehouseHasStock):
            warehouses.update_warehouse(world.a, user=world.chief, is_active=False)
        # Damaged units are still there too.
        give_back(world, (loan, 10, 'DAMAGED', 'x'), user=world.keeper_a, warehouse=world.a)
        with pytest.raises(warehouses.WarehouseHasStock):
            warehouses.update_warehouse(world.a, user=world.chief, is_active=False)

    def test_serial_rule_holds_while_lent_returned_and_damaged(self, world):
        def another_unit():
            load(world, world.a, world.drill, 1)

        loan = lend(world, (world.drill, 1)).loans[0]
        refused('SERIALIZED_ITEM_SINGLE_UNIT', another_unit)      # the lent one counts
        give_back(world, (loan, 1))
        refused('SERIALIZED_ITEM_SINGLE_UNIT', another_unit)
        again = lend(world, (world.drill, 1)).loans[0]
        give_back(world, (again, 1, 'LOST', 'no aparece'))
        refused('SERIALIZED_ITEM_SINGLE_UNIT', another_unit)
        refused('INSUFFICIENT_AVAILABLE_STOCK', lend, world, (world.drill, 1))
        assert figures(world.central, world.drill) == (1, 0, 1)
        assert_invariants()

    def test_assigning_the_historical_pool_moves_loans_and_records(self, world):
        load(world, world.legacy, world.grinder, 5)
        # The historical pool has no keeper: put the records there as data.
        loan = lend(world, (world.grinder, 3), user=world.keeper_a, warehouse=world.a).loans[0]
        give_back(world, (loan, 1, 'DAMAGED', 'x'), user=world.keeper_a, warehouse=world.a)
        ToolLoan.objects.update(warehouse=world.legacy)
        ToolOutOfService.objects.update(warehouse=world.legacy)
        from apps.warehouse.models import InventoryStock

        InventoryStock.objects.filter(warehouse=world.a, inventory=world.grinder).update(
            loaned_quantity=0, unserviceable_quantity=0,
        )
        InventoryStock.objects.filter(warehouse=world.legacy, inventory=world.grinder).update(
            loaned_quantity=2, unserviceable_quantity=1,
        )
        assert_invariants()

        preview = assign_legacy_site_warehouse('TR-A', dry_run=True)
        assert (preview['tool_loans'], preview['out_of_service']) == (1, 1)
        assert ToolLoan.objects.get().warehouse == world.legacy
        result = assign_legacy_site_warehouse('TR-A')
        assert (result['tool_loans'], result['out_of_service']) == (1, 1)
        assert figures(world.a, world.grinder) == (15, 2, 1)
        assert_invariants()
        again = assign_legacy_site_warehouse('TR-A')
        assert (again['tool_loans'], again['out_of_service']) == (0, 0)
        give_back(world, (loan, 2), user=world.keeper_a, warehouse=world.a)
        assert_invariants()


def test_logs_carry_no_names_dni_nor_badges(world, caplog):
    caplog.set_level(logging.DEBUG, logger='apps')
    logger = logging.getLogger('apps')
    logger.addHandler(caplog.handler)
    try:
        batch = lend(world, (world.grinder, 2), (world.cable, 1))
        give_back(world, (batch.loans[0], 1, 'LOST', 'nota secreta'))
        tool_loans.cancel_loan(
            user=world.central_keeper, loan_id=batch.loans[1].pk, reason='motivo secreto',
        )
        lend(world, (world.grinder, 1), worker_name='Nombre Libre Secreto')
        for attempt in (
            lambda: lend(world, (world.grinder, 99)),
            lambda: lend(world, (world.grinder, 1), personal_id=world.ceased.pk),
            lambda: lend(world, (world.grinder, 1), user=world.chief),
        ):
            with pytest.raises(Exception):
                attempt()
    finally:
        logger.removeHandler(caplog.handler)
    text = '\n'.join(
        f'{record.getMessage()} {record.__dict__}' for record in caplog.records
    )
    assert 'warehouse.tool_loan.created' in text and 'warehouse.tool_loan.returned' in text
    assert 'warehouse.tool_loan.cancelled' in text
    for secret in ('ZUTANO', 'Fulano', 'MENGANO', 'Nombre Libre', 'nombre libre', '90000001',
                   '90000002', 'FK-7001', 'Soldador', 'secret'):
        assert secret not in text, secret
