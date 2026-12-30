"""
SYSPCC-047 · QA: the whole state machine (every state x every action), the contract codes not
covered elsewhere, and what each database constraint refuses (by name).
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    Warehouse,
    WarehouseTransfer,
    WarehouseTransferItem,
)

from .qa6_support import BASE, URL, act, client_for, create, load, payload, qa_world, reception

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db):
    w = qa_world()
    load(w, w.central, w.helmet, 50)
    load(w, w.central, w.cable, 50)
    return w


def sent(world, quantity=6) -> int:
    response = create(world, world.coordinator, world.central, world.a, (world.helmet, quantity))
    assert response.status_code == 201, response.json()
    return response.json()['id']


def receive(world, pk, quantity, note='x'):
    return act(world.keeper_a, pk, 'receive', reception((world.helmet, quantity), note=note))


def resolve(world, pk, action):
    return act(world.chief, pk, 'resolve-difference', {'action': action, 'note': 'x'})


def reach(world, state) -> int:
    pk = sent(world)
    steps = {
        'IN_TRANSIT': [],
        'RECEIVED': [lambda: receive(world, pk, 6)],
        'DIFFERENCE': [lambda: receive(world, pk, 2)],
        'RETURNED': [lambda: receive(world, pk, 2), lambda: resolve(world, pk, 'RETURN_TO_ORIGIN')],
        'WRITTEN_OFF': [lambda: receive(world, pk, 2), lambda: resolve(world, pk, 'WRITE_OFF')],
        'CANCELLED': [lambda: act(world.chief, pk, 'cancel', {'reason': 'x'})],
    }[state]
    for step in steps:
        assert step().status_code == 200
    return pk


NIT, NODIFF, DONE = 'TRANSFER_NOT_IN_TRANSIT', 'TRANSFER_HAS_NO_DIFFERENCE', 'DIFFERENCE_ALREADY_RESOLVED'
# state: (receive, cancel, return, write off); None = allowed
TABLE = {
    'IN_TRANSIT': (None, None, NODIFF, NODIFF),
    'RECEIVED': (NIT, NIT, NODIFF, NODIFF),
    'DIFFERENCE': (NIT, NIT, None, None),
    'RETURNED': (NIT, NIT, DONE, DONE),
    'WRITTEN_OFF': (NIT, NIT, DONE, DONE),
    'CANCELLED': (NIT, NIT, NODIFF, NODIFF),
}
ACTIONS = ('receive', 'cancel', 'RETURN_TO_ORIGIN', 'WRITE_OFF')


def snapshot():
    return (
        list(WarehouseTransfer.objects.values()),
        list(WarehouseTransferItem.objects.order_by('pk').values()),
        sorted(InventoryStock.objects.values_list('pk', 'quantity')),
        InventoryMovement.objects.count(),
        MovementGroup.objects.count(),
    )


@pytest.mark.parametrize('action', ACTIONS)
@pytest.mark.parametrize('state', TABLE)
def test_state_machine(world, state, action):
    pk = reach(world, state)
    before = snapshot()
    perform = {
        'receive': lambda: receive(world, pk, 6),
        'cancel': lambda: act(world.chief, pk, 'cancel', {'reason': 'x'}),
    }.get(action, lambda: resolve(world, pk, action))
    response = perform()
    code = TABLE[state][ACTIONS.index(action)]
    if code is None:
        assert response.status_code == 200, response.json()
        assert snapshot() != before
    else:
        assert (response.status_code, response.json()['code']) == (409, code), response.json()
        assert snapshot() == before


@pytest.mark.parametrize('field, value, status, code', [
    ('origin', 999999, 404, 'WAREHOUSE_NOT_FOUND'),
    ('origin', 'x' * 41, 404, 'WAREHOUSE_NOT_FOUND'),
    ('destination', 'NOPE', 404, 'WAREHOUSE_NOT_FOUND'),
    ('destination', None, 400, None),
    ('destination', '', 400, None),
    ('items', [{'inventory': 999999, 'quantity': '1'}], 400, None),
    ('items', [{'quantity': '1'}], 400, None),
    ('items', 'abc', 400, None),
    ('notes', 'x' * 2001, 400, None),
    ('movement_date', 'ayer', 400, None),
])
def test_invalid_payloads(world, field, value, status, code):
    body = payload(world.central, world.a, (world.helmet, 1))
    body[field] = value
    response = client_for(world.chief).post(URL, body, format='json')
    assert response.status_code == status, response.json()
    if code:
        assert response.json()['code'] == code
    assert not WarehouseTransfer.objects.exists()


def test_destination_and_origin_by_code_like_the_rest_of_the_module(world):
    body = payload(world.central, world.a, (world.helmet, 1))
    body.update(origin='CENTRAL', destination=world.a.code)
    assert client_for(world.chief).post(URL, body, format='json').status_code == 201


def test_a_backdated_send_cannot_be_received_before_it_left(world):
    day = timezone.localdate() - timedelta(days=5)
    pk = create(world, world.chief, world.central, world.a, (world.helmet, 1),
                movement_date=day.isoformat()).json()['id']
    early = act(world.keeper_a, pk, 'receive',
                reception((world.helmet, 1), reception_date=(day - timedelta(days=1)).isoformat()))
    assert early.status_code == 400
    same_day = act(world.keeper_a, pk, 'receive', reception((world.helmet, 1), reception_date=day.isoformat()))
    assert same_day.status_code == 200 and same_day.json()['reception_date'] == day.isoformat()


def test_double_submit_outside_the_window_registers_two(world, real_exit_guards):
    first = sent(world)
    refused = create(world, world.coordinator, world.central, world.a, (world.helmet, 6))
    assert refused.json()['code'] == 'DUPLICATE_TRANSFER'
    WarehouseTransfer.objects.filter(pk=first).update(created_at=timezone.now() - timedelta(seconds=16))
    assert create(world, world.coordinator, world.central, world.a, (world.helmet, 6)).status_code == 201
    # Another person sending the same is not a double submit.
    assert create(world, world.supervisor, world.central, world.a, (world.helmet, 6)).status_code == 201


def test_a_transfer_of_the_maximum_number_of_lines(world):
    from apps.warehouse.models import Inventory
    from apps.warehouse.serializers import MAX_BATCH_ITEMS

    items = [Inventory.objects.create(product_code=f'MX-{n:03d}', description='X' * 120, unit='UND')
             for n in range(MAX_BATCH_ITEMS)]
    for item in items:
        load(world, world.central, item, 1)
    response = create(world, world.chief, world.central, world.a, *[(item, 1) for item in items])
    assert response.status_code == 201, str(response.json())[:300]
    pk = response.json()['id']
    assert client_for(world.chief).get(f'{URL}{pk}/guide-pdf/').status_code == 200
    done = act(world.keeper_a, pk, 'receive', reception(*[(item, 1) for item in items]))
    assert done.status_code == 200 and done.json()['status'] == 'RECEIVED'


# ---------------------------------------------------------------------------
# What protects the history
# ---------------------------------------------------------------------------

def test_an_item_on_its_way_cannot_be_deleted(world):
    from apps.warehouse.models import Inventory

    item = Inventory.objects.create(product_code='DEL-1', description='x', unit='UND')
    load(world, world.central, item, 2)
    pk = create(world, world.chief, world.central, world.a, (item, 2)).json()['id']
    response = client_for(world.chief).delete(f'{BASE}inventory/{item.pk}/')
    assert response.status_code == 409, response.content
    assert Inventory.objects.filter(pk=item.pk).exists()
    assert act(world.keeper_a, pk, 'receive', reception((item, 2))).status_code == 200


def test_warehouses_and_vouchers_of_a_transfer_are_protected(world):
    transfer = WarehouseTransfer.objects.get(pk=sent(world))
    for target in (transfer.destination, transfer.out_group):
        with pytest.raises(ProtectedError), transaction.atomic():
            type(target).objects.get(pk=target.pk).delete()
    assert Warehouse.objects.filter(pk=world.a.pk).exists()


# A settlement with all its data, so that only the constraint under test is broken.
SETTLED = {'resolution_note': 'x', 'resolved_by': 'created_by', 'resolved_at': 'created_at'}


@pytest.mark.parametrize('constraint, state, values', [
    ('chk_transfer_distinct_warehouses', 'IN_TRANSIT', {'destination': 'origin'}),
    ('chk_transfer_resolution_status', 'RECEIVED', {'resolution': 'WRITE_OFF', **SETTLED}),
    ('chk_transfer_status_valid', 'IN_TRANSIT', {'status': 'LOST'}),
    ('chk_transfer_resolution_valid', 'DIFFERENCE', {'resolution': 'OTHER', **SETTLED}),
    ('chk_transfer_reception_data', 'RECEIVED', {'received_by': None}),
    ('chk_transfer_received_voucher', 'RECEIVED', {'in_group': None}),
    ('chk_transfer_difference_note', 'DIFFERENCE', {'difference_note': ''}),
    ('chk_transfer_cancel_data', 'CANCELLED', {'cancel_reason': ''}),
    ('chk_transfer_resolution_data', 'WRITTEN_OFF', {'resolved_at': None}),
    ('chk_transfer_return_voucher', 'RETURNED', {'return_group': None}),
    ('chk_transfer_distinct_vouchers', 'RECEIVED', {'in_group': 'out_group'}),
])
def test_each_constraint_refuses_its_case(world, constraint, state, values):
    pk = reach(world, state)
    transfer = WarehouseTransfer.objects.get(pk=pk)
    resolved = {k: getattr(transfer, v) if v in ('origin', 'out_group', 'created_by', 'created_at') else v for k, v in values.items()}
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        WarehouseTransfer.objects.filter(pk=pk).update(**resolved)
    # A state that does not exist also breaks the reception data; PostgreSQL names that one first.
    expected = {constraint, 'chk_transfer_reception_data' if state == 'IN_TRANSIT' else constraint}
    if constraint == 'chk_transfer_distinct_warehouses':
        expected = {constraint}
    assert any(name in str(error.value) for name in expected), str(error.value)


@pytest.mark.parametrize('constraint, values', [
    ('uniq_transferitem_item', None),
    ('chk_transferitem_sent_positive', {'quantity_sent': Decimal('-1')}),
    ('chk_transferitem_received_range', {'quantity_received': Decimal('-0.001')}),
    ('chk_transferitem_received_range', {'quantity_received': Decimal('6.001')}),
])
def test_line_constraints(world, constraint, values):
    line = WarehouseTransferItem.objects.get(transfer_id=sent(world))
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        if values is None:
            WarehouseTransferItem.objects.create(
                transfer_id=line.transfer_id, inventory_id=line.inventory_id, quantity_sent=1,
            )
        else:
            WarehouseTransferItem.objects.filter(pk=line.pk).update(**values)
    assert constraint in str(error.value) or 'UNIQUE' in str(error.value)


def test_every_declared_constraint_exists_in_the_database(db):
    from django.db import connection

    for model in (WarehouseTransfer, WarehouseTransferItem):
        with connection.cursor() as cursor:
            names = set(connection.introspection.get_constraints(cursor, model._meta.db_table))
        declared = {c.name for c in model._meta.constraints}
        if connection.vendor == 'sqlite':
            # SQLite names the check constraints; the unique one is reported as an autoindex.
            declared = {n for n in declared if n.startswith('chk_')}
        assert declared <= names, declared - names
