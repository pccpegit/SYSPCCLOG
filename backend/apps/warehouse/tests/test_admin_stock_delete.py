"""
SYSPCC-052: no delete path of the admin removes a stock row that holds something, not even while
the loan is being registered. All names are invented.
"""
import threading

import pytest
from django.contrib import admin as django_admin
from django.db import connection, connections, transaction
from django.forms import inlineformset_factory

from apps.warehouse.admin import InventoryStockForm, InventoryStockFormSet
from apps.warehouse.models import Inventory, InventoryStock

from .tool_loan_world import D, lend, loan_world

pytestmark = pytest.mark.django_db

ADMIN = '/mgmt-panel/warehouse/'
BUSY = 'Hay un movimiento de este ítem en curso. Vuelva a intentarlo en unos segundos.'
HELD = 'No se puede borrar el stock de'


@pytest.fixture
def world():
    return loan_world()


@pytest.fixture
def admin(client, superuser):
    client.force_login(superuser)
    return client


@pytest.fixture
def lone(world):
    """An item without movements: nothing but its stock row protects it."""
    item = Inventory.objects.create(product_code='TL-DEL', description='BORRABLE', unit='UND')
    InventoryStock.objects.create(
        inventory=item, warehouse=world.central, warehouse_type='CENTRAL', quantity=3,
    )
    return item


def inline_data(item, delete_pk):
    rows = list(InventoryStock.objects.filter(inventory=item).order_by('pk'))
    data = {
        'product_code': item.product_code, 'description': item.description, 'unit': item.unit,
        'category': '', 'item_type': item.item_type, 'brand': '', 'model_name': '',
        'serial_number': '', 'location': '', 'min_stock': '0', 'order_number': '',
        'purchase_order_ref': '', 'packing_list': '', 'size': '', 'floor': '', 'observation': '',
        'project': '', 'stocks-TOTAL_FORMS': str(len(rows)), 'stocks-INITIAL_FORMS': str(len(rows)),
        'stocks-MIN_NUM_FORMS': '0', 'stocks-MAX_NUM_FORMS': '1000',
    }
    for index, row in enumerate(rows):
        prefix = f'stocks-{index}-'
        data.update({
            f'{prefix}inventory': str(item.pk), f'{prefix}id': str(row.pk),
            f'{prefix}warehouse_type': row.warehouse_type, f'{prefix}quantity': str(row.quantity),
            f'{prefix}project': str(row.project_id or ''), f'{prefix}site_location': '',
        })
        if row.pk == delete_pk:
            data[f'{prefix}DELETE'] = 'on'
    return data


def delete_by(admin, how, item):
    row = item.stocks.get()
    if how == 'row':
        return admin.post(f'{ADMIN}inventorystock/{row.pk}/delete/', {'post': 'yes'})
    if how == 'action':
        return admin.post(f'{ADMIN}inventorystock/', {
            'action': 'delete_selected', '_selected_action': [row.pk], 'post': 'yes',
        }, follow=True)
    if how == 'item':
        return admin.post(f'{ADMIN}inventory/{item.pk}/delete/', {'post': 'yes'})
    if how == 'item_action':
        return admin.post(f'{ADMIN}inventory/', {
            'action': 'delete_selected', '_selected_action': [item.pk], 'post': 'yes',
        }, follow=True)
    return admin.post(f'{ADMIN}inventory/{item.pk}/change/', inline_data(item, row.pk))


HOWS = ['row', 'action', 'item', 'item_action', 'inline']


@pytest.mark.parametrize('how', HOWS)
def test_with_nothing_held_it_is_deleted(admin, lone, how):
    delete_by(admin, how, lone)
    assert not InventoryStock.objects.filter(inventory=lone).exists()


@pytest.mark.skipif(connection.vendor != 'postgresql', reason='SQLite has no row locks.')
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('how', HOWS)
def test_refused_while_a_loan_is_being_registered(admin, lone, how):
    row_pk = lone.stocks.get().pk
    held, release = threading.Event(), threading.Event()

    def lender():
        with transaction.atomic():
            row = InventoryStock.objects.select_for_update().get(pk=row_pk)
            row.loaned_quantity = D(2)
            row.save(update_fields=['loaned_quantity'])
            held.set()
            release.wait(timeout=20)
        connections.close_all()

    thread = threading.Thread(target=lender)
    thread.start()
    try:
        assert held.wait(timeout=10)
        response = delete_by(admin, how, lone)
        assert BUSY in response.content.decode()
    finally:
        release.set()
        thread.join()
    assert InventoryStock.objects.get(pk=row_pk).loaned_quantity == D(2)


def test_inline_delete_sees_what_was_lent_after_the_form_was_opened(world, lone):
    form_set = inlineformset_factory(
        Inventory, InventoryStock, form=InventoryStockForm, formset=InventoryStockFormSet,
        extra=0, fields=InventoryStockForm._meta.fields,
    )
    row = lone.stocks.get()
    submitted = form_set(inline_data(lone, row.pk), instance=lone, prefix='stocks')
    assert submitted.forms[0].instance.loaned_quantity == 0          # loaded before the loan
    lend(world, (lone, 1))
    assert not submitted.is_valid()
    assert any(HELD in error for error in submitted.non_form_errors())


@pytest.mark.parametrize('model, how', [
    (InventoryStock, 'delete_model'), (InventoryStock, 'delete_queryset'),
    (Inventory, 'delete_model'), (Inventory, 'delete_queryset'),
])
def test_a_loan_registered_after_the_confirmation_wins(world, lone, rf, monkeypatch, model, how):
    stale = lone if model is Inventory else lone.stocks.get()
    lend(world, (lone, 1))
    model_admin = django_admin.site._registry[model]
    shown = []
    monkeypatch.setattr(model_admin, 'message_user', lambda request, text, **kwargs: shown.append(text))
    target = stale if how == 'delete_model' else model.objects.filter(pk=stale.pk)
    getattr(model_admin, how)(rf.post('/'), target)
    assert lone.stocks.get().loaned_quantity == D(1)
    assert len(shown) == 1 and shown[0].startswith(HELD)


def test_the_loan_records_read_in_spanish_without_a_query_per_row(
    admin, world, django_assert_max_num_queries,
):
    from apps.warehouse.models import ToolOutOfService, ToolReturn

    from .tool_loan_world import give_back

    def lend_and_break():
        loan = lend(world, (world.grinder, 2)).loans[0]
        give_back(world, (loan, 1, 'DAMAGED', 'roto'))
        return loan

    loan = lend_and_break()
    event, record = ToolReturn.objects.get(), ToolOutOfService.objects.get()
    assert str(loan) == f'{loan.worker_name}: TL-001 × 2'
    assert str(event) == f'Devolución {event.pk}: 1 (Dañado)'
    assert str(record) == 'TL-001 × 1 (Dañado)'

    def queries(name):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as captured:
            assert admin.get(f'{ADMIN}{name}/').status_code == 200
        return len(captured)

    names = ('toolloan', 'toolreturn', 'tooloutofservice')
    before = [queries(name) for name in names]
    for _ in range(3):
        lend_and_break()
    assert [queries(name) for name in names] == before
