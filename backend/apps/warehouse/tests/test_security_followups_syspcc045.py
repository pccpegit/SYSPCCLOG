"""SYSPCC-045 · corrections of the security review (M-1, M-2, B-2, B-3, B-4)."""
import threading
from decimal import Decimal
from io import StringIO

import pytest
from django.core import mail
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test.utils import CaptureQueriesContext

from apps.core.enums import RoleChoices
from apps.core.models import Project
from apps.warehouse.models import Inventory, InventoryStock, Warehouse
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services import warehouses as warehouses_svc
from apps.warehouse.services.access import WarehouseInactive
from apps.warehouse.services.scope import resolve_legacy_warehouse
from apps.warehouse.tasks import check_low_stock_alerts

from .conftest import client_for, make_user

API = '/api/v1/warehouse/'
postgres_only = pytest.mark.skipif(connection.vendor != 'postgresql', reason='row locks need PostgreSQL')


@pytest.fixture
def world(db, central_store):
    project = Project.objects.create(code='PRY-SEC', name='Proyecto Seguridad')
    return {
        'project': project,
        'store': resolve_legacy_warehouse('SITE', project),
        'chief': make_user('sec_chief', RoleChoices.LOGISTICS_CHIEF),
        'keeper': make_user('sec_keeper', RoleChoices.SITE_WAREHOUSE, project=project),
    }


def new_item(client, **extra):
    body = {'product_code': 'SEC-1', 'description': 'NUEVO', 'unit': 'EA', **extra}
    return client.post(API + 'inventory/', body, format='json')


# -- M-1 -----------------------------------------------------------------------

@pytest.mark.parametrize('min_stock', ['500', '0.001'])
def test_a_site_keeper_cannot_set_a_minimum_stock(world, min_stock):
    response = new_item(client_for(world['keeper']), min_stock=min_stock)
    assert (response.status_code, response.json()['code']) == (403, 'CATALOG_FORBIDDEN')
    assert not Inventory.objects.filter(product_code='SEC-1').exists()


@pytest.mark.parametrize('extra', [{}, {'min_stock': '0'}])
def test_a_site_keeper_still_creates_items_without_minimum(world, extra):
    assert new_item(client_for(world['keeper']), **extra).status_code == 201
    assert Inventory.objects.get(product_code='SEC-1').min_stock == 0


def test_who_operates_the_central_sets_the_minimum(world):
    assert new_item(client_for(world['chief']), min_stock='500').status_code == 201


def test_the_low_stock_email_escapes_the_catalog(world, settings):
    settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
    Inventory.objects.create(
        product_code='<b>X</b>', description='<a href="http://evil">clic</a>', unit='<i>', min_stock=5,
    )
    check_low_stock_alerts()
    html = mail.outbox[0].alternatives[0][0]
    for raw in ('<b>X</b>', '<a href="http://evil">', '<i>'):
        assert raw not in html
    assert '&lt;a href=&quot;http://evil&quot;&gt;' in html


# -- M-2 -----------------------------------------------------------------------

@pytest.mark.parametrize('fmt', ['multipart', 'json', 'urlencoded'])
def test_renaming_never_deactivates(world, fmt):
    client = client_for(world['chief'])
    url = f'{API}warehouses/{world["store"].pk}/'
    if fmt == 'urlencoded':
        response = client.patch(url, 'name=Obra+Norte', content_type='application/x-www-form-urlencoded')
    else:
        response = client.patch(url, {'name': 'Obra Norte'}, format=fmt)
    assert response.status_code == 200, response.content
    assert (response.json()['name'], response.json()['is_active']) == ('Obra Norte', True)
    assert client.patch(url, {'is_active': False}, format='multipart').json()['is_active'] is False
    assert client.patch(url, {'name': 'Obra Sur'}, format='multipart').json()['is_active'] is False


# -- B-4 -----------------------------------------------------------------------

@pytest.mark.parametrize('length', [41, 5000])
def test_an_absurdly_long_warehouse_is_not_found(world, length):
    client = client_for(world['chief'])
    huge = '9' * length
    item = Inventory.objects.create(product_code='SEC-2', description='x', unit='EA')
    responses = [
        client.get(f'{API}inventory/?warehouse={huge}'),
        client.get(f'{API}movements/?warehouse={huge}'),
        client.get(f'{API}warehouses/{huge}/'),
        client.patch(f'{API}warehouses/{huge}/', {'name': 'x'}, format='json'),
        client.post(API + 'movements/batch-entry/', {
            'items': [{'inventory': item.pk, 'quantity': 1}], 'source_type': 'PURCHASE', 'warehouse': huge,
        }, format='json'),
    ]
    assert [(r.status_code, r.json()['code']) for r in responses] == [(404, 'WAREHOUSE_NOT_FOUND')] * 5


# -- B-2 -----------------------------------------------------------------------

def entry(world, item, store=None):
    return movements_svc.register_entry_batch(
        [{'inventory_id': item.pk, 'quantity': 1}], store or world['store'], None, 'PURCHASE', '', '', '',
        world['chief'],
    )


@pytest.fixture
def item(world):
    return Inventory.objects.create(product_code='SEC-3', description='x', unit='EA')


def test_a_write_rechecks_the_store_it_locks(world, item, monkeypatch):
    """Deactivated after the user was checked: the locked re-read refuses the write."""
    real = movements_svc.ensure_can_operate

    def then_deactivate(user, warehouse):
        real(user, warehouse)
        Warehouse.objects.filter(pk=warehouse.pk).update(is_active=False)

    monkeypatch.setattr(movements_svc, 'ensure_can_operate', then_deactivate)
    with pytest.raises(WarehouseInactive):
        entry(world, item)
    assert not InventoryStock.objects.filter(inventory=item).exists()


@postgres_only
def test_the_write_holds_a_share_lock_on_a_site_store_only(world, item):
    for store, locked in ((world['store'], True), (resolve_legacy_warehouse('CENTRAL'), False)):
        with CaptureQueriesContext(connection) as queries:
            entry(world, item, store)
        share = [i for i, q in enumerate(queries) if q['sql'].endswith('FOR SHARE')]
        assert bool(share) is locked
        if locked:          # taken before any stock row
            stock = next(i for i, q in enumerate(queries)
                         if 'inventory_stock' in q['sql'] and 'FOR UPDATE' in q['sql'])
            assert share[0] < stock


def in_thread(function, outcome):
    def run():
        try:
            outcome.append(('ok', function()))
        except Exception as exc:        # noqa: BLE001 - the test asserts on it
            outcome.append(('error', exc))
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_a_deactivation_waits_for_the_entry_in_flight_and_then_refuses(world, item):
    outcome: list = []
    with transaction.atomic():
        entry(world, item)
        thread = in_thread(
            lambda: warehouses_svc.update_warehouse(world['store'], user=world['chief'], is_active=False),
            outcome,
        )
        thread.join(timeout=1.5)
        assert thread.is_alive(), outcome          # blocked until the entry commits
    thread.join(timeout=10)
    assert isinstance(outcome[0][1], warehouses_svc.WarehouseHasStock), outcome


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_an_entry_waits_for_the_deactivation_in_flight_and_is_refused(world, item):
    outcome: list = []
    with transaction.atomic():
        warehouses_svc.update_warehouse(world['store'], user=world['chief'], is_active=False)
        thread = in_thread(lambda: entry(world, item), outcome)
        thread.join(timeout=1.5)
        assert thread.is_alive(), outcome
    thread.join(timeout=10)
    assert isinstance(outcome[0][1], WarehouseInactive), outcome
    assert not InventoryStock.objects.filter(inventory=item).exists()


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_two_entries_of_one_store_do_not_block_each_other(world, item):
    other = Inventory.objects.create(product_code='SEC-4', description='y', unit='EA')
    entry(world, item)                      # numbering rows exist: no race on the first number
    outcome: list = []
    with transaction.atomic():
        movements_svc.lock_warehouse_shared(world['store'])
        thread = in_thread(lambda: entry(world, other), outcome)
        thread.join(timeout=10)
        assert not thread.is_alive() and outcome[0][0] == 'ok', outcome


# -- B-3 -----------------------------------------------------------------------

def test_the_assignment_command_help_asks_for_no_activity():
    from apps.warehouse.management.commands.assign_legacy_site_warehouse import Command

    assert 'sin actividad' in Command.help


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_the_assignment_waits_for_a_movement_in_flight_without_deadlock(world, item):
    legacy = resolve_legacy_warehouse('SITE')
    entry(world, item, legacy)
    outcome: list = []
    with transaction.atomic():
        entry(world, item, legacy)          # holds the legacy store shared and its stock row
        thread = in_thread(
            lambda: call_command('assign_legacy_site_warehouse', '--project', 'PRY-SEC', stdout=StringIO()),
            outcome,
        )
        thread.join(timeout=1.5)
        assert thread.is_alive(), outcome
        entry(world, item, legacy)          # still able to go on: no lock cycle
    thread.join(timeout=10)
    assert outcome[0][0] == 'ok', outcome
    assert InventoryStock.objects.get(inventory=item).warehouse == world['store']
    assert InventoryStock.objects.get(inventory=item).quantity == Decimal('3')


# -- order independence, query counts and messages (review of the second stage) --

def test_the_answer_about_the_central_does_not_depend_on_its_row_existing(db):
    """A flushed database (``transaction=True`` neighbours) or a fresh one must answer the same."""
    from apps.warehouse.services import access

    chief = make_user('flush_chief', RoleChoices.LOGISTICS_CHIEF)
    keeper = make_user('flush_keeper', RoleChoices.CENTRAL_WAREHOUSE)
    for user in (chief, keeper):
        Warehouse.objects.all().delete()
        assert access.has_central_access(user) is True
        Warehouse.objects.all().delete()
        assert access.operates_central(user) is True
        Warehouse.objects.all().delete()
        assert access.user_scope(user)['can_manage_catalog'] is True


def test_the_warehouse_list_does_not_query_per_row(world):
    client = client_for(world['chief'])

    def queries():
        with CaptureQueriesContext(connection) as captured:
            assert client.get(API + 'warehouses/').status_code == 200
        return len(captured)

    before = queries()
    for n in range(8):
        resolve_legacy_warehouse('SITE', Project.objects.create(code=f'PRY-Q{n}', name=f'Q{n}'))
    assert queries() == before


def test_check_stock_reports_no_site_figure_without_a_project_warehouse(world, item):
    Project.objects.create(code='PRY-NONE', name='Sin almacén')
    client = client_for(world['chief'])
    url = f'{API}inventory/check-stock/?descriptions=SEC-3'
    missing = Project.objects.get(code='PRY-NONE').pk
    for suffix in ('', f'&project_id={missing}'):
        assert client.get(url + suffix).json()[0]['stock_obra'] is None
    assert client.get(f'{url}&project_id={world["project"].pk}').json()[0]['stock_obra'] == 0
