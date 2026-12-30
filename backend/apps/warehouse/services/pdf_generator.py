"""
PDF generator for warehouse movement vouchers (vales de ingreso/egreso).
Uses ReportLab to produce clean, professional PDF documents.
"""
import io
import logging
import os
from datetime import datetime
from xml.sax.saxutils import escape as _xml_escape

from django.conf import settings

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

from apps.warehouse.services import transfer_links
from apps.warehouse.services.dates import operational_date_label
from apps.warehouse.services.warehouse_labels import document_folder_root, warehouse_name


# User-facing wording must match the UI and ``apps.core.enums`` labels (Ingreso/Egreso, with accents).
SOURCE_LABELS = {
    'PURCHASE': 'Compra',
    'RETURN': 'Devolución',
    'TRANSFER_IN': 'Transferencia interna (entre pisos)',
    'INITIAL_LOAD': 'Carga inicial',
    'ADJUSTMENT': 'Ajuste de inventario',
}

DEST_LABELS = {
    'PROJECT': 'Proyecto / Obra',
    'DEPARTMENT': 'Área / Departamento',
    'EMPLOYEE': 'Colaborador',
    'TRANSFER_OUT': 'Transferencia saliente',
    'WAREHOUSE': 'Almacén',
    'ADJUSTMENT': 'Ajuste de inventario',
}

COMPANY_TAGLINE = 'Proyectos, Construcción & Comisionamiento'

logger = logging.getLogger(__name__)


def generate_movement_pdf(movement) -> bytes:
    """
    Generate a PDF voucher for an InventoryMovement.
    Returns the PDF content as bytes.
    """
    link = transfer_links.link_for_group(movement.group_id)
    if link and link.kind == transfer_links.SENT:
        return generate_transfer_guide_pdf(link.transfer)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
    )

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        'DocTitle',
        parent=styles['Title'],
        fontSize=16,
        spaceAfter=2 * mm,
    ))
    styles.add(ParagraphStyle(
        'DocSubtitle',
        parent=styles['Normal'],
        fontSize=10,
        textColor=colors.grey,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        'FieldLabel',
        parent=styles['Normal'],
        fontSize=8,
        textColor=colors.Color(0.4, 0.4, 0.4),
    ))
    styles.add(ParagraphStyle(
        'FieldValue',
        parent=styles['Normal'],
        fontSize=10,
        leading=14,
    ))
    styles.add(ParagraphStyle(
        'SmallCenter',
        parent=styles['Normal'],
        fontSize=8,
        alignment=TA_CENTER,
        textColor=colors.Color(0.5, 0.5, 0.5),
    ))

    elements = []
    is_entry = movement.movement_type == 'ENTRY'
    doc_type = 'VALE DE INGRESO' if is_entry else 'VALE DE EGRESO'

    # ── Header ────────────────────────────────────────────────────────────
    logo_path = os.path.join(settings.BASE_DIR, 'static', 'images', 'pcc_logo.png')
    if os.path.exists(logo_path):
        logo = Image(logo_path, width=30 * mm, height=15 * mm, kind='proportional')
        header_data = [[
            logo,
            Paragraph(
                '<b>PCC S.A.C.</b><br/>'
                '<font size="8" color="#888888">Proyectos, Construcción &amp; Comisionamiento</font>',
                ParagraphStyle('HeaderText', parent=styles['Normal'], fontSize=14, leading=18),
            ),
        ]]
        header_table = Table(header_data, colWidths=[35 * mm, doc.width - 35 * mm])
        header_table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (0, 0), 0),
        ]))
        elements.append(header_table)
    else:
        elements.append(Paragraph('PCC S.A.C.', styles['DocTitle']))
        elements.append(Paragraph(
            COMPANY_TAGLINE,
            styles['DocSubtitle'],
        ))
    elements.append(Spacer(1, 6 * mm))

    # ── Document title & number ───────────────────────────────────────────
    title_data = [
        [
            Paragraph(f'<b>{doc_type}</b>', ParagraphStyle(
                'TitleLeft', parent=styles['Normal'], fontSize=14,
            )),
            Paragraph(
                f'<b>{_esc(movement.movement_number)}</b>',
                ParagraphStyle('TitleRight', parent=styles['Normal'],
                               fontSize=12, alignment=TA_RIGHT,
                               textColor=colors.Color(0.2, 0.2, 0.2)),
            ),
        ],
    ]
    title_table = Table(title_data, colWidths=[doc.width * 0.6, doc.width * 0.4])
    title_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.Color(0.1, 0.1, 0.1)),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
    ]))
    elements.append(title_table)
    elements.append(Spacer(1, 5 * mm))

    # ── Info block ────────────────────────────────────────────────────────
    # SYSPCC-025: the operational date, not the registration timestamp (same rule as the group vale).
    date_str = operational_date_label(movement.movement_date)
    wh_label = warehouse_name(movement)
    project_name = movement.project.name if movement.project else '-'

    info_rows = [
        [_field('Fecha', date_str, styles),
         _field('Almacén' if is_entry else 'Almacén de origen', wh_label, styles)],
        [_field('Proyecto', project_name, styles), ''],
    ]

    if is_entry:
        source = link.label if link else SOURCE_LABELS.get(movement.source_type, movement.source_type)
        info_rows[1][1] = _field('Origen', source, styles)
        info_rows.extend(_entry_document_rows(movement, styles))
        if link:
            info_rows.append(_transfer_row(link, styles))
    else:
        dest = DEST_LABELS.get(movement.destination_type, movement.destination_type)
        info_rows[1][1] = _field('Tipo de destino', dest, styles)
        if movement.destination_detail:
            info_rows.append([
                _field('Destino', movement.destination_detail, styles),
                _field('Solicitado por', movement.requested_by.get_full_name() if movement.requested_by else '-', styles),
            ])

    guide = movement.group.internal_guide_number if movement.group_id else None
    if not is_entry and guide:
        info_rows.append([_field('N° de guía', guide, styles), ''])

    if movement.voucher_number:
        info_rows.append([_field('N° de vale (físico)', movement.voucher_number, styles), ''])

    info_table = Table(info_rows, colWidths=[doc.width * 0.5, doc.width * 0.5])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 6 * mm))

    # ── Item table ────────────────────────────────────────────────────────
    item_header = ['Código', 'Descripción', 'Unidad', 'Cantidad']
    item_row = [
        movement.inventory.product_code,
        movement.inventory.description,
        movement.inventory.unit.capitalize(),
        _quantity(movement.quantity),
    ]

    item_table = Table(
        [item_header, item_row],
        colWidths=[doc.width * 0.18, doc.width * 0.42, doc.width * 0.18, doc.width * 0.22],
    )
    item_table.setStyle(TableStyle([
        # Header
        ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.12, 0.12, 0.12)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('TOPPADDING', (0, 0), (-1, 0), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        # Data
        ('FONTSIZE', (0, 1), (-1, -1), 10),
        ('TOPPADDING', (0, 1), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 10),
        ('BACKGROUND', (0, 1), (-1, -1), colors.Color(0.97, 0.97, 0.97)),
        # Alignment
        ('ALIGN', (3, 0), (3, -1), 'RIGHT'),
        # Grid
        ('GRID', (0, 0), (-1, -1), 0.5, colors.Color(0.85, 0.85, 0.85)),
        ('ROUNDEDCORNERS', [4, 4, 4, 4]),
    ]))
    elements.append(item_table)

    # ── Notes ─────────────────────────────────────────────────────────────
    if movement.notes:
        elements.append(Spacer(1, 5 * mm))
        elements.append(Paragraph(
            f'<b>Observaciones:</b> {_esc(movement.notes)}',
            ParagraphStyle('Notes', parent=styles['Normal'], fontSize=9,
                           textColor=colors.Color(0.3, 0.3, 0.3)),
        ))

    # ── Signature block ───────────────────────────────────────────────────
    elements.append(Spacer(1, 15 * mm))

    registered_name = movement.registered_by.get_full_name()
    authorized_name = movement.authorized_by.get_full_name() if movement.authorized_by else ''

    # Load signature images if they exist
    reg_sig = _get_signature_image(movement.registered_by)
    auth_sig = _get_signature_image(movement.authorized_by) if movement.authorized_by else ''

    sig_data = [
        [reg_sig, '', auth_sig],
        [
            '____________________',
            '____________________',
            '____________________',
        ],
        [
            Paragraph('<b>Entregó</b>', styles['SmallCenter']),
            Paragraph('<b>Recibió</b>', styles['SmallCenter']),
            Paragraph('<b>Autorizó</b>', styles['SmallCenter']),
        ],
        [
            Paragraph(_esc(registered_name), styles['SmallCenter']),
            Paragraph('', styles['SmallCenter']),
            Paragraph(_esc(authorized_name), styles['SmallCenter']),
        ],
    ]

    sig_table = Table(sig_data, colWidths=[doc.width / 3] * 3)
    sig_table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, 0), 'BOTTOM'),
        ('TOPPADDING', (0, 2), (-1, 2), 4),
        ('TOPPADDING', (0, 3), (-1, 3), 2),
    ]))
    elements.append(sig_table)

    # ── Footer ────────────────────────────────────────────────────────────
    elements.append(Spacer(1, 10 * mm))
    elements.append(Paragraph(
        f'Documento generado automáticamente por SYSPCC - {datetime.now().strftime("%d/%m/%Y %H:%M")}',
        ParagraphStyle('Footer', parent=styles['Normal'], fontSize=7,
                       alignment=TA_CENTER, textColor=colors.Color(0.6, 0.6, 0.6)),
    ))

    doc.build(elements)
    return buffer.getvalue()


def _get_signature_image(user):
    """Return a ReportLab Image of the user's signature, or empty string if none."""
    if not user or not user.signature:
        return ''
    try:
        # .open() works with any storage (filesystem or S3/Spaces); .path
        # raises NotImplementedError on object storage.
        with user.signature.open('rb') as signature_file:
            data = signature_file.read()
        return Image(io.BytesIO(data), width=40 * mm, height=15 * mm, kind='proportional')
    except FileNotFoundError:
        return ''
    except Exception:
        # Best-effort: a corrupt/unreadable signature file must not block PDF
        # generation for the movement voucher — fall back to no signature image.
        # No PII in the log (no user name/DNI), just that it happened.
        logger.warning('No se pudo cargar firma de usuario para el PDF', exc_info=True)
    return ''


def _quantity(value) -> str:
    """``10``, ``2.5``: no trailing zeros, which in es-PE read as thousands."""
    return format(value.normalize(), 'f')


def _esc(value) -> str:
    """
    Escape user data before it goes inside a ``Paragraph``.

    ReportLab parses a Paragraph's text as mini-markup. Unescaped, a vale number
    like ``<img src="http://host/a.png"/>`` makes the server open an outbound
    connection (blind SSRF) and an unclosed ``<b>`` raises ``ValueError`` so the
    PDF is never produced. Every value that comes from a user, an import or the
    database must go through here; only constant labels are written as markup.
    """
    return _xml_escape('' if value is None else str(value))


def _entry_document_rows(obj, styles):
    """
    Rows with the documents that back an entry: supplier + invoice, then delivery note (guía de
    remisión) and purchase order. ``obj`` is a ``MovementGroup`` or an ``InventoryMovement``; both
    carry the same fields. Empty references are left out so the vale does not print blank boxes.
    """
    rows = []
    if obj.supplier_name or obj.invoice_number:
        rows.append([
            _field('Proveedor', obj.supplier_name or '-', styles),
            _field('N° de factura', obj.invoice_number or '-', styles),
        ])
    if obj.guide_number or obj.po_number:
        rows.append([
            _field('Guía de remisión', obj.guide_number, styles) if obj.guide_number else '',
            _field('OC / PO', obj.po_number, styles) if obj.po_number else '',
        ])
    return rows


def _field(label, value, styles):
    """Helper to create a label+value block for the info table."""
    return Paragraph(
        f'<font size="8" color="#999999">{_esc(label)}</font><br/>'
        f'<font size="10"><b>{_esc(value)}</b></font>',
        styles['Normal'],
    )


def _transfer_row(link, styles) -> list:
    """N° of transfer and the other warehouse, for the entry vouchers of a transfer."""
    other = {
        transfer_links.RECEIVED: 'Almacén de origen',
        transfer_links.CANCELLED: 'Iba a',
        transfer_links.RETURNED: 'No llegó a',
    }.get(link.kind, 'Almacén de destino')
    return [
        _field('N° de traslado', link.transfer.transfer_number, styles),
        _field(other, link.counterpart.name, styles),
    ]


def generate_transfer_guide_pdf(transfer) -> bytes:
    """
    «Guía de traslado» (SYSPCC-047): the document that travels with the material, with the lines
    sent, both warehouses and the signatures of who delivers, carries and receives.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=15 * mm, bottomMargin=15 * mm,
    )
    styles = getSampleStyleSheet()
    normal = styles['Normal']
    center = ParagraphStyle('TCenter', parent=normal, fontSize=8, alignment=TA_CENTER)
    cell = ParagraphStyle('TCell', parent=normal, fontSize=9, leading=11)
    group = transfer.out_group

    elements = [
        Paragraph(f'<b>PCC S.A.C.</b><br/><font size="8">{_esc(COMPANY_TAGLINE)}</font>',
                  ParagraphStyle('THeader', parent=normal, fontSize=14, leading=18)),
        Spacer(1, 5 * mm),
    ]
    title = Table([[
        Paragraph('<b>GUÍA DE TRASLADO</b>', ParagraphStyle('TTitle', parent=normal, fontSize=14)),
        Paragraph(
            f'N° de guía <b>{_esc(group.internal_guide_number)}</b><br/>'
            f'<font size="9">Traslado {_esc(transfer.transfer_number)} · '
            f'Vale interno {_esc(group.group_number)}</font>',
            ParagraphStyle('TNumber', parent=normal, fontSize=12, leading=15, alignment=TA_RIGHT),
        ),
    ]], colWidths=[doc.width * 0.4, doc.width * 0.6])
    title.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.Color(0.1, 0.1, 0.1)),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
    ]))
    elements += [title, Spacer(1, 5 * mm)]

    info_rows = [
        [_field('Almacén de origen', transfer.origin.name, styles),
         _field('Almacén de destino', transfer.destination.name, styles)],
        [_field('Fecha de envío', operational_date_label(group.movement_date), styles),
         _field('Registrado por', transfer.created_by.get_full_name(), styles)],
    ]
    if transfer.request_id:     # SYSPCC-048: it is also the guide of the delivery
        rq = transfer.request
        info_rows.append([
            _field('N° de requerimiento', rq.rq_number, styles),
            _field('Solicitado por', rq.requested_by.get_full_name(), styles),
        ])
    info = Table(info_rows, colWidths=[doc.width * 0.5] * 2)
    info.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    elements += [info, Spacer(1, 5 * mm)]

    if transfer.status == 'CANCELLED':
        elements += [
            Paragraph(
                '<b>TRASLADO ANULADO. Esta guía no autoriza el traslado de material.</b>',
                ParagraphStyle('TCancelled', parent=normal, fontSize=11, textColor=colors.red),
            ),
            Spacer(1, 4 * mm),
        ]

    rows = [['#', 'Código', 'Descripción', 'Unidad', 'Cantidad enviada']]
    for number, line in enumerate(transfer.items.select_related('inventory').order_by('pk'), start=1):
        rows.append([
            str(number),
            Paragraph(_esc(line.inventory.product_code), cell),
            Paragraph(_esc(line.inventory.description), cell),
            line.inventory.unit.capitalize(),
            _quantity(line.quantity_sent),
        ])
    table = Table(
        rows, repeatRows=1,
        colWidths=[doc.width * w for w in (0.05, 0.17, 0.45, 0.13, 0.20)],
    )
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.12, 0.12, 0.12)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (4, 0), (4, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.Color(0.85, 0.85, 0.85)),
    ]))
    elements.append(table)

    if transfer.notes:
        elements += [
            Spacer(1, 5 * mm),
            Paragraph(f'<b>Observaciones:</b> {_esc(transfer.notes)}', cell),
        ]

    signatures = Table([
        [_get_signature_image(transfer.created_by), '', ''],
        ['____________________'] * 3,
        [
            Paragraph(f'<b>{label}</b>', center)
            for label in ('Entregado por', 'Transportado por', 'Recibido por')
        ],
        [Paragraph(_esc(transfer.created_by.get_full_name()), center), '', ''],
        [Paragraph('Nombre, DNI y firma', center)] * 3,
    ], colWidths=[doc.width / 3] * 3)
    signatures.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, 0), 'BOTTOM'),
    ]))
    elements += [
        Spacer(1, 18 * mm), signatures, Spacer(1, 10 * mm),
        Paragraph(
            f'Documento generado automáticamente por SYSPCC - {datetime.now().strftime("%d/%m/%Y %H:%M")}'
            '<br/>Documento interno; no reemplaza la guía de remisión electrónica.',
            ParagraphStyle('TFooter', parent=center, fontSize=7,
                           textColor=colors.Color(0.5, 0.5, 0.5)),
        ),
    ]
    doc.build(elements)
    return buffer.getvalue()


def get_movement_filename(movement) -> str:
    """
    Generate a descriptive filename for the movement PDF.
    E.g. "ENT-2026-0001_2026-04-13_Cemento-Portland-Tipo-I.pdf"
    """
    date_str = movement.created_at.strftime('%Y-%m-%d')
    desc = movement.inventory.description[:40]
    # Make filename safe
    safe_desc = ''.join(c if c.isalnum() or c in ' -_' else '' for c in desc)
    safe_desc = safe_desc.strip().replace(' ', '-')
    return f'{movement.movement_number}_{date_str}_{safe_desc}.pdf'


def get_month_folder(movement) -> str:
    """
    Return the OneDrive folder path for this movement.
    Structure:
      Documentos/SYSPCC-Almacen/2026-04 Abril/Entradas          (Almacén Central)
      Documentos/SYSPCC-Almacen/Almacenes/<code>/2026-04 Abril/Entradas   (any other)
    """
    MONTH_NAMES = {
        1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
        5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
        9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre',
    }
    dt = movement.created_at
    month_name = MONTH_NAMES.get(dt.month, '')
    type_folder = 'Entradas' if movement.movement_type == 'ENTRY' else 'Salidas'
    return f'{document_folder_root(movement)}/{dt.year}-{dt.month:02d} {month_name}/{type_folder}'


# ---------------------------------------------------------------------------
# Multi-item group PDF
# ---------------------------------------------------------------------------

def generate_group_pdf(group) -> bytes:
    """
    Generate a PDF voucher for a MovementGroup (one or more items).
    Returns the PDF content as bytes.
    The group must have its 'movements' and 'movements__inventory' prefetched
    or they will be fetched lazily.
    """
    link = transfer_links.link_for_group(group.pk)
    if link and link.kind == transfer_links.SENT:
        return generate_transfer_guide_pdf(link.transfer)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
    )

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        'GroupDocTitle',
        parent=styles['Title'],
        fontSize=16,
        spaceAfter=2 * mm,
    ))
    styles.add(ParagraphStyle(
        'GroupDocSubtitle',
        parent=styles['Normal'],
        fontSize=10,
        textColor=colors.grey,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        'GroupSmallCenter',
        parent=styles['Normal'],
        fontSize=8,
        alignment=TA_CENTER,
        textColor=colors.Color(0.5, 0.5, 0.5),
    ))

    elements = []
    is_entry = group.movement_type == 'ENTRY'
    doc_type = 'VALE DE INGRESO' if is_entry else 'VALE DE EGRESO'

    # ── Header ────────────────────────────────────────────────────────────
    logo_path = os.path.join(settings.BASE_DIR, 'static', 'images', 'pcc_logo.png')
    if os.path.exists(logo_path):
        logo = Image(logo_path, width=30 * mm, height=15 * mm, kind='proportional')
        header_data = [[
            logo,
            Paragraph(
                '<b>PCC S.A.C.</b><br/>'
                '<font size="8" color="#888888">Proyectos, Construcción &amp; Comisionamiento</font>',
                ParagraphStyle('GHeaderText', parent=styles['Normal'], fontSize=14, leading=18),
            ),
        ]]
        header_table = Table(header_data, colWidths=[35 * mm, doc.width - 35 * mm])
        header_table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (0, 0), 0),
        ]))
        elements.append(header_table)
    else:
        elements.append(Paragraph('PCC S.A.C.', styles['GroupDocTitle']))
        elements.append(Paragraph(
            COMPANY_TAGLINE,
            styles['GroupDocSubtitle'],
        ))
    elements.append(Spacer(1, 6 * mm))

    # ── Document title & number ───────────────────────────────────────────
    title_right_style = ParagraphStyle(
        'GTitleRight', parent=styles['Normal'], fontSize=12, alignment=TA_RIGHT,
        textColor=colors.Color(0.2, 0.2, 0.2),
    )
    if not is_entry and group.internal_guide_number:
        # SYSPCC-041: the automatic guide leads; the internal vale number goes below it.
        title_right = Paragraph(
            f'N° de guía <b>{_esc(group.internal_guide_number)}</b><br/>'
            f'<font size="9">Vale interno {_esc(group.group_number)}</font>',
            ParagraphStyle('GTitleRightGuide', parent=title_right_style, leading=15),
        )
    else:
        title_right = Paragraph(f'<b>{_esc(group.group_number)}</b>', title_right_style)
    title_data = [[
        Paragraph(f'<b>{doc_type}</b>', ParagraphStyle(
            'GTitleLeft', parent=styles['Normal'], fontSize=14,
        )),
        title_right,
    ]]
    title_table = Table(title_data, colWidths=[doc.width * 0.6, doc.width * 0.4])
    title_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.Color(0.1, 0.1, 0.1)),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
    ]))
    elements.append(title_table)
    elements.append(Spacer(1, 5 * mm))

    # ── Info block ────────────────────────────────────────────────────────
    # SYSPCC-025: the vale shows the operational date (movement_date), which can be
    # earlier than the registration time when the vale is loaded retroactively.
    if group.movement_date:
        date_str = group.movement_date.strftime('%d/%m/%Y')
    else:
        date_str = group.created_at.strftime('%d/%m/%Y %H:%M')
    wh_label = warehouse_name(group)
    project_name = group.project.name if group.project else '-'

    info_rows = [
        [_field('Fecha', date_str, styles),
         _field('Almacén' if is_entry else 'Almacén de origen', wh_label, styles)],
        [_field('Proyecto', project_name, styles), ''],
    ]

    if is_entry:
        source = link.label if link else SOURCE_LABELS.get(group.source_type, group.source_type)
        info_rows[1][1] = _field('Origen', source, styles)
        info_rows.extend(_entry_document_rows(group, styles))
        if link:
            info_rows.append(_transfer_row(link, styles))
    else:
        dest = DEST_LABELS.get(group.destination_type, group.destination_type)
        info_rows[1][1] = _field('Tipo de destino', dest, styles)
        if group.destination_detail:
            info_rows.append([
                _field('Destino', group.destination_detail, styles),
                '',
            ])

    if group.voucher_number:
        info_rows.append([_field('N° de vale (físico)', group.voucher_number, styles), ''])

    info_table = Table(info_rows, colWidths=[doc.width * 0.5, doc.width * 0.5])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 6 * mm))

    # ── Items table (multi-row) ────────────────────────────────────────────
    item_header = ['#', 'Código', 'Descripción', 'Unidad', 'Cantidad']
    rows = [item_header]

    movements = list(group.movements.select_related('inventory').order_by('movement_number'))
    for idx, mv in enumerate(movements, start=1):
        rows.append([
            str(idx),
            mv.inventory.product_code,
            mv.inventory.description,
            mv.inventory.unit.capitalize(),
            _quantity(mv.quantity),
        ])

    col_widths = [
        doc.width * 0.05,
        doc.width * 0.16,
        doc.width * 0.45,
        doc.width * 0.14,
        doc.width * 0.20,
    ]
    item_table = Table(rows, colWidths=col_widths)

    table_style = [
        # Header row
        ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.12, 0.12, 0.12)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('TOPPADDING', (0, 0), (-1, 0), 7),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 7),
        # Data rows
        ('FONTSIZE', (0, 1), (-1, -1), 9),
        ('TOPPADDING', (0, 1), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
        # Alternating row colours
        ('ROWBACKGROUNDS', (0, 1), (-1, -1),
         [colors.Color(0.97, 0.97, 0.97), colors.white]),
        # Alignment
        ('ALIGN', (0, 0), (0, -1), 'CENTER'),   # # column
        ('ALIGN', (4, 0), (4, -1), 'RIGHT'),    # Cantidad column
        # Grid
        ('GRID', (0, 0), (-1, -1), 0.5, colors.Color(0.85, 0.85, 0.85)),
    ]
    item_table.setStyle(TableStyle(table_style))
    elements.append(item_table)

    # ── Notes ─────────────────────────────────────────────────────────────
    if group.notes:
        elements.append(Spacer(1, 5 * mm))
        elements.append(Paragraph(
            f'<b>Observaciones:</b> {_esc(group.notes)}',
            ParagraphStyle('GNotes', parent=styles['Normal'], fontSize=9,
                           textColor=colors.Color(0.3, 0.3, 0.3)),
        ))

    # ── Signature block ───────────────────────────────────────────────────
    elements.append(Spacer(1, 15 * mm))

    registered_name = group.registered_by.get_full_name()
    reg_sig = _get_signature_image(group.registered_by)

    sig_data = [
        [reg_sig, '', ''],
        ['____________________', '____________________', '____________________'],
        [
            Paragraph('<b>Entregó</b>', styles['GroupSmallCenter']),
            Paragraph('<b>Recibió</b>', styles['GroupSmallCenter']),
            Paragraph('<b>Autorizó</b>', styles['GroupSmallCenter']),
        ],
        [
            Paragraph(_esc(registered_name), styles['GroupSmallCenter']),
            Paragraph('', styles['GroupSmallCenter']),
            Paragraph('', styles['GroupSmallCenter']),
        ],
    ]
    sig_table = Table(sig_data, colWidths=[doc.width / 3] * 3)
    sig_table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, 0), 'BOTTOM'),
        ('TOPPADDING', (0, 2), (-1, 2), 4),
        ('TOPPADDING', (0, 3), (-1, 3), 2),
    ]))
    elements.append(sig_table)

    # ── Footer ────────────────────────────────────────────────────────────
    elements.append(Spacer(1, 10 * mm))
    footer = f'Documento generado automáticamente por SYSPCC - {datetime.now().strftime("%d/%m/%Y %H:%M")}'
    if not is_entry and group.internal_guide_number:
        footer += '<br/>Documento interno; no reemplaza la guía de remisión electrónica.'
    elements.append(Paragraph(
        footer,
        ParagraphStyle('GFooter', parent=styles['Normal'], fontSize=7,
                       alignment=TA_CENTER, textColor=colors.Color(0.6, 0.6, 0.6)),
    ))

    doc.build(elements)
    return buffer.getvalue()


def get_group_filename(group) -> str:
    """
    Generate a descriptive filename for a group PDF.
    E.g. "ENT-2026-G0001_2026-04-13_3-items.pdf"
    """
    date_str = group.created_at.strftime('%Y-%m-%d')
    item_count = group.movements.count()
    # SYSPCC-041: the automatic guide leads the name of the file.
    prefix = f'{group.internal_guide_number}_' if group.internal_guide_number else ''
    return f'{prefix}{group.group_number}_{date_str}_{item_count}-items.pdf'


def get_group_month_folder(group) -> str:
    """
    Return the OneDrive folder path for a group PDF.
    Structure mirrors get_month_folder — same directory, consistent browsing.
    """
    MONTH_NAMES = {
        1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
        5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
        9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre',
    }
    dt = group.created_at
    month_name = MONTH_NAMES.get(dt.month, '')
    type_folder = 'Entradas' if group.movement_type == 'ENTRY' else 'Salidas'
    return f'{document_folder_root(group)}/{dt.year}-{dt.month:02d} {month_name}/{type_folder}'
