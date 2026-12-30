"""SYSPCC-045 · QA: concurrency across warehouses (PostgreSQL only: SQLite has no row locks)."""
import threading

import pytest
from django.db import connection, connections, transaction

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, InventoryStock, MovementGroup, Warehouse
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services import warehouses as warehouses_svc
from apps.warehouse.services.scope import resolve_legacy_warehouse

from .conftest import make_user

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='row locks need PostgreSQL'),
]


def in_thread(function, outcome, barrier=None):
    def run():
        try:
            if barrier:
                barrier.wait(timeout=10)
            outcome.append(('ok', function()))
        except Exception as exc:        # noqa: BLE001 - the test asserts on it
            outcome.append(('error', exc))
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.fixture
def world(central_store):
    projects = [Project.objects.create(code=f'PRY-K{n}', name=f'Proyecto K{n}') for n in (1, 2)]
    chief = make_user('conc_chief', RoleChoices.LOGISTICS_CHIEF)
    item = Inventory.objects.create(product_code='CONC-1', description='x', unit='EA')
    stores = [resolve_legacy_warehouse('SITE', p) for p in projects]
    for store in stores:
        movements_svc.register_entry_batch(
            [{'inventory_id': item.pk, 'quantity': 10}], store, None, 'PURCHASE', '', '', '', chief,
        )
    return {'chief': chief, 'item': item, 'stores': stores}


def exit_from(world, store, detail):
    return movements_svc.register_exit_batch(
        [{'inventory_id': world['item'].pk, 'quantity': 1}], store, None, 'PROJECT', detail,
        None, None, '', world['chief'],
    )


def test_two_creations_of_the_warehouse_of_one_project_leave_one(world):
    project = Project.objects.create(code='PRY-DUP', name='Doble')
    create = lambda: warehouses_svc.create_project_warehouse(project=project, name='', user=world['chief'])
    outcome: list = []
    with transaction.atomic():
        create()
        thread = in_thread(create, outcome)
        thread.join(timeout=1.5)
        assert thread.is_alive(), outcome           # waits on the unique index
    thread.join(timeout=10)
    assert isinstance(outcome[0][1], warehouses_svc.WarehouseProjectExists), outcome
    assert Warehouse.objects.filter(project=project).count() == 1


def test_simultaneous_creations_answer_one_ok_and_one_conflict(world):
    project = Project.objects.create(code='PRY-SIM', name='Simultáneo')
    create = lambda: warehouses_svc.create_project_warehouse(project=project, name='', user=world['chief'])
    barrier, outcome = threading.Barrier(2), []
    for thread in [in_thread(create, outcome, barrier) for _ in range(2)]:
        thread.join(timeout=15)
    assert sorted(kind for kind, _ in outcome) == ['error', 'ok'], outcome
    assert Warehouse.objects.filter(project=project).count() == 1


def test_a_locked_stock_in_one_warehouse_does_not_block_an_exit_of_the_item_in_another(world):
    first, second = world['stores']
    outcome: list = []
    with transaction.atomic():
        InventoryStock.objects.select_for_update().get(inventory=world['item'], warehouse=first)
        thread = in_thread(lambda: exit_from(world, second, 'b'), outcome)
        thread.join(timeout=10)
        assert not thread.is_alive() and outcome[0][0] == 'ok', outcome


def test_simultaneous_exits_in_two_warehouses_both_succeed_with_consecutive_guides(world):
    exit_from(world, world['stores'][0], 'first')            # the sequence row of the year exists
    barrier, outcome = threading.Barrier(2), []
    threads = [
        in_thread(lambda s=store, n=n: exit_from(world, s, f'p{n}'), outcome, barrier)
        for n, store in enumerate(world['stores'])
    ]
    for thread in threads:
        thread.join(timeout=15)
    assert [kind for kind, _ in outcome] == ['ok', 'ok'], outcome
    guides = sorted(MovementGroup.objects.filter(movement_type='EXIT')
                    .values_list('internal_guide_number', flat=True))
    assert [int(g.rsplit('-', 1)[1]) for g in guides] == [1, 2, 3]
    assert list(InventoryStock.objects.order_by('warehouse_id').values_list('quantity', flat=True)) == [8, 9]
