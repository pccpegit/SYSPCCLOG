// SYSPCC-045 — almacenes sintéticos y el valor por defecto del contexto para las pruebas.
import { vi } from 'vitest';

export const CENTRAL = {
  id: 1, code: 'CENTRAL', name: 'Almacén Central', kind: 'CENTRAL', project: null, is_active: true, can_operate: true,
};
export const OBRA_A = {
  id: 2, code: 'OBRA-AA', name: 'Almacén de Obra – Alfa', kind: 'PROJECT',
  project: { id: 10, code: 'AA', name: 'Alfa' }, is_active: true, can_operate: true,
};
export const OBRA_B = {
  id: 3, code: 'OBRA-BB', name: 'Almacén de Obra – Beta', kind: 'PROJECT',
  project: { id: 11, code: 'BB', name: 'Beta' }, is_active: true, can_operate: true,
};

/** Respuesta de `GET /warehouse/scope/`. */
export const scopeResponse = (overrides = {}) => ({
  data: {
    warehouses: [CENTRAL],
    default_warehouse_id: 1,
    can_view_all: false,
    can_manage_warehouses: false,
    can_manage_catalog: true,
    ...overrides,
  },
});

/**
 * Valor de `ActiveWarehouseContext` sin el provider. Por defecto: el Almacén Central.
 * `active: null` con `isAll: true` representa «Todos los almacenes».
 */
export function makeWarehouseContext(overrides = {}) {
  const active = overrides.active === undefined ? CENTRAL : overrides.active;
  const warehouses = overrides.warehouses ?? (active ? [active] : [CENTRAL]);
  const isAll = Boolean(overrides.isAll);
  return {
    warehouses,
    active,
    activeId: active?.id ?? null,
    isAll,
    isCentral: active?.kind === 'CENTRAL',
    central: warehouses.find((w) => w.kind === 'CENTRAL') ?? null,
    scopeName: isAll ? 'Todos los almacenes' : active?.name ?? '',
    canViewAll: isAll,
    canManage: false,
    canManageCatalog: true,
    loading: false,
    error: false,
    announcement: '',
    setActive: vi.fn(),
    reload: vi.fn(),
    setDirty: vi.fn(),
    isDirty: () => false,
    ...overrides,
    ...(overrides.active === undefined ? { active } : {}),
  };
}
