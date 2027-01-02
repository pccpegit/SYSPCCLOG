"""
SYSPCC-051: the automatic entry of RECEIVED leaves out the lines of an item with serial that do
not fit its single unit, instead of losing the whole voucher. All names are invented.
"""
from decimal import Decimal
from unittest import mock

import pytest

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.warehouse.models import (
    InventoryMovement,
    InventoryStock,
    WarehouseReceipt,
    WarehouseReceiptItem,
)
from apps.warehouse.services.rq_fulfillment import STOCK_SERIAL_SKIPPED_ACTION
from apps.warehouse.services.scope import get_central_warehouse, stock_rows_q

from .catalog_fixtures import (  # noqa: F401  (fixtures)
    make_inventory,
    make_item,
    make_stock,
    make_user,
    ops_rq,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def coordinator(db):
    return make_user('sr_coord', RoleChoices.LOGISTICS_COORDINATOR)


@pytest.fixture
def rq(ops_rq):
    ops_rq.status = RQStatusChoices.PO_GENERATED
    ops_rq.save(update_fields=['status'])
    return ops_rq


def equipment(code='SR-EQ', serial='SERIE-FICTICIA-1'):
    return make_inventory(code, 'Equipo de prueba', 'UND', serial_number=serial)


def cable():
    return make_inventory('SR-CAB', 'Cable de prueba', 'M')


def add(rq, number, item, quantity):
    return make_item(
        rq, number, quantity=quantity, unit=item.unit, inventory_item=item, confirmed=True,
    )


def receive(rq, user):
    WorkflowEngine(rq, user, RoleChoices.LOGISTICS_COORDINATOR).execute('RECEIVED')
    rq.refresh_from_db()
    assert rq.status == RQStatusChoices.RECEIVING


def stock(item) -> Decimal:
    rows = InventoryStock.objects.filter(stock_rows_q([get_central_warehouse()]), inventory=item)
    return sum((row.quantity for row in rows), Decimal('0'))


def entered():
    return sorted(
        InventoryMovement.objects.values_list('inventory__product_code', 'quantity')
    )


def receipt_lines():
    return sorted(WarehouseReceiptItem.objects.values_list('request_item__line_number', flat=True))


def notices(rq):
    return list(
        rq.activity_logs.filter(action=STOCK_SERIAL_SKIPPED_ACTION)
        .values_list('detail', flat=True)
    )


@pytest.mark.parametrize('held, quantity', [(1, 1), (0, 2), (0, '0.5')])
def test_the_line_that_does_not_fit_is_left_out_and_the_rest_enters(
    rq, coordinator, held, quantity,
):
    tool, wire = equipment(), cable()
    if held:
        make_stock(tool, held)
    add(rq, 1, tool, quantity)
    add(rq, 2, wire, 4)

    receive(rq, coordinator)

    assert entered() == [('SR-CAB', Decimal(4))]
    assert (stock(tool), stock(wire)) == (held, 4)
    assert receipt_lines() == [2]
    [detail] = notices(rq)
    assert f'línea 1 (SR-EQ, cantidad {quantity})' in detail
    assert 'ítem propio con su número de serie' in detail and 'SERIE-FICTICIA' not in detail
    assert 'línea 2' not in detail


@pytest.mark.parametrize('lent', [False, True])
def test_everything_left_out_writes_no_voucher_nor_receipt(rq, coordinator, lent):
    tool, other = equipment(), equipment('SR-EQ2', 'SERIE-FICTICIA-2')
    row = make_stock(tool, 1)
    if lent:
        InventoryStock.objects.filter(pk=row.pk).update(loaned_quantity=Decimal(1))
    add(rq, 1, tool, 1)
    add(rq, 2, other, 3)

    receive(rq, coordinator)

    assert not InventoryMovement.objects.exists() and not WarehouseReceipt.objects.exists()
    assert not WarehouseReceiptItem.objects.exists()
    [detail] = notices(rq)
    assert 'línea 1 (SR-EQ, cantidad 1)' in detail and 'línea 2 (SR-EQ2, cantidad 3)' in detail


def test_equipment_that_fits_enters_normally(rq, coordinator):
    tool = equipment()
    add(rq, 1, tool, 1)

    receive(rq, coordinator)

    assert stock(tool) == 1 and receipt_lines() == [1] and not notices(rq)


def test_two_lines_of_one_equipment_only_the_first_enters(rq, coordinator):
    tool = equipment()
    add(rq, 1, tool, 1)
    add(rq, 2, tool, 1)

    receive(rq, coordinator)

    assert entered() == [('SR-EQ', Decimal(1))]
    assert stock(tool) == 1 and receipt_lines() == [1]
    [detail] = notices(rq)
    assert 'línea 2' in detail and 'línea 1' not in detail


def test_without_serial_nothing_changes(rq, coordinator):
    tool, wire = equipment(serial=''), cable()
    make_stock(tool, 5)
    add(rq, 1, tool, 2)
    add(rq, 2, tool, 3)
    add(rq, 3, wire, 4)

    receive(rq, coordinator)

    assert entered() == [('SR-CAB', Decimal(4)), ('SR-EQ', Decimal(2)), ('SR-EQ', Decimal(3))]
    assert (stock(tool), stock(wire)) == (10, 4)
    assert receipt_lines() == [1, 2, 3] and not notices(rq)
    assert list(rq.activity_logs.values_list('action', flat=True)) == ['RECEIVED']


def test_the_notice_survives_a_failure_of_the_entry(rq, coordinator):
    tool, wire = equipment(), cable()
    make_stock(tool, 1)
    add(rq, 1, tool, 1)
    add(rq, 2, wire, 4)

    with mock.patch(
        'apps.warehouse.services.movements.register_entry_batch', side_effect=RuntimeError('boom'),
    ):
        receive(rq, coordinator)

    assert stock(wire) == 0 and not WarehouseReceipt.objects.exists()
    assert len(notices(rq)) == 1
