import useLeaveGuard from './useLeaveGuard';

/** SYSPCC-046 — ubicaciones sin guardar del Inventario. `failures`: Map id → { code }. */
export default function useUnsavedLocationsGuard(failures) {
  return useLeaveGuard({
    blocking: failures.size > 0,
    // Al recargar o cerrar también cuenta lo que aún se está escribiendo o guardando.
    hasPending: () => failures.size > 0 || Boolean(document.querySelector('input[data-unsaved]')),
    leftMessage: () => (failures.size
      ? `No se guardó la ubicación de ${[...failures.values()].map((f) => f.code).join(', ')}. Vuelva a escribirla en el Inventario.`
      : ''),
  });
}
