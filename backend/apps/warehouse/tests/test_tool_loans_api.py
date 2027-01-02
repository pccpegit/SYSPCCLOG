"""SYSPCC-052: API of the tool loans. All names, DNI and badges are invented."""
import json
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.core.enums import RoleChoices
from apps.core.models import Personal
from apps.warehouse.models import (
    Inventory,
    InventoryStock,
    ToolLoan,
    ToolOutOfService,
    ToolReturn,
    Warehouse,
)
from apps.warehouse.services import movements, tool_loans
from apps.warehouse.throttling import WarehouseLoanThrottle

from .conftest import client_for, make_user
from .tool_loan_world import D, assert_invariants, figures, give_back, lend, loan_world, snapshot
from .transfer_world import BASE

pytestmark = pytest.mark.django_db

LOANS = f'{BASE}tool-loans/'
RETURN = f'{LOANS}return/'
WORKERS = f'{LOANS}workers/'
SUMMARY = f'{LOANS}summary/'
LOOKUP = f'{BASE}personal-lookup/'
SECRETS = ('90000001', '90000002', 'FK-7001')

KEEPERS = {'CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE'}
LOGISTICS = {'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'}


@pytest.fixture
def world():
    return loan_world()


def today():
    return tool_loans.today()


def body(world, *lines, **extra):
    data = {
        'warehouse': world.central.pk, 'personal': world.worker.pk, 'request_key': str(uuid.uuid4()),
        'items': [{'inventory_id': item.pk, 'quantity': str(q)} for item, q in lines],
        **extra,
    }
    return {key: value for key, value in data.items() if value is not None}


def post(user, url, data):
    return client_for(user).post(url, data, format='json')


def create(world, *lines, user=None, **extra):
    return post(user or world.central_keeper, LOANS, body(world, *lines, **extra))


def return_body(*lines, **extra):
    return {
        'items': [
            {'loan_id': loan, 'quantity': str(q), 'condition': condition, 'note': note}
            for loan, q, condition, note in lines
        ],
        **extra,
    }


def assert_error(response, status, code):
    assert response.status_code == status, response.content
    data = response.json()
    assert (data['code'], data['status_code'], data['error']) == (code, status, True), data
    return data


def assert_field_error(response, field):
    assert response.status_code == 400, response.content
    assert field in response.json()['detail'], response.content


def assert_no_secrets(text):
    for secret in SECRETS:
        assert secret not in text, secret


# ---------------------------------------------------------------------------
# The endpoints
# ---------------------------------------------------------------------------

class TestEndpoints:
    def test_create_detail_and_list(self, world, app_logs):
        response = create(
            world, (world.grinder, 2), (world.drill, 1), kind='DAILY', request_key=str(uuid.uuid4()),
        )
        assert response.status_code == 201, response.content
        assert response['Cache-Control'] == 'no-store'
        data = response.json()
        assert set(data) == {'request_key', 'loans'}
        grinder, drill = data['loans']
        assert grinder == {
            'id': grinder['id'],
            'warehouse': {'id': world.central.pk, 'code': 'CENTRAL', 'name': world.central.name, 'kind': 'CENTRAL'},
            'inventory': {
                'id': world.grinder.pk, 'product_code': 'TL-001', 'description': 'AMOLADORA DE PRUEBA',
                'unit': 'UND', 'item_type': 'MATERIAL', 'serial_number': '',
            },
            'quantity': '2.000', 'closed_quantity': '0.000', 'pending_quantity': '2.000',
            'worker': {
                'personal_id': world.worker.pk, 'name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador',
                'key': f'p:{world.worker.pk}', 'is_active': True,
            },
            'kind': 'DAILY', 'kind_display': 'Diario', 'loan_date': today().isoformat(),
            'due_date': today().isoformat(), 'is_overdue': False, 'status': 'open', 'note': '',
            'closed_at': None, 'cancelled_at': None, 'cancel_reason': '',
            'registered_by': {'id': world.central_keeper.pk, 'full_name': 'T_Central Prueba'},
            'created_at': grinder['created_at'],
        }
        assert drill['inventory']['serial_number'] == 'ZZ-991'

        client = client_for(world.central_keeper)
        detail = client.get(f'{LOANS}{grinder["id"]}/')
        assert detail.status_code == 200 and detail.json() == {**grinder, 'returns': []}
        listing = client.get(LOANS).json()
        assert listing['count'] == 2 and [l['id'] for l in listing['results']] == [drill['id'], grinder['id']]
        assert_no_secrets(response.content.decode() + json.dumps(listing) + app_logs.dump())

    def test_the_worker_may_be_typed(self, world):
        response = create(
            world, (world.grinder, 1), personal=None, worker_name='  Perengano \n  de Prueba ',
            worker_position='Ayudante',
        )
        assert response.status_code == 201, response.content
        worker = response.json()['loans'][0]['worker']
        assert (worker['personal_id'], worker['name'], worker['is_active']) == (None, 'Perengano de Prueba', True)

    def test_return_in_parts(self, world, app_logs):
        loan = lend(world, (world.grinder, 5)).loans[0]
        response = post(world.central_keeper, RETURN, return_body(
            (loan.pk, 2, 'OK', ''), (loan.pk, 1, 'DAMAGED', 'Cable roto'),
            warehouse=world.central.pk,
        ))
        assert response.status_code == 200, response.content
        data = response.json()
        assert set(data) == {'returns', 'loans', 'out_of_service'}
        assert [(r['quantity'], r['condition'], r['condition_display'], r['loan_id']) for r in data['returns']] == [
            ('2.000', 'OK', 'Bien', loan.pk), ('1.000', 'DAMAGED', 'Dañado', loan.pk),
        ]
        assert data['loans'][0]['pending_quantity'] == '2.000' and data['loans'][0]['status'] == 'open'
        record = data['out_of_service'][0]
        assert (record['loan_id'], record['quantity'], record['reason'], record['note']) == (
            loan.pk, '1.000', 'DAMAGED', 'Cable roto',
        )
        assert record['inventory']['id'] == world.grinder.pk
        assert figures(world.central, world.grinder) == (D(10), D(2), D(1))
        detail = client_for(world.central_keeper).get(f'{LOANS}{loan.pk}/').json()
        assert len(detail['returns']) == 2 and detail['returns'][0]['received_by']['id'] == world.central_keeper.pk
        assert_invariants()
        assert_no_secrets(response.content.decode() + app_logs.dump())

    def test_cancel(self, world):
        loan = lend(world, (world.grinder, 3)).loans[0]
        response = post(world.central_keeper, f'{LOANS}{loan.pk}/cancel/', {'reason': 'Error de registro'})
        assert response.status_code == 200, response.content
        data = response.json()
        assert (data['status'], data['cancel_reason'], data['pending_quantity'], data['returns']) == (
            'cancelled', 'Error de registro', '0.000', [],
        )
        assert figures(world.central, world.grinder) == (D(10), D(0), D(0))

    def test_workers_and_summary(self, world):
        loan = lend(world, (world.grinder, 2), loan_date=today() - timedelta(days=3),
                    due_date=today() - timedelta(days=1)).loans[0]
        lend(world, (world.drill, 1))
        lend(world, (world.grinder, 1), worker_name='Perengano de Prueba')
        give_back(world, (loan, 1, 'LOST', 'No aparece'))
        client = client_for(world.central_keeper)
        data = client.get(WORKERS).json()
        assert data['count'] == 2
        assert data['results'][1] == {
            'worker': {
                'personal_id': world.worker.pk, 'name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador',
                'key': f'p:{world.worker.pk}', 'is_active': True,
            },
            'open_loans': 2, 'overdue_loans': 1,
            'oldest_loan_date': (today() - timedelta(days=3)).isoformat(),
        }
        assert client.get(WORKERS, {'search': 'peren'}).json()['count'] == 1
        assert client.get(WORKERS, {'page_size': 1}).json()['next']
        assert client.get(SUMMARY).json() == {
            'open': 3, 'overdue': 1, 'lent_today': 2, 'returned_today': 1, 'out_of_service_open': 1,
        }

    def test_list_filters_and_pagination(self, world):
        late = lend(world, (world.grinder, 1), loan_date=today() - timedelta(days=2),
                    due_date=today() - timedelta(days=1)).loans[0]
        drill = lend(world, (world.drill, 1), kind='FIELD').loans[0]
        other = lend(world, (world.grinder, 2), worker_name='Perengano de Prueba').loans[0]
        done = lend(world, (world.grinder, 1)).loans[0]
        give_back(world, (done, 1))
        client = client_for(world.central_keeper)

        def ids(**params):
            response = client.get(LOANS, params)
            assert response.status_code == 200, response.content
            return [row['id'] for row in response.json()['results']]

        assert ids() == [done.pk, other.pk, drill.pk, late.pk]
        assert ids(status='open') == [other.pk, drill.pk, late.pk]
        assert ids(status='closed') == [done.pk]
        assert ids(status='overdue') == [late.pk]
        assert ids(kind='FIELD') == [drill.pk]
        assert ids(personal=world.worker.pk) == [done.pk, drill.pk, late.pk]
        assert ids(worker_key=other.worker_key) == [other.pk]
        assert ids(inventory=world.drill.pk) == [drill.pk]
        assert ids(date=today().isoformat()) == [done.pk, other.pk, drill.pk]
        assert ids(search='perengano') == [other.pk]
        assert ids(search='zz-991') == [drill.pk]
        assert ids(page_size=2, page=2) == [drill.pk, late.pk]
        assert client.get(LOANS, {'page': 9}).status_code == 404

    @pytest.mark.parametrize('params, field', [
        ({'status': 'zzz'}, 'status'), ({'kind': 'x'}, 'kind'), ({'personal': '-1'}, 'personal'),
        ({'inventory': '9' * 40}, 'inventory'), ({'date': '2026-13-40'}, 'date'),
    ])
    def test_a_bad_filter_is_a_400(self, world, params, field):
        assert_field_error(client_for(world.chief).get(LOANS, params), field)

    @pytest.mark.parametrize('url', [LOANS, WORKERS, SUMMARY])
    def test_nul_in_the_query_is_a_400(self, world, url):
        assert client_for(world.chief).get(url, {'search': 'a\x00'}).status_code == 400


class TestListReturnsAndDateRange:
    """SYSPCC-053: ``with_returns`` and ``date_from`` / ``date_to`` of the list."""

    def _rows(self, user, **params):
        response = client_for(user).get(LOANS, params)
        assert response.status_code == 200, response.content
        return response.json()['results']

    def _ids(self, user, **params):
        return [row['id'] for row in self._rows(user, **params)]

    def test_returns_have_the_shape_of_the_detail(self, world):
        lent = lend(world, (world.grinder, 3)).loans[0]
        untouched = lend(world, (world.cable, 1)).loans[0]
        give_back(world, (lent, 1))
        give_back(world, (lent, 1, 'DAMAGED', 'Disco roto'))
        client = client_for(world.central_keeper)

        plain = self._rows(world.central_keeper)
        assert self._rows(world.central_keeper, with_returns='false') == plain
        assert all('returns' not in row for row in plain)

        full = {row['id']: row for row in self._rows(world.central_keeper, with_returns='true')}
        assert full[untouched.pk]['returns'] == []
        assert full[lent.pk] == client.get(f'{LOANS}{lent.pk}/').json()
        assert [r['condition'] for r in full[lent.pk]['returns']] == ['OK', 'DAMAGED']
        assert [{k: v for k, v in full[row['id']].items() if k != 'returns'} for row in plain] == plain
        assert_no_secrets(json.dumps(full, ensure_ascii=False))

    def test_the_queries_do_not_grow_with_the_loans(self, world):
        client = client_for(world.chief)

        def lend_and_return():
            loan = lend(world, (world.grinder, 2), worker_name='Perengano de Prueba').loans[0]
            give_back(world, (loan, 1))

        def measure():
            with CaptureQueriesContext(connection) as captured:
                response = client.get(LOANS, {'with_returns': 'true', 'page_size': 100})
            assert response.status_code == 200, response.content
            return len(captured)

        lend_and_return()
        one = measure()
        for number in range(4):
            loan = lend(world, (world.grinder, 2), worker_name=f'Obrero Prueba {number}').loans[0]
            give_back(world, (loan, 1))
            give_back(world, (loan, 1, 'LOST', 'No aparece'))
        assert measure() == one

    @pytest.mark.parametrize('value', ['1', 'TRUE', 'yes', 'si', ''])
    def test_another_value_of_with_returns_is_a_400(self, world, value):
        response = client_for(world.chief).get(LOANS, {'with_returns': value})
        assert_field_error(response, 'with_returns')
        assert response.json()['detail']['with_returns'] == ['Valor no válido. Use true o false.']

    def test_date_range(self, world):
        def ago(days):
            return today() - timedelta(days=days)

        def day(days):
            return ago(days).isoformat()

        old = lend(world, (world.grinder, 1), loan_date=ago(5)).loans[0]
        middle = lend(world, (world.grinder, 1), loan_date=ago(3),
                      worker_name='Perengano de Prueba').loans[0]
        new = lend(world, (world.grinder, 1)).loans[0]
        give_back(world, (old, 1))
        user = world.central_keeper

        assert self._ids(user, date_from=day(3)) == [new.pk, middle.pk]
        assert self._ids(user, date_to=day(3)) == [middle.pk, old.pk]
        assert self._ids(user, date_from=day(5), date_to=day(3)) == [middle.pk, old.pk]
        assert self._ids(user, date_from=day(3), date_to=day(3)) == [middle.pk]
        assert self._ids(user, date_from=day(2), date_to=day(1)) == []
        assert self._ids(user, date_from='', date_to='') == [new.pk, middle.pk, old.pk]
        assert self._ids(user, date_to=day(3), status='open') == [middle.pk]
        assert self._ids(user, date_to=day(3), status='closed') == [old.pk]
        assert self._ids(user, date_from=day(5), search='perengano') == [middle.pk]
        assert self._ids(user, date_from=day(2), search='perengano') == []
        rows = self._rows(user, date_to=day(5), with_returns='true')
        assert [(row['id'], len(row['returns'])) for row in rows] == [(old.pk, 1)]

    @pytest.mark.parametrize('field', ['date_from', 'date_to'])
    @pytest.mark.parametrize('value', ['ayer', '2026-02-30', '20260101', '2026-W01-1', '01/01/2026'])
    def test_a_bad_date_is_a_400(self, world, field, value):
        response = client_for(world.chief).get(LOANS, {field: value})
        assert_field_error(response, field)
        assert response.json()['detail'][field] == [
            'Escriba una fecha válida con el formato AAAA-MM-DD.',
        ]

    def test_an_inverted_range_is_a_400(self, world):
        response = client_for(world.chief).get(
            LOANS, {'date_from': '2026-05-02', 'date_to': '2026-05-01'},
        )
        assert_field_error(response, 'date_to')
        assert response.json()['detail']['date_to'] == [
            'La fecha inicial no puede ser posterior a la final.',
        ]

    def test_a_bad_date_filter_has_the_same_message(self, world):
        response = client_for(world.chief).get(LOANS, {'date': '2026-13-40'})
        assert response.json()['detail']['date'] == [
            'Escriba una fecha válida con el formato AAAA-MM-DD.',
        ]

    def test_the_new_parameters_do_not_widen_the_scope(self, world):
        central = lend(world, (world.grinder, 1)).loans[0]
        site = lend(world, (world.grinder, 1), user=world.keeper_a, warehouse=world.a).loans[0]
        give_back(world, (central, 1))
        params = {'with_returns': 'true', 'date_from': '2000-01-01', 'date_to': today().isoformat()}

        assert self._ids(world.keeper_a, **params) == [site.pk]
        assert self._ids(world.keeper_b, **params) == []
        assert self._ids(world.chief, **params) == [site.pk, central.pk]
        response = client_for(world.keeper_a).get(LOANS, {**params, 'warehouse': world.central.pk})
        assert_error(response, 403, 'WAREHOUSE_FORBIDDEN')


class TestCancelledFilterAndWorkerDocument:
    """SYSPCC-053: ``status=cancelled`` and ``workers/?search=`` by a whole document."""

    def _ids(self, user, **params):
        response = client_for(user).get(LOANS, params)
        assert response.status_code == 200, response.content
        return [row['id'] for row in response.json()['results']]

    def _workers(self, user, text):
        response = client_for(user).get(WORKERS, {'search': text})
        assert response.status_code == 200, response.content
        return response.json()

    def test_status_cancelled(self, world):
        def cancel(loan, user=None):
            tool_loans.cancel_loan(user=user or world.central_keeper, loan_id=loan.pk, reason='x')
            return loan

        yesterday = today() - timedelta(days=1)
        old = cancel(lend(world, (world.grinder, 1), loan_date=yesterday, kind='FIELD').loans[0])
        typed = cancel(lend(world, (world.grinder, 1), worker_name='Perengano de Prueba').loans[0])
        site = cancel(lend(world, (world.grinder, 1), user=world.keeper_a,
                           warehouse=world.a).loans[0], world.keeper_a)
        lend(world, (world.grinder, 1))
        done = lend(world, (world.cable, 1)).loans[0]
        give_back(world, (done, 1))
        user = world.central_keeper

        assert self._ids(user, status='cancelled') == [typed.pk, old.pk]
        assert self._ids(user, status='closed') == [done.pk]
        assert self._ids(user, status='cancelled', kind='FIELD') == [old.pk]
        assert self._ids(user, status='cancelled', search='perengano') == [typed.pk]
        assert self._ids(user, status='cancelled', date_to=yesterday.isoformat()) == [old.pk]
        assert self._ids(user, status='cancelled', date_from=today().isoformat()) == [typed.pk]
        assert self._ids(world.keeper_a, status='cancelled') == [site.pk]
        assert self._ids(world.keeper_b, status='cancelled') == []

    @pytest.mark.parametrize('text', ['90000001', 'FK-7001', ' fk-7001 '])
    def test_the_whole_document_finds_the_worker(self, world, app_logs, text):
        lend(world, (world.grinder, 2))
        lend(world, (world.grinder, 1), worker_name='Perengano de Prueba')
        data = self._workers(world.central_keeper, text)
        assert [(r['worker']['key'], r['open_loans']) for r in data['results']] == [
            (f'p:{world.worker.pk}', 1),
        ]
        assert data == self._workers(world.central_keeper, 'zutano')
        assert_no_secrets(json.dumps(data) + app_logs.dump())
        assert text.strip() not in app_logs.dump()

    @pytest.mark.parametrize('text', [
        '9000000', '0000001', '900000011', 'FK-700', 'K-7001', '9000 0001',
    ])
    def test_a_part_of_a_document_finds_nobody(self, world, text):
        lend(world, (world.grinder, 1))
        assert self._workers(world.central_keeper, text)['results'] == []

    def test_a_document_reveals_nobody_without_open_loans_in_scope(self, world):
        empty = {'count': 0, 'next': None, 'previous': None, 'results': []}
        assert self._workers(world.central_keeper, '99999999') == empty
        assert self._workers(world.central_keeper, '90000001') == empty     # never borrowed
        loan = lend(world, (world.grinder, 1)).loans[0]                     # Central only
        assert self._workers(world.keeper_a, '90000001') == empty
        assert self._workers(world.keeper_a, 'FK-7001') == empty
        assert self._workers(world.chief, '90000001')['count'] == 1
        give_back(world, (loan, 1))
        assert self._workers(world.central_keeper, '90000001') == empty

    def test_a_ceased_borrower_is_still_found(self, world):
        lend(world, (world.grinder, 1))
        Personal.objects.filter(pk=world.worker.pk).update(estado='CESADO')
        row = self._workers(world.central_keeper, '90000001')['results'][0]
        assert row['worker']['is_active'] is False

    def test_the_list_search_does_not_match_documents(self, world):
        lend(world, (world.grinder, 1))
        assert self._ids(world.central_keeper, search='90000001') == []


NOT_A_NAME = 'Escriba el nombre del trabajador, no su DNI ni su fotocheck.'


class TestTypedWorkerName:
    """SYSPCC-053: a DNI or badge number is never stored as the name of a worker."""

    @pytest.mark.parametrize('name', [
        '90000001', 'FK-7001', 'Fulano 90000001 Prueba', 'Obrero1234', '123', '12-34-56',
        '\uff19\uff10\uff10\uff10 Prueba',
    ])
    def test_a_document_is_not_a_name(self, world, name):
        before = snapshot()
        response = create(world, (world.grinder, 1), personal=None, worker_name=name)
        assert_field_error(response, 'worker_name')
        assert response.json()['detail']['worker_name'] == [NOT_A_NAME]
        assert snapshot() == before

    @pytest.mark.parametrize('name', ['Cuadrilla 12', 'Frente 123 turno 456', 'Ñ'])
    def test_short_numbers_with_letters_are_fine(self, world, name):
        response = create(world, (world.grinder, 1), personal=None, worker_name=name,
                          worker_position='Cuadrilla 2027')
        assert response.status_code == 201, response.content
        loan = response.json()['loans'][0]
        assert (loan['worker']['name'], loan['worker']['position']) == (name, 'Cuadrilla 2027')

    def test_a_registered_worker_keeps_the_name_of_the_record(self, world):
        Personal.objects.filter(pk=world.worker.pk).update(apellidos_nombres='PRUEBA 123456')
        response = create(world, (world.grinder, 1))
        assert response.status_code == 201, response.content
        assert response.json()['loans'][0]['worker']['name'] == 'PRUEBA 123456'


# ---------------------------------------------------------------------------
# Every error code, over HTTP
# ---------------------------------------------------------------------------

class TestErrors:
    def test_create_codes(self, world):
        before = snapshot()
        assert_error(create(world), 400, 'TOOL_LOAN_EMPTY')
        assert_error(create(world, (world.grinder, 0)), 400, 'TOOL_LOAN_EMPTY')
        assert_error(create(world, (world.grinder, -1)), 400, 'TOOL_LOAN_EMPTY')
        assert_error(create(world, personal=None, items=[{'inventory_id': 999999, 'quantity': '1'}],
                            worker_name='X Prueba'), 400, 'ITEM_NOT_FOUND')
        assert_error(create(world, (world.grinder, '1.5')), 400, 'QUANTITY_MUST_BE_INTEGER')
        assert_error(create(world, (world.grinder, 1), personal=None), 400, 'WORKER_REQUIRED')
        assert_error(create(world, (world.grinder, 1), worker_name='Otro'), 400, 'WORKER_REQUIRED')
        assert_error(create(world, (world.grinder, 1), personal=999999), 400, 'WORKER_NOT_FOUND')
        assert_error(create(world, (world.grinder, 1), personal=world.ceased.pk), 400, 'WORKER_INACTIVE')
        assert_error(create(world, (world.drill, 2)), 409, 'SERIALIZED_ITEM_SINGLE_UNIT')
        assert_error(create(world, (world.grinder, 1), user=world.keeper_a), 403, 'WAREHOUSE_FORBIDDEN')
        assert_field_error(create(world, (world.grinder, 1), due_date='2000-01-02'), 'due_date')
        assert_field_error(create(world, (world.grinder, 1), loan_date='2999-01-01'), 'loan_date')
        assert snapshot() == before

    def test_insufficient_stock_lists_each_line(self, world):
        lend(world, (world.grinder, 4))
        data = assert_error(create(world, (world.grinder, 7)), 400, 'INSUFFICIENT_AVAILABLE_STOCK')
        assert data['items'] == [{
            'inventory': world.grinder.pk, 'product_code': 'TL-001', 'quantity': '10.000',
            'loaned': '4.000', 'unserviceable': '0.000', 'available': '6.000', 'requested': '7.000',
        }]
        assert data['detail'] == 'Stock insuficiente para TL-001. Disponible: 6 (prestado: 4), solicitado: 7.'

    def test_replay_and_reused_key(self, world):
        payload = body(world, (world.grinder, 2))
        first = post(world.central_keeper, LOANS, payload)
        again = post(world.central_keeper, LOANS, payload)
        assert (first.status_code, again.status_code) == (201, 200)
        assert again.json() == first.json() and ToolLoan.objects.count() == 1
        changed = {**payload, 'items': [{'inventory_id': world.grinder.pk, 'quantity': '3'}]}
        assert_error(post(world.central_keeper, LOANS, changed), 409, 'REQUEST_KEY_REUSED')
        assert_error(post(world.keeper_a, LOANS, {**payload, 'warehouse': world.a.pk}), 409, 'REQUEST_KEY_REUSED')

    def test_a_retry_answers_although_the_warehouse_was_deactivated(self, world):
        payload = body(world, (world.grinder, 2), warehouse=world.a.pk)
        assert post(world.keeper_a, LOANS, payload).status_code == 201
        Warehouse.objects.filter(pk=world.a.pk).update(is_active=False)
        assert post(world.keeper_a, LOANS, payload).status_code == 200
        assert_error(post(world.keeper_a, LOANS, {**payload, 'request_key': str(uuid.uuid4())}),
                     400, 'WAREHOUSE_INACTIVE')

    def test_the_warehouse_may_be_omitted_by_who_has_one(self, world):
        assert create(world, (world.grinder, 1), user=world.keeper_a, warehouse=None).status_code == 201
        assert ToolLoan.objects.get().warehouse_id == world.a.pk

    def test_return_codes(self, world, monkeypatch):
        loan = lend(world, (world.grinder, 3)).loans[0]
        call = lambda *lines, **extra: post(
            world.central_keeper, RETURN, return_body(*lines, warehouse=world.central.pk, **extra))
        before = snapshot()
        assert_error(call(), 400, 'TOOL_LOAN_EMPTY')
        assert_error(call((loan.pk, 4, 'OK', '')), 400, 'RETURN_EXCEEDS_PENDING')
        assert_error(call((loan.pk, 1, 'LOST', '')), 400, 'RETURN_NOTE_REQUIRED')
        assert_error(call((loan.pk, 1, 'OK', ''), (loan.pk, 1, 'OK', '')), 400, 'DUPLICATE_RETURN_LINE')
        assert_error(call((999999, 1, 'OK', '')), 404, 'LOAN_NOT_FOUND')
        assert_error(call((loan.pk, '0.5', 'OK', '')), 400, 'QUANTITY_MUST_BE_INTEGER')
        assert_field_error(call((loan.pk, 1, 'OK', ''), returned_on='2000-01-02'), 'returned_on')
        assert_field_error(call((loan.pk, 1, 'BROKEN', '')), 'items')
        assert snapshot() == before

        monkeypatch.setattr(movements, 'DUPLICATE_EXIT_WINDOW', timedelta(seconds=15))
        assert call((loan.pk, 1, 'OK', '')).status_code == 200
        assert_error(call((loan.pk, 1, 'OK', '')), 409, 'DUPLICATE_RETURN')
        assert call((loan.pk, 2, 'OK', '')).status_code == 200
        assert_error(call((loan.pk, 3, 'OK', '')), 409, 'LOAN_CLOSED')

    def test_cancel_codes(self, world):
        loan = lend(world, (world.grinder, 3)).loans[0]
        url = f'{LOANS}{loan.pk}/cancel/'
        assert_error(post(world.central_keeper, url, {'reason': '  '}), 400, 'CANCEL_REASON_REQUIRED')
        give_back(world, (loan, 1))
        assert_error(post(world.central_keeper, url, {'reason': 'x'}), 409, 'LOAN_HAS_RETURNS')
        give_back(world, (loan, 2))
        assert_error(post(world.central_keeper, url, {'reason': 'x'}), 409, 'LOAN_CLOSED')
        assert_error(post(world.central_keeper, f'{LOANS}999999/cancel/', {'reason': 'x'}), 404, 'LOAN_NOT_FOUND')

    def test_stock_mismatch_is_a_409(self, world):
        loan = lend(world, (world.grinder, 3)).loans[0]
        InventoryStock.objects.filter(inventory=world.grinder).update(loaned_quantity=0)
        assert_error(post(world.central_keeper, f'{LOANS}{loan.pk}/cancel/', {'reason': 'x'}),
                     409, 'LOAN_STOCK_MISMATCH')

    @pytest.mark.parametrize('payload', [
        [], 'text', 12, {'items': 'x'}, {'items': [1]}, {'items': [{}]},
        {'request_key': 'nope'}, {'request_key': -1}, {'personal': 10 ** 30},
        {'items': [{'inventory_id': 10 ** 30, 'quantity': '1'}]},
        {'items': [{'inventory_id': -1, 'quantity': '1'}]},
        {'items': [{'inventory_id': 1, 'quantity': 'NaN'}]},
        {'items': [{'inventory_id': 1, 'quantity': 'Infinity'}]},
        {'items': [{'inventory_id': 1, 'quantity': '9' * 40}]},
        {'items': [{'inventory_id': 1, 'quantity': '1', 'note': 'a\x00'}]},
        {'items': [{'inventory_id': 1, 'quantity': '1'}] * 201},
        {'worker_name': 'a\x00b'}, {'worker_name': 'a‮b'}, {'worker_name': 'x' * 256},
        {'warehouse': '9' * 5000}, {'warehouse': {'a': 1}}, {'kind': 'ZZZ'}, {'loan_date': 'ayer'},
    ])
    @pytest.mark.parametrize('url', [LOANS, RETURN])
    def test_malformed_bodies_never_500(self, world, url, payload):
        if url == LOANS and isinstance(payload, dict):
            payload = {**body(world, (world.grinder, 1)), **payload}
        response = post(world.central_keeper, url, payload)
        if url == LOANS:
            assert response.status_code in (400, 404), response.content
        else:                       # fields the return does not have are ignored
            assert response.status_code < 500, response.content
        assert not ToolLoan.objects.exists()

    @pytest.mark.parametrize('pk', ['0', '9' * 19, '-1', 'abc', '%00'])
    def test_malformed_ids_in_the_url_are_404(self, world, pk):
        client = client_for(world.central_keeper)
        assert client.get(f'{LOANS}{pk}/').status_code == 404
        assert client.post(f'{LOANS}{pk}/cancel/', {'reason': 'x'}, format='json').status_code == 404


# ---------------------------------------------------------------------------
# Who
# ---------------------------------------------------------------------------

def actor(role, world):
    project = world.project_a if role == 'SITE_WAREHOUSE' else None
    return make_user(f'm_{role.lower()}', role, project)


def read_urls(loan):
    return [LOANS, f'{LOANS}{loan.pk}/', WORKERS, SUMMARY]


def writes(world, loan):
    store = world.a.pk
    return [
        (LOANS, body(world, (world.grinder, 1), warehouse=store)),
        (RETURN, return_body((loan.pk, 1, 'OK', ''), warehouse=store)),
        (f'{LOANS}{loan.pk}/cancel/', {'reason': 'x'}),
    ]


class TestPermissions:
    @pytest.mark.parametrize('role', RoleChoices.values)
    def test_the_thirteen_roles(self, world, role):
        loan = lend(world, (world.grinder, 3), user=world.keeper_a, warehouse=world.a).loans[0]
        user = actor(role, world)
        client = client_for(user)
        for url in read_urls(loan):
            response = client.get(url)
            if role in LOGISTICS or role == 'SITE_WAREHOUSE':
                assert response.status_code == 200, (url, response.content)
            elif role == 'CENTRAL_WAREHOUSE':     # reads only the Central
                assert response.status_code == (404 if url.endswith(f'/{loan.pk}/') else 200), url
            else:
                assert response.status_code == 403, (url, response.content)
        before = snapshot()
        create_url, return_url, cancel_url = writes(world, loan)
        statuses = [post(user, url, data).status_code for url, data in (create_url, return_url, cancel_url)]
        if role == 'SITE_WAREHOUSE':
            assert statuses[:2] == [201, 200] and statuses[2] == 409      # it now has returns
        elif role == 'CENTRAL_WAREHOUSE':
            assert statuses == [403, 403, 404] and snapshot() == before
        else:
            assert statuses == [403, 403, 403] and snapshot() == before

    @pytest.mark.parametrize('who', ['superuser', 'nobody', 'anonymous'])
    def test_no_bypass(self, world, superuser, who):
        loan = lend(world, (world.grinder, 3)).loans[0]
        client = APIClient()
        if who != 'anonymous':
            from apps.core.models import User

            user = superuser if who == 'superuser' else User.objects.create_user(
                username='sin_rol', email='sin_rol@test.com', password='x-Clave-2026!')
            client.force_authenticate(user=user)
        expected = 401 if who == 'anonymous' else 403
        before = snapshot()
        for url in read_urls(loan):
            assert client.get(url).status_code == expected, url
        for url, data in writes(world, loan):
            assert client.post(url, data, format='json').status_code == expected, url
        assert snapshot() == before

    def test_a_site_keeper_cannot_reach_other_warehouses(self, world):
        central = lend(world, (world.grinder, 2)).loans[0]
        Personal.objects.filter(pk=world.worker.pk).update(proyecto=world.project_a)
        client = client_for(world.keeper_b)
        for url in (LOANS, WORKERS):
            assert client.get(url).json()['count'] == 0
        assert client.get(SUMMARY).json()['open'] == 0
        assert_error(client.get(f'{LOANS}{central.pk}/'), 404, 'LOAN_NOT_FOUND')
        for warehouse in (world.central.pk, world.a.pk):
            for url in (LOANS, WORKERS, SUMMARY):
                assert_error(client.get(url, {'warehouse': warehouse}), 403, 'WAREHOUSE_FORBIDDEN')
            assert_error(post(world.keeper_b, LOANS, body(world, (world.grinder, 1), warehouse=warehouse)),
                         403, 'WAREHOUSE_FORBIDDEN')
            assert_error(post(world.keeper_b, RETURN, return_body((central.pk, 1, 'OK', ''), warehouse=warehouse)),
                         403, 'WAREHOUSE_FORBIDDEN')
        # Their own warehouse with someone else's loan: it does not exist for them.
        assert_error(post(world.keeper_b, RETURN, return_body((central.pk, 1, 'OK', ''), warehouse=world.b.pk)),
                     404, 'LOAN_NOT_FOUND')
        assert_error(post(world.keeper_b, f'{LOANS}{central.pk}/cancel/', {'reason': 'x'}), 404, 'LOAN_NOT_FOUND')
        assert_error(client.get(LOANS, {'warehouse': 999999}), 404, 'WAREHOUSE_NOT_FOUND')

    def test_logistics_reads_everything_but_hands_nothing(self, world):
        lend(world, (world.grinder, 1))
        loan = lend(world, (world.grinder, 2), user=world.keeper_a, warehouse=world.a).loans[0]
        client = client_for(world.coordinator)
        assert client.get(LOANS).json()['count'] == 2
        assert client.get(LOANS, {'warehouse': world.a.pk}).json()['count'] == 1
        assert client.get(f'{LOANS}{loan.pk}/').status_code == 200
        assert_error(post(world.chief, f'{LOANS}{loan.pk}/cancel/', {'reason': 'x'}), 403, 'WAREHOUSE_FORBIDDEN')


def test_the_writes_are_throttled(world, monkeypatch):
    monkeypatch.setattr(
        WarehouseLoanThrottle, 'THROTTLE_RATES',
        {**WarehouseLoanThrottle.THROTTLE_RATES, 'warehouse_loan': '2/min'},
    )
    assert create(world, (world.grinder, 1)).status_code == 201
    assert create(world, (world.grinder, 1)).status_code == 201
    assert create(world, (world.grinder, 1)).status_code == 429
    assert client_for(world.central_keeper).get(LOANS).status_code == 200


def test_the_configured_rate_is_60_a_minute():
    from config.settings import base

    assert base.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'].get('warehouse_loan') == '60/min'


# ---------------------------------------------------------------------------
# Worker lookup by document
# ---------------------------------------------------------------------------

class TestPersonalLookup:
    def search(self, world, text):
        response = client_for(world.central_keeper).get(LOOKUP, {'search': text})
        assert response.status_code == 200, response.content
        return response.json()

    @pytest.mark.parametrize('text', ['90000001', ' FK-7001 ', 'fk-7001'])
    def test_the_whole_document_finds_the_worker_and_is_never_returned(self, world, app_logs, text):
        rows = self.search(world, text)
        assert rows == [{
            'id': world.worker.pk, 'full_name': 'ZUTANO PRUEBA, Fulano', 'position': 'Soldador',
            'project_code': '',
        }]
        assert_no_secrets(json.dumps(rows) + app_logs.dump())
        assert text.strip() not in app_logs.dump()

    @pytest.mark.parametrize('text', [
        '9000000', '0000001', '900000011', 'FK-700', 'K-7001', '9000 0001', '90000002', '9' * 30, '%%%%%%%%',
    ])
    def test_parts_ceased_and_junk_find_nobody(self, world, text):
        response = client_for(world.central_keeper).get(LOOKUP, {'search': text})
        assert response.status_code in (200, 400)
        assert response.status_code == 400 or response.json() == []

    def test_a_short_dni_is_not_matched(self, world):
        Personal.objects.create(dni='1234567', apellidos_nombres='CORTO PRUEBA, Dni')
        assert self.search(world, '1234567') == []


# ---------------------------------------------------------------------------
# Catalog delete, admin, demo data
# ---------------------------------------------------------------------------

def test_deleting_a_lent_item_without_movements_says_why(world):
    item = Inventory.objects.create(product_code='TL-NM', description='SIN MOVIMIENTOS', unit='UND')
    InventoryStock.objects.create(inventory=item, warehouse=world.central, warehouse_type='CENTRAL', quantity=2)
    lend(world, (item, 1))
    response = client_for(world.chief).delete(f'{BASE}inventory/{item.pk}/')
    assert_error(response, 409, 'item_has_loans')
    assert 'préstamos' in response.json()['detail']


class TestAdmin:
    ADMIN = '/mgmt-panel/warehouse/'

    @pytest.fixture
    def admin(self, client, superuser):
        client.force_login(superuser)
        return client

    def row(self, world):
        return InventoryStock.objects.get(warehouse=world.central, inventory=world.grinder)

    def test_loans_are_read_only(self, admin, world):
        loan = lend(world, (world.grinder, 2)).loans[0]
        give_back(world, (loan, 1, 'DAMAGED', 'roto'))
        for name, model in (('toolloan', ToolLoan), ('toolreturn', ToolReturn), ('tooloutofservice', ToolOutOfService)):
            pk = model.objects.first().pk
            assert admin.get(f'{self.ADMIN}{name}/').status_code == 200
            assert admin.get(f'{self.ADMIN}{name}/{pk}/change/').status_code == 200
            assert admin.get(f'{self.ADMIN}{name}/add/').status_code == 403
            assert admin.post(f'{self.ADMIN}{name}/{pk}/change/', {}).status_code == 403
            assert admin.post(f'{self.ADMIN}{name}/{pk}/delete/', {'post': 'yes'}).status_code == 403

    def test_saving_a_row_read_before_a_loan_keeps_what_was_lent(self, world):
        from apps.warehouse.admin import InventoryStockAdminForm

        stale = self.row(world)                  # read before the loan
        lend(world, (world.grinder, 4))
        form = InventoryStockAdminForm(
            {'inventory': world.grinder.pk, 'warehouse_type': 'CENTRAL', 'quantity': '12', 'site_location': ''},
            instance=stale,
        )
        assert form.is_valid(), form.errors
        form.save()
        assert figures(world.central, world.grinder) == (D(12), D(4), D(0))

    @pytest.mark.parametrize('how', ['row', 'action', 'item', 'inline'])
    def test_something_held_cannot_be_deleted(self, admin, world, how):
        lend(world, (world.grinder, 4))
        row = self.row(world)
        if how == 'row':
            response = admin.post(f'{self.ADMIN}inventorystock/{row.pk}/delete/', {'post': 'yes'})
        elif how == 'action':
            response = admin.post(f'{self.ADMIN}inventorystock/', {
                'action': 'delete_selected', '_selected_action': [row.pk], 'post': 'yes',
            }, follow=True)
        elif how == 'item':
            response = admin.post(f'{self.ADMIN}inventory/{world.grinder.pk}/delete/', {'post': 'yes'})
        else:
            rows = list(InventoryStock.objects.filter(inventory=world.grinder).order_by('pk'))
            data = {
                'product_code': 'TL-001', 'description': 'AMOLADORA DE PRUEBA', 'unit': 'UND',
                'category': '', 'item_type': 'MATERIAL', 'brand': '', 'model_name': '',
                'serial_number': '', 'location': '', 'min_stock': '0', 'order_number': '',
                'purchase_order_ref': '', 'packing_list': '', 'size': '', 'floor': '',
                'observation': '', 'project': '', 'stocks-TOTAL_FORMS': str(len(rows)),
                'stocks-INITIAL_FORMS': str(len(rows)), 'stocks-MIN_NUM_FORMS': '0',
                'stocks-MAX_NUM_FORMS': '1000',
            }
            for index, stock_row in enumerate(rows):
                prefix = f'stocks-{index}-'
                data.update({
                    f'{prefix}inventory': str(world.grinder.pk), f'{prefix}id': str(stock_row.pk),
                    f'{prefix}warehouse_type': stock_row.warehouse_type, f'{prefix}quantity': '10',
                    f'{prefix}project': str(stock_row.project_id or ''), f'{prefix}site_location': '',
                })
                if stock_row.pk == row.pk:
                    data[f'{prefix}DELETE'] = 'on'
            response = admin.post(f'{self.ADMIN}inventory/{world.grinder.pk}/change/', data)
        assert response.status_code in (200, 403)
        assert figures(world.central, world.grinder) == (D(10), D(4), D(0))
        if how == 'inline':
            assert 'No se puede borrar el stock de TL-001' in response.content.decode()

    def test_the_confirmation_page_says_why(self, admin, world):
        lend(world, (world.grinder, 4))
        response = admin.get(f'{self.ADMIN}inventorystock/{self.row(world).pk}/delete/')
        assert 'No se puede borrar el stock de TL-001' in response.content.decode()

    def test_a_loan_registered_after_the_confirmation_wins(self, world, rf, superuser):
        from django.contrib import admin as django_admin

        row = self.row(world)
        lend(world, (world.grinder, 4))
        model_admin = django_admin.site._registry[InventoryStock]
        messages = []
        model_admin.message_user = lambda request, text, **kwargs: messages.append(text)
        try:
            model_admin.delete_model(rf.post('/'), row)
        finally:
            del model_admin.message_user
        assert InventoryStock.objects.filter(pk=row.pk).exists() and len(messages) == 1

    def test_a_row_with_nothing_held_is_deleted(self, admin, world):
        row = InventoryStock.objects.get(warehouse=world.central, inventory=world.cable)
        admin.post(f'{self.ADMIN}inventorystock/{row.pk}/delete/', {'post': 'yes'})
        assert not InventoryStock.objects.filter(pk=row.pk).exists()


def test_seed_demo_clear_removes_demo_loans_first(world):
    from apps.core.management.commands.seed_demo import DEMO_INVENTORY, Command

    item = Inventory.objects.create(
        product_code=DEMO_INVENTORY[0]['product_code'], description='DEMO', unit='UND')
    InventoryStock.objects.create(inventory=item, warehouse=world.central, warehouse_type='CENTRAL', quantity=3)
    loan = lend(world, (item, 2)).loans[0]
    give_back(world, (loan, 1, 'DAMAGED', 'roto'))
    kept = lend(world, (world.grinder, 1)).loans[0]
    Command()._delete_demo_loans(inventory__product_code__in=[item.product_code])
    assert list(ToolLoan.objects.values_list('pk', flat=True)) == [kept.pk]
    assert not ToolReturn.objects.exists() and not ToolOutOfService.objects.exists()
    item.stocks.all().delete()
    item.delete()


def test_the_openapi_schema_lists_the_loan_routes():
    from drf_spectacular.generators import SchemaGenerator

    paths = SchemaGenerator().get_schema(public=True)['paths']
    for path in ('', '{id}/', 'return/', '{id}/cancel/', 'workers/', 'summary/'):
        assert f'/api/v1/warehouse/tool-loans/{path}' in paths, path
