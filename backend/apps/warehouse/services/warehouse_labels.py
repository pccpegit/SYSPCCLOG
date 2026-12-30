"""
How documents and exports name their warehouse (SYSPCC-046): vale PDFs, Excel exports and the
OneDrive folder.
"""
import re

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from apps.core.enums import WarehouseKindChoices, WarehouseOriginChoices
from apps.warehouse.services.scope import find_legacy_warehouse

ALL_WAREHOUSES_LABEL = 'Todos los almacenes'

# Fallback for rows written without the warehouse foreign key whose warehouse does not exist.
TYPE_LABELS = {
    'CENTRAL': 'Almacén Central',
    'SITE': 'Almacén de Obra',
    'OFFICE': 'Almacén/Bodega de Oficina',
}

ONEDRIVE_ROOT = 'Documentos/SYSPCC-Almacen'
_UNSAFE_FOLDER_CHARS = re.compile(r'[^A-Za-z0-9_-]')


def warehouse_of(document, cache: dict | None = None):
    """
    ``Warehouse`` of a movement or vale, or ``None``. Rows without the foreign key are resolved
    from their legacy key; pass the same ``cache`` when walking many rows.
    """
    if document.warehouse_obj_id:
        return document.warehouse_obj
    cache = {} if cache is None else cache
    key = (document.warehouse, document.project_id)
    if key not in cache:
        cache[key] = find_legacy_warehouse(*key)
    return cache[key]


def _printable(text: str) -> str:
    """Control characters make openpyxl raise and ReportLab fail."""
    return ILLEGAL_CHARACTERS_RE.sub('', text)


def warehouse_name(document, cache: dict | None = None) -> str:
    warehouse = warehouse_of(document, cache)
    if warehouse is None:
        return TYPE_LABELS.get(document.warehouse, document.warehouse)
    return _printable(warehouse.name)


def scope_label(warehouses) -> str:
    """Name of a read scope (``None``: everything), for exports that add up several warehouses."""
    if warehouses is None:
        return ALL_WAREHOUSES_LABEL
    return _printable(', '.join(w.name for w in warehouses))


def document_folder_root(document) -> str:
    """
    Root OneDrive folder of a vale. The Central keeps the folder it always had (documents already
    uploaded are never moved); any other warehouse gets its own, named by its stable code.
    """
    warehouse = warehouse_of(document)
    if warehouse is None:
        if document.warehouse == WarehouseOriginChoices.CENTRAL:
            return ONEDRIVE_ROOT
        code = document.warehouse
    elif warehouse.kind == WarehouseKindChoices.CENTRAL:
        return ONEDRIVE_ROOT
    else:
        code = warehouse.code
    # The path goes into a Graph URL: '/', '#', '?' and dots in a project code would break it.
    return f'{ONEDRIVE_ROOT}/Almacenes/{_UNSAFE_FOLDER_CHARS.sub("_", code)}'
