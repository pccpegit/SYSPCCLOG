"""
Load of site workers into ``core.Personal`` from an Excel list (SYSPCC-052).

Only four data are ever written (DNI, fotocheck, name, position) plus the project of a worker who
had none. Every other HR field is left alone, and nothing is ever overwritten except the fotocheck
when the caller asks for it.

Names, DNI and fotocheck numbers are personal data: nothing here logs them, and the problems
returned to the caller identify rows by their Excel number only.
"""
import io
import logging
import re
import unicodedata
import warnings
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from pathlib import Path

from django.db import transaction
from openpyxl import load_workbook
from openpyxl.styles.numbers import is_date_format

from apps.core.models import Personal
from apps.warehouse.services.imports.errors import ImportFileError
from apps.warehouse.services.imports.parser import MAX_UPLOAD_BYTES, inspect_upload, normalize_label

logger = logging.getLogger(__name__)

MAX_DATA_ROWS = 5000
MAX_CONSECUTIVE_BLANK_ROWS = 1000
HEADER_SCAN_ROWS = 10
MAX_COLUMNS = 50
DNI_LENGTH = 8

_NUMBER_PREFIXES = ('', 'N ', 'NO ', 'NA ', 'NRO ', 'NUM ', 'NUMERO ', 'N DE ', 'NRO DE ', 'NUMERO DE ')
HEADERS = {
    'dni': tuple(f'{p}{dni}' for p in _NUMBER_PREFIXES for dni in ('DNI', 'D N I')),
    'badge': tuple(f'{p}FOTOCHECK' for p in _NUMBER_PREFIXES),
    'name': (
        'APELLIDOS Y NOMBRES', 'APELLIDOS NOMBRES', 'NOMBRES Y APELLIDOS', 'NOMBRE COMPLETO',
        'NOMBRES COMPLETOS', 'NOMBRES', 'NOMBRE', 'TRABAJADOR',
    ),
    'position': ('CARGO', 'PUESTO', 'PUESTO DE TRABAJO'),
}
COLUMN_TITLES = {'dni': 'DNI', 'badge': 'FOTOCHECK', 'name': 'APELLIDOS Y NOMBRES', 'position': 'CARGO'}
REQUIRED = ('dni', 'name')
# Surnames in their own column would leave "NOMBRES" holding only the first names.
_SPLIT_SURNAMES = ('APELLIDOS', 'APELLIDO', 'APELLIDO PATERNO', 'APELLIDO MATERNO')

CREATE = 'create'
COMPLETE = 'complete'
UNCHANGED = 'unchanged'
TERMINATED = 'terminated'
REJECTED = 'rejected'


class PersonnelLoadError(Exception):
    """The file as a whole cannot be used. The message is es-PE and holds no personal data."""


@dataclass
class Row:
    number: int
    dni: str = ''
    badge: str = ''
    name: str = ''
    position: str = ''
    errors: list = field(default_factory=list)


@dataclass
class Outcome:
    number: int
    action: str
    errors: list = field(default_factory=list)
    differences: list = field(default_factory=list)


@dataclass
class LoadResult:
    outcomes: list
    applied: bool

    def count(self, action: str) -> int:
        return sum(1 for o in self.outcomes if o.action == action)

    @property
    def with_differences(self) -> int:
        return sum(1 for o in self.outcomes if o.differences)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _clean_text(value: str) -> str:
    """NFC, no control/format characters, single spaces."""
    value = unicodedata.normalize('NFC', value)
    value = ''.join(' ' if ch.isspace() else ch for ch in value)
    return ' '.join(''.join(ch for ch in value if unicodedata.category(ch)[0] != 'C').split())


def _cell_text(cell, title: str, errors: list) -> str:
    """Text of a cell. Formulas are never evaluated nor their cached value used."""
    value = None if cell is None else cell.value
    if value is None:
        return ''
    data_type = getattr(cell, 'data_type', None)
    if data_type == 'f' or (isinstance(value, str) and value.lstrip().startswith('=')):
        errors.append(f'{title}: la celda tiene una fórmula; péguela como valor.')
        return ''
    # A number too big for its date format arrives from openpyxl as an error cell.
    if isinstance(value, (date, time, timedelta)) or (
        data_type == 'e' and is_date_format(getattr(cell, 'number_format', None))
    ):
        errors.append(f'{title}: la celda tiene formato de fecha; cámbiela a formato de texto y escriba el dato.')
        return ''
    if data_type == 'e':
        errors.append(f'{title}: la celda tiene un error de Excel.')
        return ''
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer():
        text = str(int(value))
        # A "00000000" number format is what the user sees: the leading zeros are faithful.
        number_format = getattr(cell, 'number_format', '') or ''
        return text.zfill(len(number_format)) if re.fullmatch(r'0+', number_format) else text
    errors.append(f'{title}: el valor no es un texto válido.')
    return ''


def _read_row(number: int, cells: dict, pad_dni: bool) -> Row:
    row = Row(number)
    errors = row.errors
    for name, cell in cells.items():
        setattr(row, name, _cell_text(cell, COLUMN_TITLES[name], errors))

    dni_cell = cells['dni']
    numeric = dni_cell is not None and isinstance(dni_cell.value, (int, float))
    failed = any(e.startswith('DNI:') for e in errors)
    if numeric and len(row.dni) == DNI_LENGTH - 1:
        if pad_dni:
            row.dni = row.dni.zfill(DNI_LENGTH)
        else:
            errors.append(
                'DNI: está guardado como número y tiene 7 dígitos (Excel quita el cero inicial). '
                'Formatee la columna como texto y corríjalo, o use --pad-dni.'
            )
            failed = True
            row.dni = ''
    if not failed:
        if not row.dni:
            errors.append('DNI: está vacío.')
        elif not re.fullmatch(rf'[0-9]{{{DNI_LENGTH}}}', row.dni):
            errors.append(f'DNI: debe tener exactamente {DNI_LENGTH} dígitos.')
            row.dni = ''

    if not any(e.startswith(f"{COLUMN_TITLES['name']}:") for e in errors):
        if not row.name:
            errors.append('APELLIDOS Y NOMBRES: está vacío.')
        elif not any(ch.isalpha() for ch in row.name):
            errors.append('APELLIDOS Y NOMBRES: no contiene letras.')

    for attr, model_field in (('badge', 'numero_fotocheck'), ('name', 'apellidos_nombres'), ('position', 'puesto')):
        limit = Personal._meta.get_field(model_field).max_length
        if len(getattr(row, attr)) > limit:
            errors.append(f'{COLUMN_TITLES[attr]}: supera los {limit} caracteres.')
            setattr(row, attr, '')
    return row


def _find_header(rows_iter) -> tuple[int, dict]:
    """``(header row number, field -> column index)``; consumes the iterator up to the header."""
    partial: set = set()
    for number, cells in enumerate(rows_iter, start=1):
        labels = [normalize_label(c.value) for c in cells]
        mapping: dict = {}
        repeated: set = set()
        for column, label in enumerate(labels):
            for name, aliases in HEADERS.items():
                if label in aliases:
                    if name in mapping:
                        repeated.add(name)
                    mapping.setdefault(name, column)
        if all(name in mapping for name in REQUIRED):
            if any(label in _SPLIT_SURNAMES for label in labels):
                raise PersonnelLoadError(
                    'Los apellidos y los nombres están en columnas separadas. '
                    'Use una sola columna «APELLIDOS Y NOMBRES».'
                )
            if repeated:
                titles = ', '.join(sorted(COLUMN_TITLES[n] for n in repeated))
                raise PersonnelLoadError(f'Hay más de una columna para: {titles}. Deje solo una.')
            return number, mapping
        if len(mapping) > len(partial):
            partial = set(mapping)
        if number >= HEADER_SCAN_ROWS:
            break
    missing = ', '.join(COLUMN_TITLES[n] for n in REQUIRED if n not in partial) or 'DNI, APELLIDOS Y NOMBRES'
    raise PersonnelLoadError(
        f'No se encontró la columna obligatoria: {missing} (se busca en las primeras {HEADER_SCAN_ROWS} filas).'
    )


def _parse_sheet(ws, pad_dni: bool) -> list:
    ws.reset_dimensions()       # the declared dimension of a read-only sheet cannot be trusted
    rows_iter = ws.iter_rows(max_col=MAX_COLUMNS)
    header_row, mapping = _find_header(rows_iter)

    rows: list = []
    blank_run = 0
    for number, cells in enumerate(rows_iter, start=header_row + 1):
        picked = {
            name: (cells[mapping[name]] if name in mapping and mapping[name] < len(cells) else None)
            for name in HEADERS
        }
        if all(c is None or c.value is None or str(c.value).strip() == '' for c in picked.values()):
            blank_run += 1
            if blank_run >= MAX_CONSECUTIVE_BLANK_ROWS:
                break
            continue
        blank_run = 0
        if len(rows) >= MAX_DATA_ROWS:
            raise PersonnelLoadError(f'El archivo supera el máximo de {MAX_DATA_ROWS} filas de datos.')
        rows.append(_read_row(number, picked, pad_dni))
    return rows


def _mark_repeated(rows: list, attr: str, title: str) -> None:
    seen: dict = {}
    for row in rows:
        value = getattr(row, attr).casefold()
        if value:
            seen.setdefault(value, []).append(row)
    for group in seen.values():
        if len(group) > 1:
            numbers = ', '.join(str(r.number) for r in group[:10]) + (', …' if len(group) > 10 else '')
            for row in group:
                row.errors.append(f'{title}: repetido en el archivo (filas {numbers}).')


def read_rows(path: Path, *, sheet: str | None = None, pad_dni: bool = False) -> list:
    """Validate the file and return its rows, each with its own problems."""
    if not path.is_file():
        raise PersonnelLoadError('El archivo indicado no existe.')
    with path.open('rb') as handle:
        upload = io.BytesIO(handle.read(MAX_UPLOAD_BYTES + 1))
    upload.name = path.name
    try:
        data, _name = inspect_upload(upload)        # extension, size, zip bomb, macros, DTD
    except ImportFileError as exc:
        raise PersonnelLoadError(exc.message) from None

    # openpyxl warnings quote cell values (e.g. the number of a date-formatted DNI) and a read-only
    # sheet is parsed while it is iterated: silence them from the opening to the last row.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        try:
            # data_only=False so that formulas are detected and rejected; openpyxl never evaluates them.
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
            try:
                if sheet is None:
                    worksheet = workbook.worksheets[0]
                else:
                    wanted = normalize_label(sheet)
                    worksheet = next((ws for ws in workbook.worksheets if normalize_label(ws.title) == wanted), None)
                    if worksheet is None:
                        raise PersonnelLoadError('El libro no tiene la hoja indicada en --sheet.')
                rows = _parse_sheet(worksheet, pad_dni)
            finally:
                workbook.close()
        except PersonnelLoadError:
            raise
        except Exception as exc:  # openpyxl/zip raise many types on hostile input
            # Only the type: messages can quote cell content.
            logger.warning('core.site_personnel.parse_failed', extra={'error_type': type(exc).__name__})
            raise PersonnelLoadError('El archivo no es un libro de Excel (.xlsx) válido.') from None

    if not rows:
        raise PersonnelLoadError('La hoja no tiene filas de datos.')
    _mark_repeated(rows, 'dni', 'DNI')
    _mark_repeated(rows, 'badge', 'FOTOCHECK')
    return rows


# ---------------------------------------------------------------------------
# Planning and applying
# ---------------------------------------------------------------------------

def _words(value: str) -> list:
    return sorted(normalize_label(value).split())


def _plan_existing(row: Row, person: Personal, project, overwrite_badge: bool) -> tuple[Outcome, dict]:
    outcome = Outcome(row.number, UNCHANGED)
    if person.estado == 'CESADO':
        outcome.action = TERMINATED
        return outcome, {}

    changes: dict = {}
    if _words(row.name) != _words(person.apellidos_nombres):
        outcome.differences.append('APELLIDOS Y NOMBRES (verifique que el DNI sea correcto)')
    if row.badge:
        current = person.numero_fotocheck.strip()
        if not current or (overwrite_badge and current.casefold() != row.badge.casefold()):
            changes['numero_fotocheck'] = row.badge
        elif current.casefold() != row.badge.casefold():
            outcome.differences.append('FOTOCHECK')
    if row.position:
        if not person.puesto.strip():
            changes['puesto'] = row.position
        elif normalize_label(row.position) != normalize_label(person.puesto):
            outcome.differences.append('CARGO')
    if project is not None:
        if person.proyecto_id is None:
            changes['proyecto'] = project
        elif person.proyecto_id != project.pk:
            outcome.differences.append('PROYECTO')
    if changes:
        outcome.action = COMPLETE
    return outcome, changes


def load_site_personnel(
    rows: list, *, project=None, overwrite_badge: bool = False, dry_run: bool = False, skip_invalid: bool = False,
) -> LoadResult:
    """
    Plan and (unless ``dry_run``) apply the rows in ONE transaction, keyed by DNI.

    A rejected row blocks the whole load unless ``skip_invalid``. Running the same rows again
    changes nothing.
    """
    with transaction.atomic():
        queryset = Personal.objects.filter(dni__in=[r.dni for r in rows if r.dni])
        if not dry_run:
            queryset = queryset.select_for_update()
        existing = {p.dni: p for p in queryset}

        badge_owners: dict = {}
        for dni, badge in Personal.objects.exclude(numero_fotocheck='').values_list('dni', 'numero_fotocheck'):
            badge_owners.setdefault(badge.strip().casefold(), set()).add(dni)

        plan = []
        for row in rows:
            person = existing.get(row.dni)
            if row.badge and not row.errors:
                own = person.numero_fotocheck.strip().casefold() if person else ''
                key = row.badge.casefold()
                if key != own and badge_owners.get(key, set()) - {row.dni}:
                    row.errors.append('FOTOCHECK: ya está asignado a otro trabajador.')
            if row.errors:
                plan.append((row, Outcome(row.number, REJECTED, errors=list(row.errors)), None, {}))
            elif person is None:
                plan.append((row, Outcome(row.number, CREATE), None, {}))
            else:
                outcome, changes = _plan_existing(row, person, project, overwrite_badge)
                plan.append((row, outcome, person, changes))

        rejected = any(outcome.action == REJECTED for _row, outcome, _person, _changes in plan)
        apply = not dry_run and (skip_invalid or not rejected)
        if apply:
            for row, outcome, person, changes in plan:
                if outcome.action == CREATE:
                    Personal.objects.create(
                        dni=row.dni, apellidos_nombres=row.name, numero_fotocheck=row.badge,
                        puesto=row.position, estado='ACTIVO', proyecto=project,
                    )
                elif outcome.action == COMPLETE:
                    for attr, value in changes.items():
                        setattr(person, attr, value)
                    person.save(update_fields=[*changes, 'updated_at'])

    result = LoadResult([outcome for _row, outcome, _person, _changes in plan], applied=apply)
    logger.info(
        'core.site_personnel.load',
        extra={
            'dry_run': dry_run, 'applied': apply, 'rows': len(rows),
            'created_rows': result.count(CREATE), 'completed_rows': result.count(COMPLETE),
            'rejected_rows': result.count(REJECTED),
        },
    )
    return result
