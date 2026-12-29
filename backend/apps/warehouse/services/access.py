"""
Who sees and who operates each warehouse (SYSPCC-045). The only place with these rules.

Rules, by the UNION of the user's ``UserRole`` rows (fails closed):

* Logistics (coordinator, supervisor, chief): reads and operates every warehouse.
* ``CENTRAL_WAREHOUSE``: the Central only.
* ``SITE_WAREHOUSE``: the ``PROJECT`` warehouses of the projects of its ``UserRole`` rows.
  A row without project gives no warehouse (never "all of them").
* The historical (``LEGACY``) and ``OFFICE`` warehouses: Logistics only.
* No ``is_superuser`` / ``is_staff`` bypass. ``IsWarehouseRole`` remains the module gate.

Anti-IDOR in three layers: every queryset starts from :func:`scope_queryset`, every incoming
``warehouse`` value goes through :func:`resolve_warehouse`, and the movement services call
:func:`ensure_can_operate` again.
"""
import logging

from django.db.models import Case, IntegerField, Q, Value, When
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.core.enums import RoleChoices, WarehouseKindChoices
from apps.warehouse.models import Warehouse
from apps.warehouse.services.scope import (
    CENTRAL_CODE,
    LEGACY_SITE_CODE,
    document_rows_q,
    get_central_warehouse,
    stock_rows_q,
)

logger = logging.getLogger(__name__)

LOGISTICS_ROLES = frozenset({
    RoleChoices.LOGISTICS_COORDINATOR, RoleChoices.LOGISTICS_SUPERVISOR, RoleChoices.LOGISTICS_CHIEF,
})
KEEPER_ROLES = frozenset({RoleChoices.CENTRAL_WAREHOUSE, RoleChoices.SITE_WAREHOUSE})

_MAX_BIGINT = 2 ** 63 - 1
# Longest id or code a warehouse can have (``Warehouse.code``). Anything longer is not one, and
# ``int()`` of thousands of digits raises.
MAX_REFERENCE_LENGTH = 40


# ---------------------------------------------------------------------------
# Errors (code = the stable value of the API contract)
# ---------------------------------------------------------------------------

class WarehouseForbidden(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = 'No tiene acceso a ese almacén. Elija otro en la parte superior de la pantalla.'
    default_code = 'WAREHOUSE_FORBIDDEN'


class WarehouseNotFound(APIException):
    status_code = status.HTTP_404_NOT_FOUND
    default_detail = 'El almacén indicado no existe.'
    default_code = 'WAREHOUSE_NOT_FOUND'


class WarehouseRequired(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = 'Indique el almacén sobre el que desea operar.'
    default_code = 'WAREHOUSE_REQUIRED'


class WarehouseInactive(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = (
        'El almacén está desactivado: no admite movimientos. Logística puede reactivarlo en '
        '«Almacenes».'
    )
    default_code = 'WAREHOUSE_INACTIVE'


class FloorTransferCentralOnly(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = 'La transferencia interna (entre pisos) solo existe en el Almacén Central.'
    default_code = 'FLOOR_TRANSFER_CENTRAL_ONLY'


class UseTransferEndpoint(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = (
        'Para enviar material a otro almacén registre un traslado (menú «Traslados»), '
        'no una salida.'
    )
    default_code = 'USE_TRANSFER_ENDPOINT'


class CentralOnly(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = 'Esta operación solo está disponible en el Almacén Central.'
    default_code = 'CENTRAL_ONLY'


# ---------------------------------------------------------------------------
# What the user reaches
# ---------------------------------------------------------------------------

def _role_rows(user) -> list:
    if not user or not user.is_authenticated:
        return []
    return list(user.user_roles.values_list('role', 'project_id'))


def _is_logistics(rows) -> bool:
    return any(role in LOGISTICS_ROLES for role, _project in rows)


def can_view_all(user) -> bool:
    """Logistics: may query without choosing a warehouse (aggregate of all of them)."""
    return _is_logistics(_role_rows(user))


def _keeper_q(rows) -> Q:
    """Warehouses the user has in custody through a warehouse-keeper role."""
    query = Q(pk__in=[])
    if any(role == RoleChoices.CENTRAL_WAREHOUSE for role, _project in rows):
        query |= Q(kind=WarehouseKindChoices.CENTRAL)
    projects = [p for role, p in rows if role == RoleChoices.SITE_WAREHOUSE and p is not None]
    if projects:
        query |= Q(kind=WarehouseKindChoices.PROJECT, project_id__in=projects)
    return query


def _central_first(queryset):
    return queryset.order_by(
        Case(When(kind=WarehouseKindChoices.CENTRAL, then=Value(0)), default=Value(1),
             output_field=IntegerField()),
        'name', 'pk',
    )


def _reachable(rows):
    queryset = Warehouse.objects.select_related('project')
    if _is_logistics(rows):
        return _central_first(queryset)
    return _central_first(queryset.filter(_keeper_q(rows)))


def accessible_warehouses(user):
    """Warehouses the user may READ (inactive ones included): Central first, then by name."""
    return _reachable(_role_rows(user))


def user_scope(user) -> dict:
    """Everything ``GET scope/`` answers, with one query for the roles and one for the warehouses."""
    get_central_warehouse()
    rows = _role_rows(user)
    warehouses = list(_reachable(rows))
    operable_ids = {w.pk for w in warehouses if w.is_active}
    return {
        'warehouses': warehouses,
        'operable_ids': operable_ids,
        'can_view_all': _is_logistics(rows),
        'can_manage_warehouses': any(role == RoleChoices.LOGISTICS_CHIEF for role, _p in rows),
        'can_manage_catalog': any(
            w.kind == WarehouseKindChoices.CENTRAL and w.pk in operable_ids for w in warehouses
        ),
    }


def project_store(user, project_id, selected=None):
    """
    The warehouse of ``project_id`` that a read covers, or ``None`` (no project, no warehouse,
    out of the user's scope or not the ``selected`` one).
    """
    if not project_id:
        return None
    stores = accessible_warehouses(user).filter(
        kind=WarehouseKindChoices.PROJECT, project_id=project_id,
    )
    if selected is not None:
        stores = stores.filter(pk=selected.pk)
    return stores.first()


def operable_warehouses(user):
    """Warehouses the user may WRITE to."""
    return accessible_warehouses(user).filter(is_active=True)


def _can_access(user, warehouse) -> bool:
    return accessible_warehouses(user).filter(pk=warehouse.pk).exists()


def _deny(user, warehouse_id, reason):
    logger.warning(
        'warehouse.movement.scope_denied user_id=%s warehouse_id=%s reason=%s',
        getattr(user, 'pk', None), warehouse_id, reason,
    )


# ---------------------------------------------------------------------------
# Incoming values
# ---------------------------------------------------------------------------

def _lookup_site_alias(user, write: bool) -> Warehouse:
    """
    ``"SITE"``, the value of the previous frontend: the user's only project warehouse. Without
    any, it is the code of the historical warehouse (Logistics only).
    """
    reachable = accessible_warehouses(user).filter(kind=WarehouseKindChoices.PROJECT)
    candidates = list(reachable.filter(is_active=True)) if write else list(reachable)
    candidates = candidates or list(reachable)          # only inactive ones: say so
    if len(candidates) > 1:
        raise WarehouseRequired()
    if candidates:
        return candidates[0]
    legacy = Warehouse.objects.filter(code=LEGACY_SITE_CODE).first()
    if legacy is not None:
        return legacy
    if can_view_all(user):
        raise WarehouseNotFound()
    _deny(user, None, 'no_project_warehouse')
    raise WarehouseForbidden()


def _lookup(user, text: str, write: bool) -> Warehouse:
    if text.isascii() and text.isdigit():
        found = Warehouse.objects.filter(pk=int(text)).first() if int(text) <= _MAX_BIGINT else None
    elif text == CENTRAL_CODE:
        found = get_central_warehouse()
    elif text == LEGACY_SITE_CODE:
        return _lookup_site_alias(user, write)
    else:
        found = None if '\x00' in text else Warehouse.objects.filter(code=text).first()
    if found is None:
        raise WarehouseNotFound()
    return found


def _inherit(user, write: bool) -> Warehouse:
    candidates = list((operable_warehouses if write else accessible_warehouses)(user)[:2])
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        raise WarehouseRequired()
    if write and accessible_warehouses(user).exists():
        raise WarehouseInactive()
    _deny(user, None, 'no_warehouse')
    raise WarehouseForbidden('No tiene un almacén asignado. Pida ayuda a Logística.')


def resolve_warehouse(user, raw, *, write: bool = False, required: bool = True):
    """
    The ``Warehouse`` of an incoming value (id, code or nothing), already checked against the
    user's scope. ``None`` only when nothing came in and ``required`` is False.

    Raises ``WAREHOUSE_NOT_FOUND``, ``WAREHOUSE_FORBIDDEN``, ``WAREHOUSE_REQUIRED`` (nothing
    came in and the user reaches more than one) or, with ``write``, ``WAREHOUSE_INACTIVE``.
    """
    text = '' if raw is None else str(raw).strip()
    if not text:
        return _inherit(user, write) if required else None
    if len(text) > MAX_REFERENCE_LENGTH:
        raise WarehouseNotFound()
    warehouse = _lookup(user, text, write)
    if not _can_access(user, warehouse):
        _deny(user, warehouse.pk, 'out_of_scope')
        raise WarehouseForbidden()
    if write and not warehouse.is_active:
        raise WarehouseInactive()
    return warehouse


def ensure_can_operate(user, warehouse: Warehouse) -> None:
    """Defence in depth of the movement services: they receive an already resolved warehouse."""
    if operable_warehouses(user).filter(pk=warehouse.pk).exists():
        return
    if _can_access(user, warehouse):
        raise WarehouseInactive()
    _deny(user, warehouse.pk, 'service')
    raise WarehouseForbidden()


def ensure_can_hand_to_person(user, warehouse: Warehouse) -> None:
    """
    Handing material to a worker or to another floor is counter work: only the keeper of that
    warehouse does it. Logistics operates warehouses but does not hand out to people.
    """
    rows = _role_rows(user)
    if not any(role in KEEPER_ROLES for role, _project in rows):
        _deny(user, warehouse.pk, 'person_destination_role')
        raise WarehouseForbidden(
            'Solo Almacén Central y Almacén de Obra pueden entregar material a trabajadores '
            'o registrar transferencias internas.'
        )
    if not Warehouse.objects.filter(_keeper_q(rows), pk=warehouse.pk).exists():
        _deny(user, warehouse.pk, 'person_destination_custody')
        raise WarehouseForbidden(
            'Solo puede entregar material a trabajadores desde el almacén que tiene a su cargo.'
        )


def require_central_value(raw) -> None:
    """
    Features that exist only for the Central (picking, RQ deliveries, import): ``raw`` may be
    empty or name the Central, ``CENTRAL_ONLY`` otherwise.
    """
    text = '' if raw is None else str(raw).strip()
    if text and text not in (CENTRAL_CODE, str(get_central_warehouse().pk)):
        raise CentralOnly()


def ensure_central_only(user, raw) -> Warehouse:
    """:func:`require_central_value` for a write on the Central: the user must reach it too."""
    require_central_value(raw)
    central = get_central_warehouse()
    if not _can_access(user, central):
        _deny(user, central.pk, 'central_only')
        raise WarehouseForbidden()
    return central


def operates_central(user) -> bool:
    """
    Who may write on the Central: gates the picking and RQ deliveries, the edition of the shared
    catalog and the Central locations.
    """
    central = get_central_warehouse()
    return operable_warehouses(user).filter(pk=central.pk).exists()


def has_central_access(user) -> bool:
    """
    Read counterpart of :func:`operates_central`. The Central is ensured first: the answer must
    depend on the user's roles, never on whether something already created its row.
    """
    return _can_access(user, get_central_warehouse())


# ---------------------------------------------------------------------------
# Querysets
# ---------------------------------------------------------------------------

def read_scope(user, warehouse=None):
    """
    Warehouses a read covers: ``None`` = no restriction (Logistics without a selection),
    otherwise a list (possibly empty: the user sees nothing).
    """
    rows = _role_rows(user)
    if warehouse is not None:
        return [warehouse] if _reachable(rows).filter(pk=warehouse.pk).exists() else []
    if _is_logistics(rows):
        return None
    return list(_reachable(rows))


def scope_queryset(queryset, user, warehouse=None, field: str = 'warehouse'):
    """
    Restrict a queryset of stock (``field='warehouse'``) or of movements / vales
    (``field='warehouse_obj'``) to what the user may read, or to ``warehouse``.
    """
    warehouses = read_scope(user, warehouse)
    if warehouses is None:
        return queryset
    rows_q = stock_rows_q if field == 'warehouse' else document_rows_q
    return queryset.filter(rows_q(warehouses))
