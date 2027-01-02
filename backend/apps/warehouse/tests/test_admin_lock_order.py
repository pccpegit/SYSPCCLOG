"""
SYSPCC-052: the admin locks the item before its stock rows, like the entries. All names are
invented. Real locks: PostgreSQL only.
"""
import threading
import time

import pytest
from django.db import connection, connections
from django.test import Client

from apps.warehouse.models import Inventory, InventoryStock
from apps.warehouse.services import movements, serial_numbers

from .test_admin_stock_delete import ADMIN, inline_data
from .tool_loan_world import D, loan_world

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='SQLite has no row locks.'),
]


@pytest.fixture
def world():
    return loan_world()


def against_an_entry(monkeypatch, world, item, admin_call):
    """
    An entry of ``item`` holds the item lock, ``admin_call`` runs, and only then the entry goes
    for the stock row. Returns ``(entry outcome, admin outcome)``.
    """
    item_locked = threading.Event()
    real = serial_numbers.ensure_room_for

    def slow(*args, **kwargs):
        real(*args, **kwargs)
        item_locked.set()
        time.sleep(1.5)

    monkeypatch.setattr(serial_numbers, 'ensure_room_for', slow)
    outcome = {}

    def run(name, call):
        try:
            outcome[name] = call()
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            outcome[name] = exc
        finally:
            connections.close_all()

    def entry():
        return movements.register_entry_batch(
            [{'inventory_id': item.pk, 'quantity': D(1)}], world.central, None, 'PURCHASE',
            '', '', '', world.chief,
        )

    def admin_after_the_item_is_locked():
        assert item_locked.wait(timeout=10)
        return admin_call()

    threads = [
        threading.Thread(target=run, args=('entry', entry)),
        threading.Thread(target=run, args=('admin', admin_after_the_item_is_locked)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcome['entry'], outcome['admin']


def item_with_an_empty_row(world, serial):
    item = Inventory.objects.create(
        product_code='TL-LK', description='EQUIPO', unit='UND', serial_number=serial,
    )
    InventoryStock.objects.create(
        inventory=item, warehouse=world.central, warehouse_type='CENTRAL', quantity=0,
    )
    return item


@pytest.mark.parametrize('what', ['save_lines', 'invalid_serial_field', 'delete_item'])
def test_no_deadlock_with_an_entry_in_flight(monkeypatch, world, superuser, what):
    item = item_with_an_empty_row(world, 'SN-LK')
    client = Client()
    client.force_login(superuser)
    url = f'{ADMIN}inventory/{item.pk}/'
    if what == 'delete_item':
        call = lambda: client.post(f'{url}delete/', {'post': 'yes'})
    else:
        data = inline_data(item, delete_pk=None)
        if what == 'invalid_serial_field':
            data['serial_number'] = 'x' * 101
        call = lambda: client.post(f'{url}change/', data)
    entry, response = against_an_entry(monkeypatch, world, item, call)
    assert not isinstance(entry, Exception), entry
    assert not isinstance(response, Exception), response
    assert response.status_code in (200, 302)
    assert Inventory.objects.filter(pk=item.pk).exists()
