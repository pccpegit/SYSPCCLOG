"""
SYSPCC-051: lent / unserviceable quantities and serial number, at database level.
"""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction

from apps.core.enums import WarehouseOriginChoices
from apps.warehouse.models import Inventory, InventoryStock

pytestmark = pytest.mark.django_db


@pytest.fixture
def stock(central_store, make_item):
    item = make_item('HER000001', 'TALADRO PERCUTOR', 'UND', stock=10)
    return InventoryStock.objects.get(inventory=item)


def _set(stock, **values):
    with transaction.atomic():
        InventoryStock.objects.filter(pk=stock.pk).update(
            **{name: Decimal(str(value)) for name, value in values.items()}
        )


def _assert_rejected(stock, constraint, **values):
    with pytest.raises(IntegrityError) as error:
        _set(stock, **values)
    # SQLite and PostgreSQL both name the violated CHECK.
    assert constraint in str(error.value)


def test_defaults(stock):
    stock.refresh_from_db()
    assert stock.loaned_quantity == 0
    assert stock.unserviceable_quantity == 0
    assert Inventory.objects.get(pk=stock.inventory_id).serial_number == ''


@pytest.mark.parametrize('field, constraint', [
    ('loaned_quantity', 'inventory_stock_loaned_gte_0'),
    ('unserviceable_quantity', 'inventory_stock_unserviceable_gte_0'),
])
def test_negative_held_quantity_is_rejected(stock, field, constraint):
    _assert_rejected(stock, constraint, **{field: '-0.001'})


@pytest.mark.parametrize('loaned, unserviceable', [
    ('10.001', '0'),
    ('0', '10.001'),
    ('6', '4.001'),  # each one fits, the sum does not
])
def test_held_above_quantity_is_rejected(stock, loaned, unserviceable):
    _assert_rejected(
        stock, 'inventory_stock_held_lte_quantity',
        loaned_quantity=loaned, unserviceable_quantity=unserviceable,
    )


def test_held_equal_to_quantity_is_accepted(stock):
    _set(stock, loaned_quantity='6.5', unserviceable_quantity='3.5')

    stock.refresh_from_db()
    assert stock.loaned_quantity + stock.unserviceable_quantity == stock.quantity


def test_quantity_cannot_drop_below_held(stock):
    _set(stock, loaned_quantity='3', unserviceable_quantity='2')

    _assert_rejected(stock, 'inventory_stock_held_lte_quantity', quantity='4.999')
    _set(stock, quantity='5')  # exactly what is held

    stock.refresh_from_db()
    assert stock.quantity == 5


def test_violation_message_is_readable(stock):
    stock.loaned_quantity = Decimal('11')

    with pytest.raises(ValidationError) as error:
        stock.validate_constraints()

    assert 'Lo prestado más lo inoperativo no puede superar las existencias.' in error.value.messages


def test_serial_number_is_not_unique(make_item):
    make_item('HER000002', serial_number='SN-1')
    make_item('HER000003', serial_number='SN-1')

    assert Inventory.objects.filter(serial_number='SN-1').count() == 2


def test_previous_release_inserts_work_without_the_new_columns(central_store):
    """Rolling deploy: pods of the previous release do not list the new columns."""
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO inventory (product_code, description, unit, category, item_type, brand,'
            ' model_name, location, min_stock, order_number, purchase_order_ref, packing_list,'
            ' size, observation, created_at)'
            " VALUES ('OLD000001', 'COMBA', 'UND', '', 'TOOL', '', '', '', 0, '', '', '', '', '',"
            ' CURRENT_TIMESTAMP) RETURNING id'
        )
        inventory_id = cursor.fetchone()[0]
        cursor.execute(
            'INSERT INTO inventory_stock'
            ' (inventory_id, warehouse_type, warehouse_id, quantity, last_updated)'
            ' VALUES (%s, %s, %s, 2, CURRENT_TIMESTAMP)',
            [inventory_id, WarehouseOriginChoices.CENTRAL, central_store.pk],
        )

    item = Inventory.objects.get(pk=inventory_id)
    stock = InventoryStock.objects.get(inventory=item)
    assert item.serial_number == ''
    assert stock.loaned_quantity == 0
    assert stock.unserviceable_quantity == 0
