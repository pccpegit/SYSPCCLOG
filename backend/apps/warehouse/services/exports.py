"""
Excel exports in the layout of the real workbook "INVENTARIO PCC - ALM" (SYSPCC-025).

Sheets and headers (written as values, never formulas):

* ``RESUMEN DE MOVIMIENTO``: N° | ITEM | DESCRIPCION | UOM | INV. INICIAL | INGRESOS |
  EGRESOS | STOCK ACTUAL | LOCACIÓN | OBSERVACIÓN | PROYECTO
* ``INGRESOS``: N° | FECHA | TAG | ITEM | DESCRIPCIÓN | CANTIDAD INGRESADA | UOM |
  LOCACIÓN | PO | GUÍA DE REMISIÓN | TRANSFERENCIA INTERNA | OBSERVACIÓN
* ``EGRESOS``: N° | Nª VALE | FECHA | ITEM | DESCRIPCIÓN | CANTIDAD A EGRESAR | LOCACIÓN |
  TRANSFERENCIA INTERNA | USUARIO/ DESTINO | OBSERVACIÓN

The last column of every sheet is the warehouse (SYSPCC-046); the importer ignores it. The
exported workbook can be re-imported by the importer. Every free-text value
goes through ``sanitize_excel_value`` (formula-injection defence). When a sheet is
cut at ``MAX_EXPORT_ROWS`` a warning row is written as the first row, following the
precedent of the other warehouse exports (header detection must therefore scan the
first rows instead of assuming row 1).
"""
from openpyxl import Workbook
from openpyxl.styles import Font

from apps.core.enums import WarehouseKindChoices, WarehouseOriginChoices
from apps.core.utils.excel import sanitize_excel_value, truncate_for_export
from apps.warehouse.services import kardex
from apps.warehouse.services import site_locations
from apps.warehouse.services import transfer_links
from apps.warehouse.services.warehouse_labels import scope_label, warehouse_name, warehouse_of

SUMMARY_SHEET = 'RESUMEN DE MOVIMIENTO'
ENTRIES_SHEET = 'INGRESOS'
EXITS_SHEET = 'EGRESOS'

SUMMARY_HEADERS = [
    'N°', 'ITEM', 'DESCRIPCION', 'UOM', 'INV. INICIAL', 'INGRESOS', 'EGRESOS',
    'STOCK ACTUAL', 'LOCACIÓN', 'OBSERVACIÓN', 'PROYECTO', 'ALMACÉN', 'UBICACIÓN EN OBRA',
]
ENTRIES_HEADERS = [
    'N°', 'FECHA', 'TAG', 'ITEM', 'DESCRIPCIÓN', 'CANTIDAD INGRESADA', 'UOM',
    'LOCACIÓN', 'PO', 'GUÍA DE REMISIÓN', 'TRANSFERENCIA INTERNA', 'OBSERVACIÓN', 'ALMACÉN',
    'UBICACIÓN EN OBRA',
]
EXITS_HEADERS = [
    'N°', 'Nª VALE', 'FECHA', 'ITEM', 'DESCRIPCIÓN', 'CANTIDAD A EGRESAR', 'LOCACIÓN',
    'TRANSFERENCIA INTERNA', 'USUARIO/ DESTINO', 'OBSERVACIÓN', 'ALMACÉN',
    'UBICACIÓN EN OBRA',
]

XLSX_CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
DATE_FORMAT = 'dd/mm/yyyy'

TRANSFER_COLUMNS = (
    ('TRASLADOS ENVIADOS (EN EGRESOS)', 'transfers_sent'),
    ('TRASLADOS RECIBIDOS (EN INGRESOS)', 'transfers_received'),
    ('DEVUELTO DE TRASLADOS (EN INGRESOS)', 'transfers_returned'),
)

# One wording for every truncated warehouse export (first row of the sheet, before the header).
TRUNCATED_EXPORT_WARNING = (
    'ADVERTENCIA: la exportación se truncó. Aplique filtros adicionales para ver el resto.'
)


def _clean(values):
    return [sanitize_excel_value(v) for v in values]


def _start_sheet(ws, headers, truncated: bool):
    if truncated:
        ws.append([TRUNCATED_EXPORT_WARNING])
    ws.append(headers)
    header_row = 2 if truncated else 1
    bold = Font(bold=True)
    for cell in ws[header_row]:
        cell.font = bold
    ws.freeze_panes = f'A{header_row + 1}'  # a string: ws.cell() would create a blank row


def _movement_note(mv, link=None) -> str:
    note = mv.notes or (mv.group.notes if mv.group_id and mv.group else '')
    if link is None:
        return note
    # A transfer between warehouses is named first: it is neither a purchase nor consumption.
    return f'{link.describe()}. {note}' if note else link.describe()


def build_summary_sheet(
    ws, items, *, truncated: bool = False, with_location: bool = True, warehouses=None,
    date_from=None, date_to=None,
):
    """``warehouses`` is the read scope the figures add up (``None``: everything)."""
    ws.title = SUMMARY_SHEET
    rows = kardex.summary_rows(
        items, warehouses=warehouses, with_location=with_location,
        date_from=date_from, date_to=date_to,
    )
    # Transfers are inside INGRESOS / EGRESOS: when there are any, extra columns say how much.
    extra = [
        (header, key) for header, key in TRANSFER_COLUMNS if any(row[key] for row in rows)
    ]
    _start_sheet(ws, SUMMARY_HEADERS + [header for header, _key in extra], truncated)
    label = scope_label(warehouses)
    source = site_locations.location_source(warehouses)
    for n, row in enumerate(rows, start=1):
        central, site = _location_cells(source, row['scope_location'])
        ws.append(_clean([
            n,
            row['product_code'],
            row['description'],
            row['unit'],
            row['initial_stock'],
            row['entries'],
            row['exits'],
            row['closing_stock'],
            central,
            row['observation'],
            row['project_name'],
            label,
            site,
            *(row[key] for _header, key in extra),
        ]))


def _location_cells(source: str, location: str) -> tuple:
    """
    ``(LOCACIÓN, UBICACIÓN EN OBRA)``. LOCACIÓN is what the importer reads as a position of the
    Central, so the free text of a store never goes there (re-importing would propose it).
    """
    return ('', location) if source == site_locations.SOURCE_SITE else (location, '')


def _with_warehouses(movements, with_location: bool):
    """
    ``(movement, warehouse name, LOCACIÓN, UBICACIÓN EN OBRA, OBSERVACIÓN)`` of each row: the
    location is the one of the warehouse of the row.
    """
    movements = list(movements)
    links = transfer_links.links_for_groups(mv.group_id for mv in movements)
    cache: dict = {}
    warehouses = [warehouse_of(mv, cache) for mv in movements]
    stores = {
        w.pk: w for w in warehouses if w is not None and w.kind != WarehouseKindChoices.CENTRAL
    }
    texts = site_locations.site_locations_by_key(
        list(stores.values()), {mv.inventory_id for mv in movements},
    )
    for mv, warehouse in zip(movements, warehouses):
        if warehouse is not None:
            source = site_locations.location_source([warehouse])
        elif mv.warehouse == WarehouseOriginChoices.CENTRAL:
            source = site_locations.SOURCE_CENTRAL
        else:
            source = site_locations.SOURCE_NONE
        location = site_locations.shown_location(
            source, mv.inventory,
            site_text=texts.get((mv.inventory_id, warehouse.pk), '') if warehouse else '',
            show_central=with_location,
        )
        yield (
            mv, warehouse_name(mv, cache), *_location_cells(source, location),
            _movement_note(mv, links.get(mv.group_id)),
        )


def build_entries_sheet(ws, movements, *, truncated: bool = False, with_location: bool = True):
    ws.title = ENTRIES_SHEET
    _start_sheet(ws, ENTRIES_HEADERS, truncated)
    rows = _with_warehouses(movements, with_location)
    for n, (mv, warehouse, location, site, note) in enumerate(rows, start=1):
        ws.append(_clean([
            n,
            mv.movement_date,
            mv.tag,
            mv.inventory.product_code,
            mv.inventory.description,
            float(mv.quantity),
            mv.inventory.unit,
            location,
            mv.po_number,
            mv.guide_number,
            mv.internal_transfer,
            note,
            warehouse,
            site,
        ]))
        ws.cell(row=ws.max_row, column=2).number_format = DATE_FORMAT


def build_exits_sheet(ws, movements, *, truncated: bool = False, with_location: bool = True):
    ws.title = EXITS_SHEET
    _start_sheet(ws, EXITS_HEADERS, truncated)
    rows = _with_warehouses(movements, with_location)
    for n, (mv, warehouse, location, site, note) in enumerate(rows, start=1):
        ws.append(_clean([
            n,
            mv.voucher_number,
            mv.movement_date,
            mv.inventory.product_code,
            mv.inventory.description,
            float(mv.quantity),
            location,
            mv.internal_transfer,
            mv.destination_detail,
            note,
            warehouse,
            site,
        ]))
        ws.cell(row=ws.max_row, column=3).number_format = DATE_FORMAT


def split_movements(qs, *, initial_loads_in_entries: bool = False):
    """
    (entries, exits) querysets from a movement queryset.

    One rule for the initial load: it is written to INGRESOS unless the INV. INICIAL column
    of the same workbook already carries it (``initial_loads_in_entries=False``). The caller
    passes ``kardex.initial_loads_count_as_entries(date_from)`` when the workbook has a
    summary sheet, and ``True`` when it has none (movements-only export), so the movement
    sheets plus INV. INICIAL always add up to the stock and the file can be re-imported
    without losing units.
    """
    base = qs.select_related('inventory', 'group', 'warehouse_obj')
    entries = base.filter(kardex.IN_Q)
    if not initial_loads_in_entries:
        entries = entries.exclude(kardex.INITIAL_Q)
    exits = base.filter(kardex.OUT_Q)
    order = ('movement_date', 'pk')
    return entries.order_by(*order), exits.order_by(*order)


def build_summary_workbook(
    items_qs, *, movements_qs=None, date_from=None, date_to=None, with_location=True,
    warehouses=None,
) -> Workbook:
    """
    Workbook with ``RESUMEN DE MOVIMIENTO`` and, when ``movements_qs`` is given,
    the ``INGRESOS`` and ``EGRESOS`` sheets for those movements.

    ``date_from`` is the window the summary was computed with: it decides whether the
    initial loads are INGRESOS of the period or part of INV. INICIAL (see
    ``kardex.initial_loads_count_as_entries``).
    """
    wb = Workbook()
    items, truncated = truncate_for_export(items_qs)
    build_summary_sheet(
        wb.active, items, truncated=truncated, with_location=with_location, warehouses=warehouses,
        date_from=date_from, date_to=date_to,
    )
    if movements_qs is not None:
        entries_qs, exits_qs = split_movements(
            movements_qs, initial_loads_in_entries=kardex.initial_loads_count_as_entries(date_from),
        )
        entries, e_trunc = truncate_for_export(entries_qs)
        exits, x_trunc = truncate_for_export(exits_qs)
        build_entries_sheet(wb.create_sheet(), entries, truncated=e_trunc, with_location=with_location)
        build_exits_sheet(wb.create_sheet(), exits, truncated=x_trunc, with_location=with_location)
    return wb


def build_movements_workbook(movements_qs, *, with_location=True) -> Workbook:
    """
    Workbook with only ``INGRESOS`` and ``EGRESOS`` (movements export, layout excel_pcc).
    There is no INV. INICIAL column here, so the initial loads are written as entries.
    """
    wb = Workbook()
    entries_qs, exits_qs = split_movements(movements_qs, initial_loads_in_entries=True)
    entries, e_trunc = truncate_for_export(entries_qs)
    exits, x_trunc = truncate_for_export(exits_qs)
    build_entries_sheet(wb.active, entries, truncated=e_trunc, with_location=with_location)
    build_exits_sheet(wb.create_sheet(), exits, truncated=x_trunc, with_location=with_location)
    return wb
