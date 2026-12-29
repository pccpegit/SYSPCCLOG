"""
SYSPCC-048 · QA: with the switch off nothing changes.

The same long scenario (batches, refusals, reversal, automatic dispatch with a shortage, late
reversal) runs where no transfer can happen: no project warehouse, warehouse with the switch off,
inactive warehouse with the switch on. What is written and answered must be identical, and equal
to the literal expected values of the behaviour before this stage.
"""
from decimal import Decimal

import pytest

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.warehouse.models import (
    InventoryMovement,
    MovementGroup,
    Warehouse,
    WarehouseDispatch,
    WarehouseTransfer,
)

from . import qa7_support as q

pytestmark = pytest.mark.django_db

VARIANTS = ('no_warehouse', 'switch_off', 'inactive_with_switch_on')


def _prepare(variant):
    w = q.build_world(stock=0)
    q.load(w, w.central, w.helmet, 20)
    q.load(w, w.central, w.cable, 3)            # short: the automatic dispatch is partial
    if variant == 'no_warehouse':
        w.store.delete()
    elif variant == 'inactive_with_switch_on':
        q.set_switch(w.store)
        w.store.is_active = False
        w.store.save(update_fields=['is_active'])
    return w


def _scenario(w, rq):
    one, two = rq.lines
    answers = []

    def note(response):
        body = response.json()
        answers.append((response.status_code, body.get('code'), body.get('transfer')))
        if response.status_code == 201:
            assert body['picking']['delivery_destination'] == {'mode': 'CONSUMPTION'}
            assert [row['transfer'] for row in body['picking']['deliveries']] == [None] * len(
                body['picking']['deliveries'])
        return body

    first = note(q.deliver(w, rq, (one, 3), (two, 1)))
    note(q.deliver(w, rq, (one, 3), (two, 1)))                  # double click
    note(q.deliver(w, rq, (one, 99)))                           # over the remainder
    note(q.deliver(w, rq, (two, 5)))                            # over the stock
    note(q.reverse(w, rq, first['delivery']['id']))
    note(q.reverse(w, rq, first['delivery']['id']))             # twice
    second = note(q.deliver(w, rq, (one, 4)))
    q.engine(rq, w.keeper, RoleChoices.CENTRAL_WAREHOUSE, 'DISPATCHED')
    note(q.reverse(w, rq, second['delivery']['id']))            # too late
    note(q.deliver(w, rq, (one, 1)))                            # too late
    q.engine(rq, w.site_keeper, RoleChoices.SITE_WAREHOUSE, 'WAREHOUSE_RECORDS_UPDATED')
    return answers


def _written(w, rq):
    movements = [
        (m.movement_type, m.inventory.product_code, m.quantity, m.warehouse, m.project_id,
         m.destination_type, m.source_type, m.group.notes)
        for m in InventoryMovement.objects.filter(supplier_name='')
        .exclude(source_type='PURCHASE')
        .select_related('inventory', 'group').order_by('pk')
    ]
    documents = [
        (d.origin, d.origin_warehouse.code, d.destination_project_id == w.project.pk,
         d.reverses_id is not None, d.dispatch_number == d.movement_group.group_number,
         sorted((i.request_item.line_number, i.quantity_dispatched) for i in d.items.all()))
        for d in WarehouseDispatch.objects.filter(request=rq).order_by('pk')
    ]
    guides = [
        int(g.rsplit('-', 1)[1]) for g in MovementGroup.objects.filter(movement_type='EXIT')
        .order_by('pk').values_list('internal_guide_number', flat=True)
    ]
    return movements, documents, guides, q.stock(w.central, w.helmet), q.stock(w.central, w.cable)


@pytest.mark.parametrize('variant', VARIANTS)
def test_the_whole_scenario_is_consumption_as_before(variant):
    w = _prepare(variant)
    rq = q.make_rq(w, lines=((10, 'helmet'), (8, 'cable')))

    answers = _scenario(w, rq)

    assert answers == [
        (201, None, None),
        (409, 'DUPLICATE_DELIVERY', None),
        (409, 'DELIVERY_LINES_INVALID', None),
        (409, 'DELIVERY_LINES_INVALID', None),
        (201, None, None),
        (409, 'ALREADY_REVERSED', None),
        (201, None, None),
        (409, 'RQ_NOT_REVERSIBLE_STATE', None),
        (409, 'INVALID_STATE', None),
    ]
    movements, documents, guides, helmets, cable = _written(w, rq)
    name = w.project.name
    batch = f'Entrega RQ {rq.rq_number}'
    auto = f'Despacho automático RQ {rq.rq_number}'
    assert [(m[0], m[1], m[2], m[3], m[4], m[5], m[7]) for m in movements] == [
        ('EXIT', 'Q7-001', Decimal('3'), 'CENTRAL', None, 'PROJECT', batch),
        ('EXIT', 'Q7-002', Decimal('1'), 'CENTRAL', None, 'PROJECT', batch),
        ('ENTRY', 'Q7-001', Decimal('3'), 'CENTRAL', None, '', movements[2][7]),
        ('ENTRY', 'Q7-002', Decimal('1'), 'CENTRAL', None, '', movements[3][7]),
        ('EXIT', 'Q7-001', Decimal('4'), 'CENTRAL', None, 'PROJECT', batch),
        ('EXIT', 'Q7-001', Decimal('6'), 'CENTRAL', None, 'PROJECT', auto),
        ('EXIT', 'Q7-002', Decimal('3'), 'CENTRAL', None, 'PROJECT', auto),
    ], name
    assert [d[3] for d in documents] == [False, True, False, False]
    assert all(d[0] == 'CENTRAL' and d[1] == 'CENTRAL' and d[2] and d[4] for d in documents)
    assert guides == [1, 2, 3]
    assert (helmets, cable) == (Decimal('10'), Decimal('0'))
    assert not WarehouseTransfer.objects.exists()
    assert rq.status == RQStatusChoices.DELIVERED
    # The warehouse of the project, when there is one, never moves.
    for store in Warehouse.objects.filter(project=w.project):
        assert q.stock(store, w.helmet) == 0 and q.stock(store, w.cable) == 0


@pytest.mark.parametrize('variant', VARIANTS)
def test_the_request_detail_only_adds_empty_keys(variant):
    w = _prepare(variant)
    rq = q.make_rq(w)
    assert q.deliver(w, rq, (rq.lines[0], 2)).status_code == 201

    detail = q.client_for(w.requester).get(f'{q.RQ_API}{rq.pk}/').json()

    assert detail['site_transfers'] == []
    assert detail['delivery_destination'] == {'mode': 'CONSUMPTION'}
    availability = q.client_for(w.chief).get(f'{q.RQ_API}{rq.pk}/stock-availability/').json()
    expected = '0.000' if variant == 'switch_off' else None
    assert [row['project_warehouse_stock'] for row in availability['items']] == [expected]


def test_administration_with_the_switch_on_never_creates_a_transfer(department):
    """IN_STOCK -> DELIVERED and QUALITY_APPROVED -> DISPATCHED_TO_SITE, both consumption."""
    w = q.build_world()
    q.set_switch(w.store)
    requester = q.make_user('q7_adm', RoleChoices.REQUESTER, department=department)
    for number, status, user, role, result in (
        ('RQ-2026-0801', 'IN_STOCK', w.keeper, RoleChoices.CENTRAL_WAREHOUSE, 'DELIVERED'),
        ('RQ-2026-0802', 'QUALITY_APPROVED', w.supervisor, RoleChoices.LOGISTICS_SUPERVISOR,
         'DISPATCHED_TO_SITE'),
    ):
        rq = q.make_request(
            number=number, requester=requester, department=department, project=w.project,
            flow='ADMINISTRATIVE', status=status,
        )
        item = q.make_item(rq, 1, quantity=4, inventory_item=w.helmet, confirmed=True)

        assert q.picking(w, rq, user=user)['delivery_destination'] == {'mode': 'CONSUMPTION'}
        response = q.deliver(w, rq, (item, 1), user=user)
        assert response.status_code == 201, response.content
        assert response.json()['transfer'] is None
        assert q.engine(rq, user, role, 'DISPATCHED') == result
        assert [d.destination_department_id for d in rq.warehouse_dispatches.all()] == [
            department.pk, department.pk]

    assert not WarehouseTransfer.objects.exists()
    assert q.stock(w.store, w.helmet) == 0
    assert q.stock(w.central, w.helmet) == 92
