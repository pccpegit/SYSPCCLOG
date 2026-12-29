import { useCallback, useContext, useEffect } from 'react';
import { ActiveWarehouseContext } from './contexts';
import { useAuth } from './useAuth';
import { describeWarehouseError, isScopeError, readErrorData } from '../utils/warehouseErrors';

export function useActiveWarehouse() {
  const ctx = useContext(ActiveWarehouseContext);
  if (!ctx) throw new Error('useActiveWarehouse must be inside ActiveWarehouseProvider');
  return ctx;
}

/**
 * Entregar a un trabajador o cambiar de piso es del almacenero de ese almacén (el servidor lo
 * exige): Logística opera el almacén pero no entrega a personas. Es solo UX.
 */
export function useCanHandToPerson() {
  const { active, canViewAll } = useActiveWarehouse();
  const { userRoles = [], currentUser } = useAuth();
  if (active?.kind === 'CENTRAL') return userRoles.includes('CENTRAL_WAREHOUSE');
  if (active?.kind !== 'PROJECT' || !userRoles.includes('SITE_WAREHOUSE')) return false;
  // Sin rol de Logística, el alcance ya son solo sus obras.
  if (!canViewAll) return true;
  return (currentUser?.roles ?? []).some((r) => r.role === 'SITE_WAREHOUSE' && r.project === active.project?.id);
}

/**
 * Almacenero de obra en modo consulta de RQ pendientes (sin picking ni entregas). También sin
 * ningún almacén (su obra aún no lo tiene): confirmar la recepción en obra solo se hace ahí.
 */
export function useSiteConsult() {
  const { active, warehouses, canViewAll } = useActiveWarehouse();
  const { userRoles = [] } = useAuth();
  if (!userRoles.includes('SITE_WAREHOUSE')) return false;
  if (active) return active.kind === 'PROJECT';
  return warehouses.length === 0 && !canViewAll;
}

/** Avisa a la cabecera que hay datos escritos: cambiar de almacén pedirá confirmación. */
export function useWarehouseDirtyGuard(dirty) {
  const { setDirty } = useActiveWarehouse();
  useEffect(() => {
    setDirty(dirty);
    return () => setDirty(false);
  }, [dirty, setDirty]);
}

/**
 * Mensaje en español de un error del módulo. Si el almacén ya no es accesible
 * (`WAREHOUSE_FORBIDDEN` / `WAREHOUSE_NOT_FOUND`) recarga el alcance.
 * `describe(err, fallback)` devuelve el texto; `check(err)` solo recarga si toca.
 */
export function useWarehouseErrors() {
  const { reload } = useActiveWarehouse();
  const check = useCallback((err) => { if (isScopeError(err)) reload(); }, [reload]);
  const describe = useCallback((err, fallback, options) => {
    check(err);
    return describeWarehouseError(err, fallback, options);
  }, [check]);
  /** Para descargas: el cuerpo del error llega como Blob. */
  const describeDownload = useCallback(async (err, fallback) => {
    const data = await readErrorData(err);
    const parsed = { response: { ...err?.response, data } };
    check(parsed);
    return describeWarehouseError(parsed, fallback, { onlyKnownCodes: true });
  }, [check]);
  return { describe, check, describeDownload };
}
