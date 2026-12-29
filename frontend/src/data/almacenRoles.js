// SYSPCC-025 — qué roles ven cada acción del módulo de almacén.
// Es solo UX: el backend (apps/warehouse/permissions.py) valida cada petición
// y no concede ningún bypass de superusuario.

/** Fase 3 (Almacenamiento): asignar la ubicación exacta de un ítem. */
export const ASSIGN_LOCATION_ROLES = ['CENTRAL_WAREHOUSE', 'LOGISTICS_CHIEF'];

/** Subir, confirmar y cancelar importaciones de inventario. */
export const IMPORT_ROLES = ['CENTRAL_WAREHOUSE', 'LOGISTICS_CHIEF'];

/** Cambio de piso: solo existe en el Central y lo hace su almacenero (SYSPCC-045). */
export const FLOOR_TRANSFER_ROLES = ['CENTRAL_WAREHOUSE'];

/** Crear, renombrar y activar almacenes (SYSPCC-045). */
export const MANAGE_WAREHOUSE_ROLES = ['LOGISTICS_CHIEF'];

/** Vincular destinos de egresos con trabajadores de Personal. */
export const LINK_PERSONAL_ROLES = ['CENTRAL_WAREHOUSE', 'LOGISTICS_CHIEF'];

/** Entrega de EPP con vale (Fase 4, paso 5). */
export const COUNTER_ROLES = ['CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE'];

/** Texto del permiso para asignar ubicación, con los nombres oficiales de los roles. */
export const ASSIGN_LOCATION_PERMISSION_TEXT = 'Solo Almacén Central y Jefe Logístico pueden asignar o cambiar la ubicación.';

/** La ubicación por pabellón es del Almacén Central (SYSPCC-045). */
export const LOCATION_CENTRAL_TEXT = 'La ubicación por pabellón es del Almacén Central. Para cambiarla, elija el Almacén Central en la parte superior.';

/** Roles que operan el módulo /almacen (los mismos del RoleRoute de App.jsx). */
export const WAREHOUSE_MODULE_ROLES = [
  'CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE',
  'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF',
];

/** Quién tiene el rol para conciliar (además, el servidor exige que sea otra persona). */
export const TRANSFER_RESOLVER_ROLES = ['LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'];

/** Roles de Logística (vista «Diferencias por conciliar»). Quién concilia lo decide `can_resolve`. */
export const TRANSFER_LOGISTICS_ROLES = ['LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'];
