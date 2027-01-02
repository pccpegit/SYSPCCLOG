"""
SYSPCC-052 (QA): dirty real-world workbooks and the path load -> lookup -> loan. Invented data.
"""
import datetime
import io
import uuid

import pytest
from django.core.management import CommandError, call_command
from openpyxl import Workbook

from apps.core.models import Personal
from apps.warehouse.tests.conftest import client_for
from apps.warehouse.tests.tool_loan_world import loan_world

pytestmark = pytest.mark.django_db

HEADER = ['DNI', 'FOTOCHECK', 'APELLIDOS Y NOMBRES', 'CARGO']


def save(tmp_path, workbook):
    path = tmp_path / 'lista.xlsx'
    workbook.save(path)
    return path


def run(path, *args):
    out = io.StringIO()
    call_command('load_site_personnel', '--file', str(path), *args, stdout=out, stderr=out)
    return out.getvalue()


def test_title_rows_header_in_row_three_extra_columns_and_gaps(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(['LISTA DE PERSONAL FICTICIO'])
    ws.append([])
    ws.append(['ITEM', 'DNI', 'EDAD', 'APELLIDOS Y NOMBRES', 'OBSERVACIÓN', 'CARGO', 'FOTOCHECK'])
    ws.append([1, ' 91000001 ', 30, 'Ficticio Uno Ana', 'x', 'Soldador', 'F-1'])
    for _ in range(5):
        ws.append([])
    ws.append([None, None, None, None, 'TOTAL 1', None, None])     # only an ignored column
    ws.append(['   ', '  ', None, '  ', None, None, None])
    ws.append([2, '\u00a091000002\u00a0', 41, 'Ficticio Dos Beto', None, None, None])
    run(save(tmp_path, wb))
    assert sorted(Personal.objects.values_list('dni', 'puesto', 'numero_fotocheck')) == [
        ('91000001', 'Soldador', 'F-1'), ('91000002', '', '')]


@pytest.mark.parametrize('dni', [
    '91 000 001', '9100-0001', '91.000.001', 'DNI 91000001', '9100000A',
    datetime.datetime(2027, 1, 1), datetime.date(1990, 5, 17), True, 91000001.5,
])
def test_a_dirty_dni_rejects_the_row_without_echoing_it(tmp_path, dni):
    wb = Workbook()
    wb.active.append(HEADER)
    wb.active.append([dni, None, 'Ficticio Uno Ana', None])
    path = save(tmp_path, wb)
    out = io.StringIO()
    with pytest.raises(CommandError):
        call_command('load_site_personnel', '--file', str(path), stdout=out, stderr=out)
    assert not Personal.objects.exists()
    assert 'Ficticio' not in out.getvalue() and '91000001' not in out.getvalue()


def test_merged_cells_reject_only_the_rows_left_empty(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(['PERSONAL DE OBRA', None, None, None])
    ws.merge_cells('A1:D1')
    ws.append(HEADER)
    ws.append(['91000001', None, 'Ficticio Uno Ana', 'Operario'])
    ws.append(['91000002', None, 'Ficticio Dos Beto', None])
    ws.merge_cells('A3:A4')                # the DNI of the second row is swallowed
    ws.append(['91000003', None, 'Ficticio Tres Carla', None])
    ws.merge_cells('D3:D5')                # a position shared by several workers
    path = save(tmp_path, wb)
    with pytest.raises(CommandError):
        run(path)
    assert not Personal.objects.exists()
    run(path, '--skip-invalid')
    assert sorted(Personal.objects.values_list('dni', 'puesto')) == [
        ('91000001', 'Operario'), ('91000003', '')]


def test_loaded_workers_can_be_found_by_their_document_and_lent_to(tmp_path):
    world = loan_world()
    wb = Workbook()
    wb.active.append(HEADER)
    wb.active.append(['91000001', 'OB-5001', 'Ficticio Uno Ana', 'Soldador'])
    run(save(tmp_path, wb), '--project', 'tr-a')
    client = client_for(world.keeper_a)
    for text in ('91000001', 'ob-5001', 'ficticio ana'):
        rows = client.get('/api/v1/warehouse/personal-lookup/', {'search': text}).json()
        assert [(r['full_name'], r['project_code']) for r in rows] == [('Ficticio Uno Ana', 'TR-A')]
    response = client.post('/api/v1/warehouse/tool-loans/', {
        'personal': rows[0]['id'], 'request_key': str(uuid.uuid4()),
        'items': [{'inventory_id': world.grinder.pk, 'quantity': '1'}],
    }, format='json')
    assert response.status_code == 201, response.content
    worker = response.json()['loans'][0]['worker']
    assert (worker['name'], worker['position'], worker['is_active']) == (
        'Ficticio Uno Ana', 'Soldador', True)
    assert '91000001' not in response.content.decode() and 'OB-5001' not in response.content.decode()
