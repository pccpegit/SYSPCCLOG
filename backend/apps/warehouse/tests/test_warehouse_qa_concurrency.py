"""
SYSPCC-043 (QA): REAL concurrency (threads, separate connections) around warehouses.

As in ``test_rq_delivery_concurrency``, ``select_for_update()`` is a no-op in SQLite, so these
only run on PostgreSQL (production). ``transaction=True`` flushes the Central warehouse that
migration 0016 creates, which is exactly the "nobody created it yet" situation.
"""
import threading
import time
from decimal import Decimal

import pytest
from django.db import connection, connections, transaction

from apps.core.enums import RoleChoices
from apps.core.models import Project, User, UserRole
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import (  # noqa: F401  (fixtures)
    central_warehouse, make_inventory, make_item, make_request, make_stock,
)
from apps.warehouse.models import InventoryStock, Warehouse, WarehouseDispatchItem
from apps.warehouse.services import movements, site_locations
from apps.warehouse.services.scope import get_central_warehouse, resolve_legacy_warehouse

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != 'postgresql',
        reason='select_for_update() es un no-op en SQLite: la carrera solo es real en PostgreSQL.',
    ),
]


def _thread(fn, results, index, barrier=None):
    def worker():
        try:
            if barrier is not None:
                barrier.wait(timeout=10)
            results[index] = fn()
        except Exception as exc:  # noqa: BLE001 - the test inspects the exception
            results[index] = exc
        finally:
            connections.close_all()

    thread = threading.Thread(target=worker)
    thread.start()
    return thread


def _together(callables):
    results = [None] * len(callables)
    barrier = threading.Barrier(len(callables))
    threads = [_thread(fn, results, i, barrier) for i, fn in enumerate(callables)]
    for t in threads:
        t.join(timeout=60)
    return results


def _exit(item, quantity, user):
    # Different quantities per caller: identical exits are refused as a double click.
    return lambda: movements.register_exit(
        item, Decimal(quantity), 'CENTRAL', None, 'ADJUSTMENT', 'x', None, None, '', user,
    ).pk


def _rows(item):
    return list(InventoryStock.objects.filter(inventory=item).values_list('warehouse__code', 'quantity'))


@pytest.mark.parametrize('layout', ['legacy-only', 'legacy-and-linked'])
def test_two_simultaneous_exits_never_oversell(central_warehouse, layout):
    item = make_inventory('EPP-0001', 'Casco', 'UND')
    if layout == 'legacy-and-linked':
        InventoryStock.objects.create(
            inventory=item, warehouse_type='CENTRAL', warehouse=get_central_warehouse(), quantity=6,
        )
        make_stock(item, 4)
    else:
        make_stock(item, 10)

    results = _together([_exit(item, '7', central_warehouse), _exit(item, '6', central_warehouse)])

    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1 and isinstance(errors[0], ValueError), results
    [(code, quantity)] = _rows(item)
    assert code == 'CENTRAL' and quantity in (Decimal('3'), Decimal('4'))


def test_two_simultaneous_exits_that_fit_are_both_discounted(central_warehouse):
    item = make_inventory('EPP-0001', 'Casco', 'UND')
    make_stock(item, 10)

    results = _together([_exit(item, '3', central_warehouse), _exit(item, '4', central_warehouse)])

    assert not [r for r in results if isinstance(r, Exception)], results
    assert _rows(item) == [('CENTRAL', Decimal('3'))]


def _wait_until_someone_waits_for_a_lock(timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            # Inside a transaction the activity view is frozen at its first read.
            cursor.execute('SELECT pg_stat_clear_snapshot()')
            cursor.execute(
                "SELECT COUNT(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            if cursor.fetchone()[0]:
                return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize('central_exists', [False, True], ids=['central-not-yet-committed', 'central-exists'])
def test_dispatch_waiting_on_a_row_being_adopted_still_sees_its_stock(
    central_warehouse, project, requester, central_exists,
):
    """
    Transaction A adopts the legacy pool row (and may be creating the Central) while an automatic
    dispatch waits for that row. After A commits, PostgreSQL re-checks the row against B's
    snapshot: if the Central was not visible when B's locking statement started, the adopted row
    drops out of the pool and the RQ is dispatched with NOTHING (``_lock_pool`` guards it).
    """
    if central_exists:
        get_central_warehouse()
    item = make_inventory('EPP-0001', 'Casco', 'UND')
    make_stock(item, 10)
    rq = make_request(number='RQ-QA43-1', requester=requester, project=project, status='IN_STOCK')
    make_item(rq, 1, quantity=6, inventory_item=item, confirmed=True)
    adopted, results = threading.Event(), [None, None]

    def holder():
        with transaction.atomic():
            _exit(item, '1', central_warehouse)()
            adopted.set()
            assert _wait_until_someone_waits_for_a_lock(), 'the dispatch never blocked'
        return 'ok'

    def dispatch():
        assert adopted.wait(timeout=10)
        return WorkflowEngine(rq, central_warehouse, RoleChoices.CENTRAL_WAREHOUSE).execute('DISPATCHED')

    threads = [_thread(holder, results, 0), _thread(dispatch, results, 1)]
    for t in threads:
        t.join(timeout=60)

    assert not [r for r in results if isinstance(r, Exception)], results
    assert sum(d.quantity_dispatched for d in WarehouseDispatchItem.objects.all()) == Decimal('6')
    assert _rows(item) == [('CENTRAL', Decimal('3'))]


def test_parallel_get_central_warehouse_creates_one():
    assert not Warehouse.objects.exists()

    results = _together([lambda: get_central_warehouse().pk] * 8)

    assert not [r for r in results if isinstance(r, Exception)], results
    assert Warehouse.objects.filter(kind='CENTRAL').count() == 1 and len(set(results)) == 1


def test_parallel_first_use_of_a_project_warehouse_creates_one(project):
    results = _together([lambda: resolve_legacy_warehouse('SITE', project.pk).pk] * 8)

    assert not [r for r in results if isinstance(r, Exception)], results
    assert Warehouse.objects.filter(project=project).count() == 1 and len(set(results)) == 1


@pytest.mark.parametrize('layout', ['no-row', 'existing-row'])
def test_set_location_and_an_entry_of_the_same_item_at_once(layout):
    """SYSPCC-046: one row, the whole entry and the location, whichever goes first."""
    project = Project.objects.create(code='PRY-LOC', name='Proyecto ubicación')
    store = resolve_legacy_warehouse('SITE', project)
    keeper = User.objects.create_user(username='keeper_loc', email='k@test.com', password='x')
    UserRole.objects.create(user=keeper, role=RoleChoices.SITE_WAREHOUSE, project=project)
    item = make_inventory('EPP-0001', 'Casco', 'UND')
    if layout == 'existing-row':
        InventoryStock.objects.create(
            inventory=item, warehouse=store, warehouse_type='SITE', project=project, quantity=2,
        )

    def place():
        return site_locations.set_site_location(
            user=keeper, inventory=item, warehouse=store, location='Rack 1',
        )

    def receive():
        return movements.register_entry_batch(
            [{'inventory_id': item.pk, 'quantity': 5}], store, None, 'PURCHASE', '', '', '', keeper,
        ).pk

    results = _together([place, receive])

    assert not [r for r in results if isinstance(r, Exception)], results
    [row] = InventoryStock.objects.filter(inventory=item)
    assert row.site_location == 'Rack 1'
    assert row.quantity == Decimal('7' if layout == 'existing-row' else '5')
