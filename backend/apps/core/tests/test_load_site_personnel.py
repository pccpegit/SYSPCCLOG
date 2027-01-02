"""SYSPCC-052 — ``load_site_personnel``. Every worker, DNI and fotocheck here is made up."""
import io
import logging
import warnings
from datetime import datetime
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from openpyxl import Workbook

from apps.core.models import Personal, Project
from apps.core.services import site_personnel

pytestmark = pytest.mark.django_db

HEADER = ['DNI', 'FOTOCHECK', 'APELLIDOS Y NOMBRES', 'CARGO']


def book(tmp_path, rows, header=HEADER, name='lista.xlsx', title_rows=0):
    wb = Workbook()
    ws = wb.active
    for _ in range(title_rows):
        ws.append(['LISTA DE PERSONAL FICTICIO'])
    ws.append(header)
    for row in rows:
        ws.append(row)
    path = tmp_path / name
    wb.save(path)
    return path


def run(path, *args):
    out = io.StringIO()
    call_command('load_site_personnel', '--file', str(path), *args, stdout=out)
    return out.getvalue()


def person(**kwargs):
    defaults = {'dni': '90000001', 'apellidos_nombres': 'Ficticio Uno Ana'}
    return Personal.objects.create(**{**defaults, **kwargs})


@pytest.fixture
def obra(db):
    return Project.objects.create(code='OBRA-T', name='Obra de prueba')


class TestCreate:
    def test_creates_active_workers_with_the_project(self, tmp_path, obra):
        out = run(book(tmp_path, [
            ['90000001', 'F-001', '  Ficticio   Uno  Ana ', 'Operario'],
            ['90000002', None, 'Ficticio Dos Beto', None],
        ]), '--project', 'obra-t')

        first = Personal.objects.get(dni='90000001')
        assert (first.apellidos_nombres, first.numero_fotocheck, first.puesto) == (
            'Ficticio Uno Ana', 'F-001', 'Operario')
        assert first.estado == 'ACTIVO' and first.proyecto == obra
        assert Personal.objects.get(dni='90000002').numero_fotocheck == ''
        assert 'Creados: 2' in out and 'Carga aplicada.' in out

    def test_without_project(self, tmp_path):
        run(book(tmp_path, [['90000001', '', 'Ficticio Uno Ana', '']]))
        assert Personal.objects.get().proyecto is None

    @pytest.mark.parametrize('header', [
        ['dni', 'N° Fotocheck', 'Nombres', 'Puesto'],
        ['N° DNI', 'Nº FOTOCHECK', 'NOMBRE COMPLETO', 'cargo'],
        ['D.N.I', 'Nro. Fotocheck', 'Nombres y Apellidos', 'Puesto de trabajo'],
    ])
    def test_header_variants_extra_columns_and_title_rows(self, tmp_path, header):
        path = book(tmp_path, [['90000001', 'F-001', 'Ficticio Uno Ana', 'Operario', 'x']],
                    header=[*header, 'OBSERVACIÓN'], title_rows=2)
        run(path)
        assert Personal.objects.get().numero_fotocheck == 'F-001'

    def test_named_sheet(self, tmp_path):
        wb = Workbook()
        wb.active.append(['otra'])
        ws = wb.create_sheet('Obra')
        ws.append(HEADER)
        ws.append(['90000001', '', 'Ficticio Uno Ana', ''])
        path = tmp_path / 'l.xlsx'
        wb.save(path)
        run(path, '--sheet', 'OBRA')
        assert Personal.objects.count() == 1
        with pytest.raises(CommandError, match='hoja'):
            run(path, '--sheet', 'no existe')


class TestExisting:
    def test_completes_empty_fields_without_touching_the_rest(self, tmp_path, obra):
        worker = person(salario=1234, sede='Sede X')
        out = run(book(tmp_path, [['90000001', 'F-001', 'Otro Nombre Distinto', 'Operario']]), '--project', 'OBRA-T')

        worker.refresh_from_db()
        assert (worker.numero_fotocheck, worker.puesto, worker.proyecto) == ('F-001', 'Operario', obra)
        assert worker.apellidos_nombres == 'Ficticio Uno Ana'
        assert (worker.salario, worker.sede) == (1234, 'Sede X')
        assert 'completados: 1' in out and 'APELLIDOS Y NOMBRES' in out

    def test_differences_are_reported_and_not_overwritten(self, tmp_path, obra):
        other = Project.objects.create(code='OTRA', name='Otra')
        worker = person(numero_fotocheck='F-001', puesto='Maestro', proyecto=other)
        out = run(book(tmp_path, [['90000001', 'F-002', 'Ána Ficticio Uno', 'Operario']]), '--project', 'OBRA-T')

        worker.refresh_from_db()
        assert (worker.numero_fotocheck, worker.puesto, worker.proyecto) == ('F-001', 'Maestro', other)
        assert 'Fila 2: difiere de lo registrado (se conserva): FOTOCHECK, CARGO, PROYECTO.' in out
        assert 'con diferencias: 1' in out and 'F-00' not in out

    def test_overwrite_badge_changes_only_the_badge(self, tmp_path):
        worker = person(numero_fotocheck='F-001', puesto='Maestro')
        run(book(tmp_path, [['90000001', 'F-002', 'Ficticio Uno Ana', 'Operario']]), '--overwrite-badge')
        worker.refresh_from_db()
        assert (worker.numero_fotocheck, worker.puesto) == ('F-002', 'Maestro')

    def test_empty_values_never_clear(self, tmp_path):
        worker = person(numero_fotocheck='F-001', puesto='Maestro')
        run(book(tmp_path, [['90000001', '', 'Ficticio Uno Ana', '']]), '--overwrite-badge')
        worker.refresh_from_db()
        assert (worker.numero_fotocheck, worker.puesto) == ('F-001', 'Maestro')

    def test_terminated_worker_is_not_touched(self, tmp_path, obra):
        worker = person(estado='CESADO')
        out = run(book(tmp_path, [['90000001', 'F-001', 'Ficticio Uno Ana', 'Operario']]), '--project', 'OBRA-T')
        worker.refresh_from_db()
        assert (worker.estado, worker.numero_fotocheck, worker.proyecto) == ('CESADO', '', None)
        assert 'cesado' in out

    def test_running_again_changes_nothing(self, tmp_path, obra):
        path = book(tmp_path, [['90000001', 'F-001', 'Ficticio Uno Ana', 'Operario']])
        run(path, '--project', 'OBRA-T')
        stamp = Personal.objects.get().updated_at
        out = run(path, '--project', 'OBRA-T')
        assert Personal.objects.get().updated_at == stamp
        assert 'Creados: 0' in out and 'sin cambios: 1' in out and 'No había cambios' in out


class TestRowProblems:
    @pytest.mark.parametrize('row,expected', [
        (['', '', 'Ficticio Uno', ''], 'DNI: está vacío'),
        (['1234567', '', 'Ficticio Uno', ''], 'exactamente 8'),
        (['900000011', '', 'Ficticio Uno', ''], 'exactamente 8'),
        (['9000A001', '', 'Ficticio Uno', ''], 'exactamente 8'),
        ([90000001.5, '', 'Ficticio Uno', ''], 'DNI: el valor'),
        (['90000001', '', '', ''], 'NOMBRES: está vacío'),
        (['90000001', '', '12345', ''], 'no contiene letras'),
        (['90000001', 'F' * 21, 'Ficticio Uno', ''], 'FOTOCHECK: supera los 20'),
        (['90000001', '', 'F' * 256, ''], 'supera los 255'),
        (['90000001', '', 'Ficticio Uno', 'C' * 201], 'CARGO: supera los 200'),
        (['90000001', '', '=A1&"x"', ''], 'fórmula'),
        (['=90000000+1', '', 'Ficticio Uno', ''], 'DNI: la celda tiene una fórmula'),
        (['90000001', '', '#N/A', ''], 'error de Excel'),
        (['90000001', '', datetime(2026, 1, 1), ''], 'formato de fecha'),
    ])
    def test_rejected_row_blocks_the_whole_load(self, tmp_path, row, expected):
        path = book(tmp_path, [['90000009', '', 'Ficticio Bueno', ''], row])
        dry = run(path, '--dry-run')
        assert f'Fila 3: rechazada.' in dry and expected in dry
        with pytest.raises(CommandError, match='no se guardó nada'):
            run(path)
        assert not Personal.objects.exists()

    def test_skip_invalid_applies_the_good_rows(self, tmp_path):
        out = run(book(tmp_path, [['90000009', '', 'Ficticio Bueno', ''], ['x', '', 'Ficticio Malo', '']]),
                  '--skip-invalid')
        assert list(Personal.objects.values_list('dni', flat=True)) == ['90000009']
        assert 'rechazadas: 1' in out

    def test_repeated_dni_and_badge_reject_every_occurrence(self, tmp_path):
        out = run(book(tmp_path, [
            ['90000001', '', 'Ficticio Uno', ''], ['90000001', '', 'Ficticio Dos', ''],
            ['90000003', 'f-9', 'Ficticio Tres', ''], ['90000004', 'F-9', 'Ficticio Cuatro', ''],
        ]), '--dry-run')
        assert 'DNI: repetido en el archivo (filas 2, 3)' in out
        assert 'FOTOCHECK: repetido en el archivo (filas 4, 5)' in out
        assert 'rechazadas: 4' in out

    def test_badge_of_another_person(self, tmp_path):
        person(dni='90000002', numero_fotocheck='F-001')
        worker = person()
        path = book(tmp_path, [['90000001', 'f-001', 'Ficticio Uno Ana', '']])
        assert 'asignado a otro trabajador' in run(path, '--dry-run', '--overwrite-badge')
        with pytest.raises(CommandError):
            run(path)
        worker.refresh_from_db()
        assert worker.numero_fotocheck == ''

    def test_badge_already_shared_in_the_database_does_not_reject_its_holder(self, tmp_path):
        person(dni='90000002', numero_fotocheck='F-001')
        person(numero_fotocheck='F-001')
        out = run(book(tmp_path, [['90000001', 'F-001', 'Ficticio Uno Ana', '']]))
        assert 'rechazadas: 0' in out


class TestNumericDni:
    def test_eight_digit_number_is_read_as_text(self, tmp_path):
        run(book(tmp_path, [[90000001, 77, 'Ficticio Uno', '']]))
        worker = Personal.objects.get()
        assert (worker.dni, worker.numero_fotocheck) == ('90000001', '77')

    def test_lost_leading_zero_is_rejected_unless_pad_dni(self, tmp_path):
        path = book(tmp_path, [[1234567, '', 'Ficticio Uno', '']])
        assert '--pad-dni' in run(path, '--dry-run')
        run(path, '--pad-dni')
        assert Personal.objects.get().dni == '01234567'

    def test_zero_number_format_keeps_the_zero(self, tmp_path):
        wb = Workbook()
        wb.active.append(HEADER)
        wb.active.append([1234567, '', 'Ficticio Uno', ''])
        wb.active['A2'].number_format = '00000000'
        path = tmp_path / 'l.xlsx'
        wb.save(path)
        run(path)
        assert Personal.objects.get().dni == '01234567'

    def test_text_with_leading_zero(self, tmp_path):
        run(book(tmp_path, [['00000001', '', 'Ficticio Uno', '']]))
        assert Personal.objects.get().dni == '00000001'

    def test_pad_dni_does_not_pad_text_or_shorter_numbers(self, tmp_path):
        out = run(book(tmp_path, [['1234567', '', 'Ficticio Uno', ''], [123456, '', 'Ficticio Dos', '']]),
                  '--pad-dni', '--dry-run')
        assert 'rechazadas: 2' in out


class TestFile:
    @pytest.mark.parametrize('header,expected', [
        (['FOTOCHECK', 'APELLIDOS Y NOMBRES', 'CARGO'], 'obligatoria: DNI'),
        (['DNI', 'FOTOCHECK', 'CARGO'], 'obligatoria: APELLIDOS Y NOMBRES'),
        (['DNI', 'APELLIDOS', 'NOMBRES'], 'columnas separadas'),
        (['DNI', 'NOMBRES', 'TRABAJADOR'], 'más de una columna'),
    ])
    def test_unusable_headers(self, tmp_path, header, expected):
        with pytest.raises(CommandError, match=expected):
            run(book(tmp_path, [['90000001', 'a', 'b']], header=header))

    def test_not_an_xlsx(self, tmp_path):
        for name, content in (('l.csv', b'DNI'), ('l.xlsx', b'DNI,NOMBRE'), ('vacio.xlsx', b'')):
            path = tmp_path / name
            path.write_bytes(content)
            with pytest.raises(CommandError):
                run(path)
        with pytest.raises(CommandError, match='no existe'):
            run(tmp_path / 'nada.xlsx')

    def test_too_big(self, tmp_path):
        path = tmp_path / 'l.xlsx'
        path.write_bytes(b'PK\x03\x04' + b'0' * site_personnel.MAX_UPLOAD_BYTES)
        with pytest.raises(CommandError, match='máximo'):
            run(path)

    def test_too_many_rows(self, tmp_path):
        path = book(tmp_path, [['90000001', '', 'Ficticio', '']] * 3)
        with mock.patch.object(site_personnel, 'MAX_DATA_ROWS', 2), pytest.raises(CommandError, match='máximo de 2'):
            run(path)

    def test_no_data_rows(self, tmp_path):
        with pytest.raises(CommandError, match='no tiene filas'):
            run(book(tmp_path, []))

    def test_unknown_project_fails_before_reading(self, tmp_path):
        with mock.patch.object(site_personnel, 'read_rows') as read, pytest.raises(CommandError, match='proyecto'):
            run(tmp_path / 'nada.xlsx', '--project', 'NO-HAY')
        read.assert_not_called()


class TestSafety:
    def test_dry_run_writes_nothing(self, tmp_path, obra):
        worker = person()
        out = run(book(tmp_path, [
            ['90000001', 'F-001', 'Ficticio Uno Ana', 'Operario'], ['90000002', '', 'Ficticio Dos', ''],
        ]), '--project', 'OBRA-T', '--dry-run')
        worker.refresh_from_db()
        assert Personal.objects.count() == 1 and worker.numero_fotocheck == ''
        assert 'Por crear: 1; por completar: 1' in out and 'SIMULACIÓN' in out

    def test_failure_halfway_leaves_nothing(self, tmp_path):
        worker = person()
        path = book(tmp_path, [
            ['90000001', 'F-001', 'Ficticio Uno Ana', ''],
            ['90000002', '', 'Ficticio Dos', ''], ['90000003', '', 'Ficticio Tres', ''],
        ])
        real_create = Personal.objects.create

        def create(**kwargs):
            if kwargs['dni'] == '90000003':
                raise IntegrityError('duplicate key (dni)=(90000003)')
            return real_create(**kwargs)

        with mock.patch.object(Personal.objects, 'create', side_effect=create), \
                pytest.raises(CommandError) as error:
            run(path)
        assert '90000003' not in str(error.value)
        worker.refresh_from_db()
        assert Personal.objects.count() == 1 and worker.numero_fotocheck == ''

    def test_neither_logs_nor_output_hold_personal_data(self, tmp_path, caplog):
        person(dni='90000002', numero_fotocheck='BADGE-77', apellidos_nombres='Secretez Registrado')
        path = book(tmp_path, [
            ['90000001', 'BADGE-55', 'Secretez Nuevo', 'Operario'],
            ['90000002', 'BADGE-88', 'Secretez Distinto', ''],
            ['90000003', 'BADGE-77', 'Secretez Rechazado', ''],
        ])
        apps_logger = logging.getLogger('apps')
        apps_logger.addHandler(caplog.handler)
        try:
            out = run(path, '--skip-invalid')
        finally:
            apps_logger.removeHandler(caplog.handler)

        records = ' '.join(f'{r.getMessage()} {r.__dict__}' for r in caplog.records)
        assert 'core.site_personnel.load' in records
        for secret in ('9000000', 'BADGE', 'Secretez'):
            assert secret not in records
            assert secret not in out


@pytest.mark.parametrize('column', ['A', 'B'])
@pytest.mark.parametrize('number', [99999999, 1234567])  # beyond the date limits / a valid date
def test_date_formatted_document_is_a_row_problem_that_never_echoes_it(tmp_path, capsys, caplog, column, number):
    """openpyxl warns with the number itself when it does not fit in a date (security audit F3)."""
    values = {'A': '90000001', 'B': 'F-1'}
    values[column] = number
    wb = Workbook()
    wb.active.append(HEADER)
    wb.active.append([values['A'], values['B'], 'Secretez Uno', ''])
    wb.active[f'{column}2'].number_format = 'dd/mm/yyyy'
    path = tmp_path / 'l.xlsx'
    wb.save(path)

    out, err = io.StringIO(), io.StringIO()
    apps_logger = logging.getLogger('apps')
    apps_logger.addHandler(caplog.handler)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            call_command('load_site_personnel', '--file', str(path), '--dry-run', stdout=out, stderr=err)
            with pytest.raises(CommandError) as error:
                call_command('load_site_personnel', '--file', str(path), stdout=out, stderr=err)
    finally:
        apps_logger.removeHandler(caplog.handler)

    title = 'DNI' if column == 'A' else 'FOTOCHECK'
    assert f'Fila 2: rechazada. {title}: la celda tiene formato de fecha' in out.getvalue()
    assert not Personal.objects.exists()
    std = capsys.readouterr()
    seen = ' '.join([
        out.getvalue(), err.getvalue(), std.out, std.err, str(error.value), caplog.text,
        *(str(w.message) for w in caught), *(str(r.__dict__) for r in caplog.records),
    ])
    assert str(number) not in seen and 'Secretez' not in seen
