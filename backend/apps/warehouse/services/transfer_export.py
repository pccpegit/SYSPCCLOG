"""
Excel of the transfers (SYSPCC-047): one row per line, with who did each step. It is the trace of
what was written off, which leaves no stock movement.
"""
from openpyxl import Workbook
from openpyxl.styles import Font
from django.utils import timezone

from apps.core.utils.excel import sanitize_excel_value, truncate_for_export
from apps.warehouse.models import WarehouseTransferItem
from apps.warehouse.services.exports import DATE_FORMAT, TRUNCATED_EXPORT_WARNING

HEADERS = [
    'N° de traslado', 'N° de guía', 'Almacén de origen', 'Almacén de destino', 'Estado',
    'Fecha de envío', 'Fecha de recepción', 'Fecha de anulación', 'Fecha de conciliación',
    'Código', 'Descripción', 'Unidad', 'Enviado', 'Recibido', 'Diferencia', 'Conciliación',
    'Observaciones', 'Nota de la diferencia', 'Nota de la línea', 'Nota de la conciliación',
    'Motivo de anulación', 'Enviado por', 'Recibido por', 'Anulado por', 'Conciliado por',
]
_DATE_COLUMNS = (6, 7, 8, 9)


def _name(user) -> str:
    return (user.get_full_name() or user.username) if user else ''


def _day(moment):
    return timezone.localtime(moment).date() if moment else None


def _row(line) -> list:
    transfer = line.transfer
    received = line.quantity_received
    return [
        transfer.transfer_number, transfer.out_group.internal_guide_number,
        transfer.origin.name, transfer.destination.name, transfer.get_status_display(),
        transfer.out_group.movement_date, transfer.reception_date,
        _day(transfer.cancelled_at), _day(transfer.resolved_at),
        line.inventory.product_code, line.inventory.description, line.inventory.unit,
        float(line.quantity_sent),
        None if received is None else float(received),
        None if received is None else float(line.quantity_sent - received),
        transfer.get_resolution_display() if transfer.resolution else '',
        transfer.notes, transfer.difference_note, line.line_note, transfer.resolution_note,
        transfer.cancel_reason, _name(transfer.created_by), _name(transfer.received_by),
        _name(transfer.cancelled_by), _name(transfer.resolved_by),
    ]


def build_transfers_workbook(transfers) -> tuple:
    """``(workbook, rows)`` of the lines of ``transfers`` (a scoped and ordered queryset)."""
    position = {pk: index for index, pk in enumerate(transfers.values_list('pk', flat=True))}
    lines = (
        WarehouseTransferItem.objects
        .filter(transfer_id__in=transfers.order_by().values('pk'))
        .select_related(
            'inventory', 'transfer__origin', 'transfer__destination', 'transfer__out_group',
            'transfer__created_by', 'transfer__received_by', 'transfer__cancelled_by',
            'transfer__resolved_by',
        )
        .order_by('-transfer__created_at', '-transfer_id', 'pk')
    )
    lines, truncated = truncate_for_export(lines)
    lines = sorted(lines, key=lambda line: (position[line.transfer_id], line.pk))

    wb = Workbook()
    ws = wb.active
    ws.title = 'Traslados'
    if truncated:
        ws.append([TRUNCATED_EXPORT_WARNING])
    ws.append(HEADERS)
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    ws.freeze_panes = f'A{ws.max_row + 1}'
    for line in lines:
        ws.append([sanitize_excel_value(value) for value in _row(line)])
        for column in _DATE_COLUMNS:
            ws.cell(row=ws.max_row, column=column).number_format = DATE_FORMAT
    return wb, len(lines)
