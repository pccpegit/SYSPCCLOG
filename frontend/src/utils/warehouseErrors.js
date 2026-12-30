import { extractErrorMessage } from './apiErrors';

// SYSPCC-045 — errores de almacén del contrato (`{ detail, code }`), en lenguaje llano.

export const WAREHOUSE_ERROR_MESSAGES = {
  WAREHOUSE_FORBIDDEN: 'No tiene acceso a ese almacén. Elija otro en la parte superior.',
  WAREHOUSE_NOT_FOUND: 'Ese almacén ya no existe. Elija otro en la parte superior.',
  WAREHOUSE_REQUIRED: 'Elija en qué almacén va a registrar (parte superior de la pantalla).',
  WAREHOUSE_INACTIVE: 'Este almacén está desactivado: no se puede registrar en él.',
  FLOOR_TRANSFER_CENTRAL_ONLY: 'La transferencia interna (entre pisos) solo existe en el Almacén Central.',
  CENTRAL_ONLY: 'Esta función es solo del Almacén Central.',
  CATALOG_FORBIDDEN: 'Solo Almacén Central y Logística pueden editar o eliminar ítems del catálogo.',
  WAREHOUSE_PROJECT_EXISTS: 'Ese proyecto ya tiene un almacén. Actualice la lista.',
  WAREHOUSE_HAS_STOCK: 'No se puede desactivar: el almacén todavía tiene stock. Primero debe quedar en cero.',
  WAREHOUSE_PROTECTED: 'El Almacén Central no se puede desactivar.',
  // SYSPCC-047
  WAREHOUSE_HAS_OPEN_TRANSFERS: 'No se puede desactivar: el almacén tiene traslados en tránsito. Primero deben recibirse o anularse.',
  USE_TRANSFER_ENDPOINT: 'El material que pasa de un almacén a otro se envía y se recibe en la pantalla «Traslados».',
};

// El mismo código cubre situaciones distintas: manda la explicación del servidor.
const SERVER_WORDED = new Set([
  'WAREHOUSE_FORBIDDEN', 'CATALOG_FORBIDDEN', 'WAREHOUSE_INACTIVE', 'WAREHOUSE_HAS_STOCK', 'WAREHOUSE_NOT_FOUND', 'WAREHOUSE_HAS_OPEN_TRANSFERS', 'USE_TRANSFER_ENDPOINT',
]);

export function warehouseErrorCode(err) {
  const code = err?.response?.data?.code;
  return typeof code === 'string' && code in WAREHOUSE_ERROR_MESSAGES ? code : '';
}

export const isScopeError = (err) => {
  const code = warehouseErrorCode(err);
  return code === 'WAREHOUSE_FORBIDDEN' || code === 'WAREHOUSE_NOT_FOUND' || code === 'CATALOG_FORBIDDEN';
};

export function describeWarehouseError(err, fallback, { onlyKnownCodes = false } = {}) {
  const code = warehouseErrorCode(err);
  // El servidor explica por qué se negó (p. ej. quién puede entregar a trabajadores).
  const { detail } = err?.response?.data ?? {};
  if (SERVER_WORDED.has(code) && typeof detail === 'string' && detail.trim()) return detail;
  if (code) return WAREHOUSE_ERROR_MESSAGES[code];
  return onlyKnownCodes ? fallback : extractErrorMessage(err, fallback);
}

/** El cuerpo del error; en descargas (`responseType: 'blob'`) hay que leer el Blob. */
export async function readErrorData(err) {
  const data = err?.response?.data;
  if (typeof Blob !== 'undefined' && data instanceof Blob) {
    try {
      const text = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error);
        reader.readAsText(data);
      });
      return JSON.parse(text);
    } catch {
      return undefined;
    }
  }
  return data;
}
