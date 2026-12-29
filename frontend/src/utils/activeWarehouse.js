// SYSPCC-045 — constantes del almacén activo (fuera del provider para no romper Fast Refresh).
export const ALL_WAREHOUSES = 'all';
export const storageKey = (userId) => `syspcc.warehouse.active.${userId ?? 'anon'}`;
