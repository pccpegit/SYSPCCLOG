import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getWarehouseScope } from '../api/almacen';
import { useAuth } from './useAuth';
import { ActiveWarehouseContext } from './contexts';
import { ALL_WAREHOUSES, storageKey } from '../utils/activeWarehouse';

// SYSPCC-045 — almacén sobre el que trabaja el módulo /almacen. El alcance lo decide el
// servidor (GET /warehouse/scope/); aquí solo se guarda la elección del usuario y se valida
// contra ese alcance en cada carga. No es seguridad: el backend revalida cada petición.

function readStored(key) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === ALL_WAREHOUSES) return ALL_WAREHOUSES;
    return raw ? Number(raw) : null;
  } catch {
    return null;
  }
}

function writeStored(key, value) {
  try {
    if (value == null) localStorage.removeItem(key);
    else localStorage.setItem(key, String(value));
  } catch {
    // Sin almacenamiento (modo privado): la elección dura solo esta visita.
  }
}

/** La elección previa si sigue siendo accesible; si no, el predeterminado del servidor. */
function resolveSelection(previous, scope) {
  if (previous === ALL_WAREHOUSES && scope.canViewAll) return ALL_WAREHOUSES;
  if (scope.warehouses.some((w) => w.id === previous)) return previous;
  if (scope.warehouses.some((w) => w.id === scope.defaultId)) return scope.defaultId;
  return scope.warehouses[0]?.id ?? (scope.canViewAll ? ALL_WAREHOUSES : null);
}

const EMPTY_SCOPE = { warehouses: [], defaultId: null, canViewAll: false, canManage: false, canManageCatalog: false };

const nameOf = (selection, warehouses) =>
  selection === ALL_WAREHOUSES ? 'Todos los almacenes' : warehouses.find((w) => w.id === selection)?.name ?? '';

const announceFor = (selection, warehouses) =>
  selection === ALL_WAREHOUSES ? 'Ahora ve todos los almacenes.' : `Ahora está en ${nameOf(selection, warehouses)}.`;

export function ActiveWarehouseProvider({ children }) {
  const { currentUser } = useAuth();
  const key = storageKey(currentUser?.id);
  const [state, setState] = useState({ status: 'loading', scope: EMPTY_SCOPE, selection: null, announcement: '' });
  const stateRef = useRef(state);
  const dirtyRef = useRef(false);
  const seq = useRef(0);

  const commit = useCallback((next) => {
    stateRef.current = next;
    setState(next);
  }, []);

  /** Recarga el alcance. Con datos ya cargados es silenciosa: no desmonta la pantalla. */
  const reload = useCallback(async () => {
    const mine = ++seq.current;
    if (stateRef.current.status === 'error') commit({ ...stateRef.current, status: 'loading' });
    try {
      const { data } = await getWarehouseScope();
      if (mine !== seq.current) return;
      const scope = {
        warehouses: data?.warehouses ?? [],
        defaultId: data?.default_warehouse_id ?? null,
        canViewAll: Boolean(data?.can_view_all),
        canManage: Boolean(data?.can_manage_warehouses),
        canManageCatalog: Boolean(data?.can_manage_catalog),
      };
      const current = stateRef.current;
      const first = current.status !== 'ready';
      const previous = first ? readStored(key) : current.selection;
      const selection = resolveSelection(previous, scope);
      if (previous != null && previous !== selection) writeStored(key, null);
      const changed = !first && selection !== current.selection;
      commit({
        status: 'ready',
        scope,
        selection,
        announcement: changed ? `Cambió su acceso. ${announceFor(selection, scope.warehouses)}` : current.announcement,
      });
    } catch {
      if (mine !== seq.current) return;
      // Una recarga fallida conserva lo que ya se sabía.
      if (stateRef.current.status !== 'ready') commit({ ...stateRef.current, status: 'error' });
    }
  }, [commit, key]);

  useEffect(() => {
    const timer = setTimeout(reload, 0);
    return () => clearTimeout(timer);
  }, [reload]);

  /** `id` de un almacén accesible, o `'all'` (solo Logística). */
  const setActive = useCallback((id) => {
    const current = stateRef.current;
    const valid = id === ALL_WAREHOUSES ? current.scope.canViewAll : current.scope.warehouses.some((w) => w.id === id);
    if (!valid || id === current.selection) return;
    dirtyRef.current = false;
    writeStored(key, id);
    commit({ ...current, selection: id, announcement: announceFor(id, current.scope.warehouses) });
  }, [commit, key]);

  const setDirty = useCallback((dirty) => { dirtyRef.current = dirty; }, []);
  const isDirty = useCallback(() => dirtyRef.current, []);

  const value = useMemo(() => {
    const { warehouses, canViewAll, canManage, canManageCatalog } = state.scope;
    const active = warehouses.find((w) => w.id === state.selection) ?? null;
    return {
      warehouses,
      active,
      activeId: active?.id ?? null,
      isAll: state.selection === ALL_WAREHOUSES,
      isCentral: active?.kind === 'CENTRAL',
      central: warehouses.find((w) => w.kind === 'CENTRAL') ?? null,
      scopeName: nameOf(state.selection, warehouses),
      canViewAll,
      canManage,
      canManageCatalog,
      loading: state.status === 'loading',
      error: state.status === 'error',
      announcement: state.announcement,
      setActive,
      reload,
      setDirty,
      isDirty,
    };
  }, [state, setActive, reload, setDirty, isDirty]);

  return <ActiveWarehouseContext.Provider value={value}>{children}</ActiveWarehouseContext.Provider>;
}
