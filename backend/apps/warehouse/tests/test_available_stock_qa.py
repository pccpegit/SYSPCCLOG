"""
SYSPCC-051 (QA): what ``test_available_stock.py`` leaves out. Free exits through their endpoints,
warehouses other than the Central, deliveries that travel to the project warehouse, the
ADMINISTRATIVE dispatch, the per-role scope of the new figures and a sweep of every write endpoint
with EVERYTHING held, where the check constraint must never surface as a 500. Names are invented.
"""
from decimal import Decimal

import pytest
from django.db.models import F

from apps.core.enums import RQStatusChoices
from apps.rq.models import ActivityLog
from apps.rq.tests.catalog_fixtures import adm_rq, make_item as make_line, ops_rq  # noqa: F401
from apps.warehouse.models import (
    GuideSequence,
    Inventory,
    InventoryMovement,
    InventoryStock,
    MovementGroup,
    WarehouseDispatch,
    WarehouseTransfer,
)
from apps.warehouse.services.scope import stock_rows_q

from .conftest import client_for
from .transfer_world import BASE, URL, build_world, load, payload

pytestmark = pytest.mark.django_db


def D(value) -> Decimal:
    return Decimal(str(value))


def row(warehouse, item) -> InventoryStock:
    return InventoryStock.objects.get(stock_rows_q([warehouse]), inventory=item)


def hold(warehouse, item, loaned=0, unserviceable=0):
    InventoryStock.objects.filter(pk=row(warehouse, item).pk).update(
        loaned_quantity=D(loaned), unserviceable_quantity=D(unserviceable),
    )


def hold_everything(warehouse, item):
    InventoryStock.objects.filter(pk=row(warehouse, item).pk).update(loaned_quantity=F('quantity'))


def figures(warehouse, item):
    r = row(warehouse, item)
    return r.quantity, r.loaned_quantity, r.unserviceable_quantity


def written():
    """Everything a refused exit must leave as it was, the guide counter included."""
    return (
        InventoryMovement.objects.count(), MovementGroup.objects.count(),
        WarehouseTransfer.objects.count(), WarehouseDispatch.objects.count(),
        sum(GuideSequence.objects.values_list('last_value', flat=True)),
    )


@pytest.fixture(autouse=True)
def _no_pdf_task(monkeypatch):
    monkeypatch.setattr('apps.warehouse.views._enqueue_group_pdf_upload', lambda *a, **k: None)


@pytest.fixture
def world():
    w = build_world()
    for warehouse in (w.central, w.a):
        load(w, warehouse, w.helmet, 10)
        load(w, warehouse, w.cable, 10)
    return w


def exit_one(world, user, warehouse, item, quantity):
    return client_for(user).post(f'{BASE}movements/exit/', {
        'inventory': item.pk, 'quantity': str(quantity), 'warehouse': warehouse.pk,
        'destination_type': 'PROJECT', 'destination_detail': 'Frente de prueba',
    }, format='json')


def exit_batch(world, user, warehouse, *lines):
    return client_for(user).post(f'{BASE}movements/batch-exit/', {
        'warehouse': warehouse.pk, 'destination_type': 'PROJECT',
        'destination_detail': 'Frente de prueba',
        'items': [{'inventory': item.pk, 'quantity': str(q)} for item, q in lines],
    }, format='json')


STORES = [('central', 'central_keeper'), ('a', 'keeper_a')]


@pytest.mark.parametrize('store, keeper', STORES)
class TestExitEndpoints:
    def test_single_exit_takes_the_available_and_not_one_more(self, world, store, keeper):
        warehouse, user = getattr(world, store), getattr(world, keeper)
        hold(warehouse, world.helmet, loaned=3, unserviceable=1)
        before = written()
        response = exit_one(world, user, warehouse, world.helmet, 7)
        assert response.status_code == 400, response.content
        assert response.json()['detail'] == (
            'Stock insuficiente para TRF-001. Disponible: 6 (prestado: 3, inoperativo: 1), '
            'solicitado: 7'
        )
        assert written() == before and figures(warehouse, world.helmet) == (D(10), D(3), D(1))

        assert exit_one(world, user, warehouse, world.helmet, 6).status_code == 201
        assert figures(warehouse, world.helmet) == (D(4), D(3), D(1))

    def test_batch_with_one_line_over_writes_nothing_of_the_others(self, world, store, keeper):
        warehouse, user = getattr(world, store), getattr(world, keeper)
        hold(warehouse, world.cable, unserviceable='2.5')
        before = written()
        response = exit_batch(
            world, user, warehouse, (world.helmet, 1), (world.cable, '4'), (world.cable, '3.501'),
        )
        assert response.status_code == 400, response.content
        assert 'Disponible: 7.5 (inoperativo: 2.5), solicitado: 7.501' in response.json()['detail']
        assert written() == before and figures(warehouse, world.helmet) == (D(10), D(0), D(0))

        response = exit_batch(
            world, user, warehouse, (world.helmet, 1), (world.cable, '4'), (world.cable, '3.5'),
        )
        assert response.status_code == 201, response.content
        assert figures(warehouse, world.cable) == (D('2.5'), D(0), D('2.5'))

    def test_with_nothing_held_the_whole_stock_leaves(self, world, store, keeper):
        warehouse, user = getattr(world, store), getattr(world, keeper)
        assert exit_one(world, user, warehouse, world.helmet, 11).json()['detail'] == (
            'Stock insuficiente para TRF-001. Disponible: 10, solicitado: 11'
        )
        assert exit_one(world, user, warehouse, world.helmet, 10).status_code == 201


# ---------------------------------------------------------------------------
# What is held in one warehouse says nothing about another
# ---------------------------------------------------------------------------

def test_what_is_held_in_one_warehouse_does_not_limit_another(world):
    hold_everything(world.a, world.helmet)
    response = exit_one(world, world.central_keeper, world.central, world.helmet, 10)
    assert response.status_code == 201, response.content


# ---------------------------------------------------------------------------
# RQ: deliveries that travel to the project warehouse, ADMINISTRATIVE dispatch
# ---------------------------------------------------------------------------

def in_stock(rq, item, quantity):
    rq.status = RQStatusChoices.IN_STOCK
    rq.save(update_fields=['status'])
    return make_line(rq, 1, quantity=quantity, inventory_item=item, confirmed=True)


def deliver(world, rq, *lines):
    return client_for(world.central_keeper).post(
        f'{BASE}pending-requests/{rq.pk}/deliver/',
        {'lines': [{'request_item_id': line.pk, 'quantity': str(q)} for line, q in lines]},
        format='json',
    )


def dispatch(world, rq, **extra):
    return client_for(world.central_keeper).post(
        f'/api/v1/requests/{rq.pk}/action/',
        {'action': 'DISPATCHED', 'acting_role': 'CENTRAL_WAREHOUSE', **extra}, format='json',
    )


@pytest.fixture
def to_site(world, ops_rq, project):  # noqa: F811
    """The project of the OPERATIONS request has its warehouse with the switch on."""
    from apps.warehouse.services.scope import resolve_legacy_warehouse

    store = resolve_legacy_warehouse('SITE', project)
    store.receives_request_deliveries = True
    store.save(update_fields=['receives_request_deliveries'])
    return store


class TestDeliveryToTheProjectWarehouse:
    def test_delivery_takes_only_the_available_of_the_central(self, world, ops_rq, to_site):  # noqa: F811
        line = in_stock(ops_rq, world.helmet, 10)
        hold(world.central, world.helmet, loaned=4)
        before = written()
        response = deliver(world, ops_rq, (line, 7))
        assert response.status_code == 409, response.content
        assert written() == before and figures(world.central, world.helmet) == (D(10), D(4), D(0))

        assert deliver(world, ops_rq, (line, 6)).status_code == 201
        assert WarehouseTransfer.objects.get().destination == to_site
        assert figures(world.central, world.helmet) == (D(4), D(4), D(0))

    def test_automatic_dispatch_travels_with_only_the_available(self, world, ops_rq, to_site):  # noqa: F811
        in_stock(ops_rq, world.helmet, 10)
        hold(world.central, world.helmet, loaned=1, unserviceable=2)
        response = dispatch(world, ops_rq)
        assert response.status_code == 200, response.content
        sent = WarehouseTransfer.objects.get().items.get()
        assert sent.quantity_sent == 7
        assert figures(world.central, world.helmet) == (D(3), D(1), D(2))

    def test_dispatch_with_everything_lent_moves_on_without_transfer_nor_guide(
        self, world, ops_rq, to_site,  # noqa: F811
    ):
        in_stock(ops_rq, world.helmet, 5)
        hold_everything(world.central, world.helmet)
        before = written()
        assert dispatch(world, ops_rq).status_code == 200
        ops_rq.refresh_from_db()
        assert ops_rq.status == RQStatusChoices.DISPATCHED_TO_SITE
        assert written() == before
        assert ActivityLog.objects.filter(request=ops_rq, action='STOCK_DISCREPANCY').exists()


def test_two_lines_of_one_item_cannot_add_up_past_the_available(world, ops_rq):  # noqa: F811
    first = in_stock(ops_rq, world.helmet, 5)
    second = make_line(ops_rq, 2, quantity=5, inventory_item=world.helmet, confirmed=True)
    hold(world.central, world.helmet, loaned=4)
    before = written()
    response = deliver(world, ops_rq, (first, 4), (second, 3))
    assert response.status_code == 409, response.content
    assert written() == before and figures(world.central, world.helmet) == (D(10), D(4), D(0))
    assert deliver(world, ops_rq, (first, 4), (second, 2)).status_code == 201


@pytest.mark.parametrize('loaned, sent', [(0, 8), (5, 5), (10, 0)])
def test_administrative_dispatch_delivers_only_the_available(world, adm_rq, loaned, sent):  # noqa: F811
    in_stock(adm_rq, world.helmet, 8)
    hold(world.central, world.helmet, loaned=loaned)
    response = dispatch(world, adm_rq)
    assert response.status_code == 200, response.content
    adm_rq.refresh_from_db()
    assert adm_rq.status == RQStatusChoices.DELIVERED        # the flow never blocks
    assert figures(world.central, world.helmet) == (D(10 - sent), D(loaned), D(0))
    assert ActivityLog.objects.filter(
        request=adm_rq, action='STOCK_DISCREPANCY').exists() is (sent < 8)


# ---------------------------------------------------------------------------
# The check constraint never reaches the user as a 500
# ---------------------------------------------------------------------------

class TestNoWriteEndpointBreaksWithEverythingHeld:
    """The test client re-raises unhandled exceptions: an IntegrityError fails these tests."""

    @pytest.fixture
    def held(self, world):
        for warehouse in (world.central, world.a):
            hold_everything(warehouse, world.helmet)
        return world

    def untouched(self, world):
        return all(
            figures(w, world.helmet) == (D(10), D(10), D(0)) for w in (world.central, world.a)
        )

    @pytest.mark.parametrize('store, keeper', STORES)
    @pytest.mark.parametrize('call', ['exit', 'batch', 'epp', 'transfer'])
    def test_everything_that_takes_stock_is_refused_cleanly(self, held, store, keeper, call):
        w = held
        warehouse, user = getattr(w, store), getattr(w, keeper)
        destination = w.b if store == 'a' else w.a
        before = written()
        if call == 'exit':
            response = exit_one(w, user, warehouse, w.helmet, 1)
        elif call == 'batch':
            response = exit_batch(w, user, warehouse, (w.cable, 1), (w.helmet, 1))
        elif call == 'epp':
            response = client_for(user).post(f'{BASE}movements/epp-delivery/', {
                'warehouse': warehouse.pk, 'movement_date': '2026-10-16',
                'recipient': {'name': 'Persona de Prueba'},
                'items': [{'inventory': w.helmet.pk, 'quantity': '1'}],
            }, format='json')
        else:
            response = client_for(user).post(
                URL, payload(warehouse, destination, (w.helmet, 1)), format='json',
            )
        assert response.status_code in (400, 409), response.content
        assert 'prestado: 10' in response.content.decode()
        assert written() == before and self.untouched(w)

    def test_request_delivery(self, held, ops_rq):  # noqa: F811
        line = in_stock(ops_rq, held.helmet, 1)
        before = written()
        assert deliver(held, ops_rq, (line, 1)).status_code == 409
        assert written() == before and self.untouched(held)

    def test_writes_that_add_units_or_do_not_move_stock(self, held):
        w = held
        entry = client_for(w.chief).post(f'{BASE}movements/entry/', {
            'inventory': w.helmet.pk, 'quantity': '2', 'warehouse': w.central.pk,
            'source_type': 'PURCHASE',
        }, format='json')
        assert entry.status_code == 201, entry.content
        location = client_for(w.keeper_a).post(
            f'{BASE}inventory/{w.helmet.pk}/set-location/',
            {'warehouse': w.a.pk, 'location': 'Estante 1'}, format='json',
        )
        assert location.status_code == 200, location.content
        patched = client_for(w.chief).patch(
            f'{BASE}inventory/{w.helmet.pk}/', {'min_stock': '3'}, format='json',
        )
        assert patched.status_code == 200, patched.content
        deleted = client_for(w.chief).delete(f'{BASE}inventory/{w.helmet.pk}/')
        assert deleted.status_code < 500 and deleted.status_code >= 400, deleted.content
        off = client_for(w.chief).patch(
            f'{BASE}warehouses/{w.a.pk}/', {'is_active': False}, format='json',
        )
        assert off.status_code in (400, 409), off.content
        assert figures(w.central, w.helmet) == (D(12), D(10), D(0))
        assert figures(w.a, w.helmet) == (D(10), D(10), D(0))

    @pytest.mark.parametrize('ending', ['cancel', 'receive', 'settle'])
    def test_transfer_endings_with_the_rows_held_at_both_ends(self, world, ending):
        """Units coming back or arriving never trip the constraint."""
        sent = client_for(world.central_keeper).post(
            URL, payload(world.central, world.a, (world.helmet, 4)), format='json',
        )
        assert sent.status_code == 201, sent.content
        transfer = WarehouseTransfer.objects.get()
        hold_everything(world.central, world.helmet)
        hold_everything(world.a, world.helmet)
        url = f'{URL}{transfer.pk}/'
        if ending == 'cancel':
            response = client_for(world.central_keeper).post(
                f'{url}cancel/', {'reason': 'Error'}, format='json')
        else:
            response = client_for(world.keeper_a).post(f'{url}receive/', {
                'note': 'Faltó uno',
                'items': [{'inventory': world.helmet.pk,
                           'quantity_received': '4' if ending == 'receive' else '3'}],
            }, format='json')
            if ending == 'settle':
                assert response.status_code == 200, response.content
                response = client_for(world.supervisor).post(
                    f'{url}resolve-difference/',
                    {'action': 'RETURN_TO_ORIGIN', 'note': 'Volvió'}, format='json')
        assert response.status_code == 200, response.content
        central = {'cancel': 10, 'receive': 6, 'settle': 7}[ending]
        assert row(world.central, world.helmet).quantity == central
        assert row(world.central, world.helmet).loaned_quantity == 6

    def test_reversal_of_a_delivery(self, world, ops_rq):  # noqa: F811
        line = in_stock(ops_rq, world.helmet, 4)
        assert deliver(world, ops_rq, (line, 4)).status_code == 201
        hold_everything(world.central, world.helmet)
        dispatch_id = WarehouseDispatch.objects.get().pk
        response = client_for(world.central_keeper).post(
            f'{BASE}pending-requests/{ops_rq.pk}/deliveries/{dispatch_id}/reverse/',
            {'reason': 'Mal registrada'}, format='json')
        assert response.status_code in (200, 201), response.content
        assert figures(world.central, world.helmet) == (D(10), D(6), D(0))


# ---------------------------------------------------------------------------
# Scope of the new figures
# ---------------------------------------------------------------------------

class TestScopeOfTheNewFigures:
    @pytest.fixture
    def held(self, world):
        load(world, world.b, world.helmet, 10)
        hold(world.central, world.helmet, loaned=1)
        hold(world.a, world.helmet, loaned=2, unserviceable=1)
        hold(world.b, world.helmet, unserviceable=4)
        return world

    def get(self, user, item, **params):
        return client_for(user).get(f'{BASE}inventory/{item.pk}/', params)

    @pytest.mark.parametrize('user, store, expected', [
        ('central_keeper', 'central', ('10.000', '1.000', '0.000', '9.000')),
        ('keeper_a', 'a', ('10.000', '2.000', '1.000', '7.000')),
        ('keeper_b', 'b', ('10.000', '0.000', '4.000', '6.000')),
    ])
    def test_a_keeper_sees_only_his_warehouse(self, held, user, store, expected):
        data = self.get(getattr(held, user), held.helmet).json()
        assert (data['scope_stock'], data['loaned_stock'], data['unserviceable_stock'],
                data['available_stock']) == expected
        (stock,) = data['stocks']
        assert stock['available_quantity'] == expected[3]

    @pytest.mark.parametrize('user, foreign', [('central_keeper', 'a'), ('keeper_a', 'central'),
                                               ('keeper_a', 'b')])
    def test_asking_for_a_foreign_warehouse_is_refused(self, held, user, foreign):
        response = self.get(
            getattr(held, user), held.helmet, warehouse=getattr(held, foreign).pk,
        )
        assert response.status_code in (403, 404), response.content
        assert 'available_stock' not in response.content.decode()

    @pytest.mark.parametrize('user', ['chief', 'supervisor', 'coordinator'])
    def test_logistics_all_adds_every_warehouse(self, held, user):
        data = self.get(getattr(held, user), held.helmet).json()
        assert (data['scope_stock'], data['loaned_stock'], data['unserviceable_stock'],
                data['available_stock']) == ('30.000', '3.000', '5.000', '22.000')
        assert len(data['stocks']) == 3

    def test_list_carries_the_same_figures_as_the_detail(self, held):
        rows = client_for(held.keeper_a).get(f'{BASE}inventory/', {'search': 'TRF-001'}).json()
        assert rows['results'][0]['available_stock'] == '7.000'

    def test_stock_filter_follows_the_scope(self, world):
        hold_everything(world.a, world.helmet)

        def listed(user):
            data = client_for(user).get(f'{BASE}inventory/', {'has_stock': 'true'}).json()
            return world.helmet.product_code in [r['product_code'] for r in data['results']]

        assert listed(world.keeper_a) is False
        assert listed(world.central_keeper) is True
        assert listed(world.chief) is True

    @pytest.mark.parametrize('project, expected', [('project_a', 7), ('project_b', 6)])
    def test_check_stock_of_the_site_is_the_available(self, held, project, expected):
        data = client_for(held.chief).get(f'{BASE}inventory/check-stock/', {
            'descriptions': 'CASCO', 'project_id': getattr(held, project).pk,
        }).json()[0]
        assert (data['stock_central'], data['stock_obra']) == (9, expected)

    def test_anonymous_gets_401(self, held, api_client):
        assert api_client.get(f'{BASE}inventory/{held.helmet.pk}/').status_code == 401
