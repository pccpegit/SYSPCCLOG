"""
Warehouse permissions (SYSPCC-025).

``IsWarehouseRole`` is the module-wide gate and keeps its original definition and
role list. The classes below narrow individual actions to fewer roles. None of
them honours ``is_superuser`` / ``is_staff`` as a bypass: roles are checked
against ``UserRole`` only.
"""
from rest_framework.permissions import BasePermission

from apps.warehouse.services import access

# Role names (strings on purpose: same convention as the original class).
CENTRAL_WAREHOUSE = 'CENTRAL_WAREHOUSE'
SITE_WAREHOUSE = 'SITE_WAREHOUSE'
LOGISTICS_COORDINATOR = 'LOGISTICS_COORDINATOR'
LOGISTICS_SUPERVISOR = 'LOGISTICS_SUPERVISOR'
LOGISTICS_CHIEF = 'LOGISTICS_CHIEF'


class _RolePermission(BasePermission):
    ALLOWED_ROLES: list[str] = []

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.user.user_roles.filter(role__in=self.ALLOWED_ROLES).exists()


class IsWarehouseRole(_RolePermission):
    """Allow access to warehouse and logistics users."""

    message = 'Se requiere el rol de Almacén, Logística o similar.'

    ALLOWED_ROLES = [
        CENTRAL_WAREHOUSE, SITE_WAREHOUSE,
        LOGISTICS_COORDINATOR, LOGISTICS_SUPERVISOR, LOGISTICS_CHIEF,
    ]


class CanImportInventory(_RolePermission):
    """Upload / confirm inventory workbooks."""

    message = 'Solo Almacén Central y Jefe Logístico pueden importar inventario.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, LOGISTICS_CHIEF]


class CanAssignLocations(_RolePermission):
    """Fase 3 (Almacenamiento): assign the exact location of items."""

    message = 'Solo Almacén Central y Jefe Logístico pueden asignar ubicaciones.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, LOGISTICS_CHIEF]


class CanLinkPersonal(_RolePermission):
    """Link free-text destinations to workers."""

    message = 'Solo Almacén Central y Jefe Logístico pueden vincular destinos.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, LOGISTICS_CHIEF]


class CanDeliverEPP(_RolePermission):
    """Counter delivery of EPP with a voucher (Fase 4, paso 5)."""

    message = 'Solo Almacén Central y Almacén de Obra pueden registrar entregas de EPP.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, SITE_WAREHOUSE]


class CanHandTools(_RolePermission):
    """
    Lend, take back and cancel loans (SYSPCC-052). Which warehouse is decided by
    ``access.ensure_can_hand_to_person`` in the service. No is_superuser bypass.
    """

    message = 'Solo Almacén Central y Almacén de Obra pueden prestar herramientas y registrar su devolución.'
    code = 'WAREHOUSE_FORBIDDEN'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, SITE_WAREHOUSE]


class CanManageWarehouses(_RolePermission):
    """Create, rename and (de)activate warehouses (SYSPCC-045)."""

    message = 'Solo el Jefe Logístico puede administrar almacenes.'
    ALLOWED_ROLES = [LOGISTICS_CHIEF]


class CanResolveTransferDifference(_RolePermission):
    """Settle the missing quantity of a transfer (SYSPCC-047)."""

    message = 'Solo el Jefe o el Supervisor Logístico pueden conciliar diferencias.'
    code = 'WAREHOUSE_FORBIDDEN'
    ALLOWED_ROLES = [LOGISTICS_CHIEF, LOGISTICS_SUPERVISOR]


class OperatesCentralWarehouse(BasePermission):
    """Picking and RQ deliveries show and move Central stock (SYSPCC-045)."""

    message = 'Solo quien opera el Almacén Central puede atender requerimientos.'
    code = 'CENTRAL_ONLY'

    def has_permission(self, request, view):
        return access.operates_central(request.user)


class CanEditCatalog(BasePermission):
    """
    The catalog is shared by every warehouse: editing or deleting an item (minimum stock
    included) is reserved to who operates the Central. Creating one is not.
    """

    message = (
        'Solo Almacén Central y Logística pueden editar o eliminar ítems del catálogo, '
        'que es común a todos los almacenes.'
    )
    code = 'CATALOG_FORBIDDEN'

    def has_permission(self, request, view):
        return access.operates_central(request.user)


class CanReverseDelivery(_RolePermission):
    """
    Annul an entrega registered against an RQ (SYSPCC-029). The design assigns it to the
    warehouse keeper who registered it or to the logistics chief; deliberately NOT derived
    from TRANSITIONS (it is a correction, not a workflow action). No is_superuser bypass.
    """

    message = 'Solo Almacén Central y Jefe Logístico pueden anular entregas.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, LOGISTICS_CHIEF]


class CanLookupPersonal(_RolePermission):
    """
    Search workers (id, name, position, project code of every ACTIVE worker).

    Only the roles whose screens need it: the counter roles pick the recipient of an EPP
    delivery and the roles that import/link link destinations to workers. Logistics
    coordinators and supervisors have no such screen, so they cannot enumerate the staff.
    """

    message = 'Solo Almacén Central, Almacén de Obra y Jefe Logístico pueden buscar trabajadores.'
    ALLOWED_ROLES = [CENTRAL_WAREHOUSE, SITE_WAREHOUSE, LOGISTICS_CHIEF]


# Destinations that hand material to a person or to another floor/warehouse. Which warehouse the
# user may operate is decided in ``services/access.py`` (SYSPCC-045).
PERSON_DESTINATION_TYPES = frozenset({'EMPLOYEE', 'TRANSFER_OUT'})


def user_roles(user) -> set:
    return set(user.user_roles.values_list('role', flat=True))


def can_assign_locations(user) -> bool:
    """Same rule as ``CanAssignLocations`` for code that has no request/view at hand."""
    return bool(user_roles(user) & set(CanAssignLocations.ALLOWED_ROLES))
