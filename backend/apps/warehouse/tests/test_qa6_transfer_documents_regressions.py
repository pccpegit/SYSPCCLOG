"""
SYSPCC-047 · QA: the guide and the Excel files with transfers, and nothing that existed before
changed (floor transfer, plain entries/exits, guide numbering, Excel import, RQ delivery).
"""
import io
from decimal import Decimal
from unittest import mock

import openpyxl
import pytest
from django.utils import timezone

from apps.rq.tests.catalog_fixtures import ops_rq  # noqa: F401 (fixture)
from apps.warehouse.models import Inventory, MovementGroup, WarehouseTransfer

from .qa6_support import (
    BASE, URL, act, client_for, create, load, pdf_text, qa_world, reception, sheet_dicts,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db):
    w = qa_world()
    load(w, w.central, w.helmet, 50)
    load(w, w.central, w.cable, '1500.125')
    return w


def sent(world, *lines, user=None, origin=None, destination=None, **extra):
    response = create(
        world, user or world.chief, origin or world.central, destination or world.a,
        *(lines or [(world.helmet, 10)]), **extra,
    )
    assert response.status_code == 201, response.json()
    return response.json()


def guide(user, transfer):
    return pdf_text(client_for(user).get(f'{URL}{transfer["id"]}/guide-pdf/'))


class TestGuide:
    def test_quantities_read_as_they_are(self, world):
        transfer = sent(world, (world.helmet, 10), (world.cable, '1500.125'))
        text = guide(world.keeper_a, transfer)
        assert '1500.125' in text and '10.000' not in text and '1,500' not in text and 'E+' not in text
        for expected in (
            world.central.name, 'Proyecto Alfa', transfer['guide_number'], transfer['transfer_number'],
            'Entregado por', 'Transportado por', 'Recibido por', 'no reemplaza la guía de remisión',
        ):
            assert expected in text, expected

    def test_a_round_number_is_not_written_in_scientific_notation(self, world):
        load(world, world.central, world.helmet, 1000)
        transfer = sent(world, (world.helmet, 1000))
        text = guide(world.chief, transfer)
        assert '1000' in text and '1E+3' not in text

    def test_hostile_text_prints_as_text(self, world):
        item = Inventory.objects.create(product_code='<b>', description='A <font size=80> & <br/>', unit='UND')
        load(world, world.central, item, 2)
        transfer = sent(world, (item, 1), notes='</para><img src=/etc/passwd>\nsegunda línea ' + 'x' * 1900)
        text = guide(world.chief, transfer)
        assert '<font size=80>' in text and '</para>' in text

    def test_a_received_transfer_still_prints_what_was_sent(self, world):
        transfer = sent(world, (world.helmet, 10))
        act(world.keeper_a, transfer['id'], 'receive', reception((world.helmet, 3), note='x'))
        text = guide(world.central_keeper, transfer)
        assert 'Cantidad enviada' in text and '10' in text and 'ANULADO' not in text


def test_reception_cancellation_and_return_vouchers_name_the_transfer(world):
    short = sent(world, (world.helmet, 5))
    act(world.keeper_a, short['id'], 'receive', reception((world.helmet, 2), note='x'))
    act(world.supervisor, short['id'], 'resolve-difference', {'action': 'RETURN_TO_ORIGIN', 'note': 'x'})
    cancelled = sent(world, (world.helmet, 4))
    act(world.chief, cancelled['id'], 'cancel', {'reason': 'x'})
    first = WarehouseTransfer.objects.get(pk=short['id'])
    second = WarehouseTransfer.objects.get(pk=cancelled['id'])

    client = client_for(world.chief)
    for group, transfer, label, other in (
        (first.in_group, first, 'Traslado recibido', 'Almacén de origen'),
        (first.return_group, first, 'Devolución de traslado', 'No llegó a'),
        (second.cancel_group, second, 'Traslado anulado', 'Iba a'),
    ):
        line = group.movements.get()
        for url in (f'{BASE}movements/groups/{group.pk}/pdf/', f'{BASE}movements/{line.pk}/pdf/'):
            text = pdf_text(client.get(url))
            for expected in (label, transfer.transfer_number, other):
                assert expected in text, (url, expected)
            assert 'GUÍA DE TRASLADO' not in text


class TestExports:
    PAYLOADS = ('=HYPERLINK("http://x","y")', '+1+1', '-2+3', '@SUM(A1)')

    def build(self, world):
        item = Inventory.objects.create(product_code='=1+1', description='@SUM(A1)', unit='UND')
        load(world, world.central, item, 20)
        different = sent(world, (item, 5), notes=self.PAYLOADS[0])
        response = act(world.keeper_a, different['id'], 'receive', {
            'items': [{'inventory': item.pk, 'quantity_received': '2', 'line_note': self.PAYLOADS[1]}],
            'note': self.PAYLOADS[2],
        })
        assert response.status_code == 200, response.json()
        response = act(world.supervisor, different['id'], 'resolve-difference',
                       {'action': 'RETURN_TO_ORIGIN', 'note': self.PAYLOADS[3]})
        assert response.status_code == 200, response.json()
        cancelled = sent(world, (item, 1))
        act(world.chief, cancelled['id'], 'cancel', {'reason': self.PAYLOADS[0]})

    def test_no_export_ever_contains_a_formula(self, world):
        self.build(world)
        client = client_for(world.chief)
        for url in (
            f'{URL}export/', f'{BASE}movements/export/', f'{BASE}movements/export/?layout=excel_pcc',
            f'{BASE}movements/export/?transfers=true',
            f'{BASE}inventory/movement-summary/export/?include_movements=true',
        ):
            response = client.get(url)
            assert response.status_code == 200, url
            book = openpyxl.load_workbook(io.BytesIO(response.content))
            formulas = [c.value for ws in book for row in ws.iter_rows() for c in row if c.data_type == 'f']
            assert formulas == [], (url, formulas)

    def test_history_export_is_empty_but_well_formed_without_transfers(self, world):
        response = client_for(world.chief).get(f'{URL}export/')
        book = openpyxl.load_workbook(io.BytesIO(response.content))
        assert book.active.max_row == 1 and book.active['A1'].value == 'N° de traslado'

    def test_history_export_follows_date_and_order(self, world):
        first, second = sent(world, (world.helmet, 1)), sent(world, (world.helmet, 2))
        client = client_for(world.chief)
        numbers = lambda query: [r['N° de traslado'] for r in sheet_dicts(client.get(f'{URL}export/?{query}'))]  # noqa: E731
        assert numbers('ordering=created_at') == [first['transfer_number'], second['transfer_number']]
        assert numbers('') == [second['transfer_number'], first['transfer_number']]
        assert numbers('date_to=2000-01-01') == []
        assert client.get(f'{URL}export/?date_from=no').status_code == 400


# ---------------------------------------------------------------------------
# What already existed
# ---------------------------------------------------------------------------

def post(user, path, body, status=201):
    response = client_for(user).post(f'{BASE}{path}', body, format='json')
    assert response.status_code == status, (path, response.status_code, response.json())
    return response.json()


def test_the_floor_transfer_of_the_central_is_unchanged(world):
    line = {'inventory': world.helmet.pk, 'quantity': '1'}
    out = post(world.central_keeper, 'movements/batch-exit/', {
        'warehouse': world.central.pk, 'destination_type': 'TRANSFER_OUT',
        'destination_detail': 'Piso 2', 'items': [line],
    })
    back = post(world.central_keeper, 'movements/batch-entry/', {
        'warehouse': world.central.pk, 'source_type': 'TRANSFER_IN', 'items': [line],
    })
    assert not out['movement_type_display'].startswith('Traslado')
    assert out['transfer'] is None and back['transfer'] is None
    assert not back['movement_type_display'].startswith('Traslado')
    client = client_for(world.central_keeper)
    assert client.get(f'{BASE}movements/?transfers=true').json()['count'] == 0
    assert client.get(f'{URL}').json()['count'] == 0
    assert not WarehouseTransfer.objects.exists()


def test_plain_vouchers_keep_their_pdf_and_labels(world):
    group = post(world.chief, 'movements/batch-exit/', {
        'warehouse': world.central.pk, 'destination_type': 'PROJECT', 'destination_detail': 'Frente 1',
        'items': [{'inventory': world.helmet.pk, 'quantity': '2'}],
    })
    client = client_for(world.chief)
    text = pdf_text(client.get(f'{BASE}movements/groups/{group["id"]}/pdf/'))
    assert 'GUÍA DE TRASLADO' not in text and 'Frente 1' in text
    voucher = client.get(f'{BASE}movements/groups/{group["id"]}/voucher/').json()
    assert voucher['transfer'] is None and voucher['movements'][0]['transfer'] is None


def test_guide_numbers_are_one_series_with_exits_transfers_and_failures(world):
    def exit_(quantity, detail, status=201):
        return post(world.chief, 'movements/batch-exit/', {
            'warehouse': world.central.pk, 'destination_type': 'PROJECT', 'destination_detail': detail,
            'items': [{'inventory': world.helmet.pk, 'quantity': quantity}],
        }, status)

    numbers = [exit_('1', 'a')['internal_guide_number'], sent(world)['guide_number']]
    exit_('999', 'b', status=400)
    assert create(world, world.chief, world.central, world.a, (world.helmet, 999)).status_code == 409
    assert create(world, world.chief, world.central, world.central, (world.helmet, 1)).status_code == 400
    second = sent(world, (world.helmet, 3))
    numbers.append(second['guide_number'])
    act(world.chief, second['id'], 'cancel', {'reason': 'x'})          # a cancelled guide keeps its number
    third = sent(world, (world.helmet, 4))
    act(world.keeper_a, third['id'], 'receive', reception((world.helmet, 4)))
    numbers += [third['guide_number'], exit_('1', 'c')['internal_guide_number']]

    year = timezone.localdate().year
    assert numbers == [f'GR-{year}-{n:06d}' for n in range(1, 6)]
    assert not MovementGroup.objects.filter(movement_type='ENTRY', internal_guide_number__isnull=False).exists()


def test_reimporting_the_workbook_after_transfers_changes_nothing(world):
    from apps.warehouse.services.imports.errors import ImportConflict

    from .import_workbooks import standard_workbook
    from .test_import_confirm import confirm, preview

    book = standard_workbook()      # the same bytes both times: openpyxl stamps the current second
    confirm(preview(book, world.central_keeper), world.central_keeper)
    item = Inventory.objects.exclude(pk__in=[world.helmet.pk, world.cable.pk]).filter(
        stocks__warehouse=world.central, stocks__quantity__gte=1,
    ).first()
    assert item is not None
    transfer = sent(world, (item, 1))
    act(world.keeper_a, transfer['id'], 'receive', reception((item, 0), note='x'))

    def total():
        return sorted(item.stocks.values_list('warehouse_id', 'quantity'))

    before = total()
    with pytest.raises(ImportConflict):            # the same book is refused, transfers or not
        preview(book, world.central_keeper)
    assert total() == before


def test_emptying_a_site_with_transfers_allows_deactivating_it(world):
    load(world, world.b, world.helmet, 3)
    transfer = sent(world, (world.helmet, 3), origin=world.b, destination=world.central, user=world.keeper_b)
    act(world.central_keeper, transfer['id'], 'receive', reception((world.helmet, 3)))
    response = client_for(world.chief).patch(f'{BASE}warehouses/{world.b.pk}/', {'is_active': False}, format='json')
    assert response.status_code == 200, response.json()
    # Its history is still readable, and nothing new can go there or leave from there.
    client = client_for(world.keeper_b)
    assert client.get(f'{URL}{transfer["id"]}/').status_code == 200
    assert client.get(f'{URL}{transfer["id"]}/guide-pdf/').status_code == 200
    refused = create(world, world.chief, world.central, world.b, (world.helmet, 1))
    assert (refused.status_code, refused.json()['code']) == (400, 'WAREHOUSE_INACTIVE')
    assert world.b.pk not in [w['id'] for w in client.get(f'{BASE}warehouses/destinations/').json()]


def test_an_rq_is_delivered_with_material_that_arrived_by_transfer(world, ops_rq, project):
    """Historical pool -> transfer to the Central -> availability -> delivery -> site reception."""
    from apps.core.enums import RoleChoices
    from apps.rq.tests.catalog_fixtures import make_item as make_rq_item
    from apps.warehouse.services.scope import resolve_legacy_warehouse

    from .conftest import make_user

    resolve_legacy_warehouse('SITE', project)
    site = make_user('e2e6_site', RoleChoices.SITE_WAREHOUSE, project=project)
    item = Inventory.objects.create(product_code='E2E6', description='CASCO', unit='EA')
    load(world, world.legacy, item, 4)
    transfer = sent(world, (item, 4), origin=world.legacy, destination=world.central)
    line = make_rq_item(ops_rq, 1, quantity=4, inventory_item=item, confirmed=True)
    ops_rq.status = 'QUALITY_APPROVED'
    ops_rq.save(update_fields=['status'])
    logistics = client_for(world.coordinator)

    def available():
        response = logistics.get(f'/api/v1/requests/{ops_rq.pk}/stock-availability/')
        return Decimal(response.json()['items'][0]['available_central'])

    assert available() == 0                                  # in transit: in no warehouse
    act(world.central_keeper, transfer['id'], 'receive', reception((item, 4)))
    assert available() == 4
    delivered = post(world.coordinator, f'pending-requests/{ops_rq.pk}/deliver/', {
        'lines': [{'request_item_id': line.pk, 'quantity': '4'}],
    })
    assert delivered['delivery']['dispatch_guide_number'].endswith('000002')
    ops_rq.refresh_from_db()
    if ops_rq.status == 'QUALITY_APPROVED':
        response = logistics.post(f'/api/v1/requests/{ops_rq.pk}/action/', {
            'action': 'DISPATCHED', 'acting_role': RoleChoices.LOGISTICS_COORDINATOR}, format='json')
        assert response.status_code == 200, response.json()
    response = client_for(site).post(f'/api/v1/requests/{ops_rq.pk}/action/', {
        'action': 'WAREHOUSE_RECORDS_UPDATED', 'acting_role': RoleChoices.SITE_WAREHOUSE}, format='json')
    assert response.status_code == 200, response.json()
    ops_rq.refresh_from_db()
    assert ops_rq.status == 'DELIVERED'
