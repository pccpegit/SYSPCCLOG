// SYSPCC-054 — pure rules and texts of the unserviceable items (no React).
import { formatQty, isIntegerUnit } from './almacen';

export const OUT_OF_SERVICE_NOTE_MAX_LENGTH = 300;

export const REASONS = [
  { value: 'DAMAGED', label: 'Dañado' },
  { value: 'LOST', label: 'Perdido' },
];

/** Values of the `resolution` filter: the same words the API uses in `status`. */
export const RESOLUTIONS = [
  // One stored value for both: a lost item that turns up is «Recuperado».
  { value: 'REPAIRED', label: 'Reparado o recuperado' },
  { value: 'WRITTEN_OFF', label: 'Dado de baja' },
];

/** UX only: who the server lets write off (never the person who reported the record). */
export const WRITE_OFF_ROLES = ['LOGISTICS_CHIEF', 'LOGISTICS_SUPERVISOR'];

export const reasonLabel = (record) =>
  record.reason_display || REASONS.find((r) => r.value === record.reason)?.label || record.reason;

/** Closing a lost record as repaired means the item turned up: the screen says «Recuperado». */
export const isLost = (record) => record.reason === 'LOST';

export const originLabel = (record) => {
  if (record.source !== 'RETURN') return 'Desde el estante';
  return record.worker?.name ? `Devolución de ${record.worker.name}` : 'Devolución';
};

/** «2 UND de TL-001 — AMOLADORA». */
export const describeRecord = (record, quantity = record.quantity) =>
  `${formatQty(quantity)} ${record.inventory.unit} de ${record.inventory.product_code} — ${record.inventory.description}`;

/** Quantity to repair or write off: never more than the record; all of it is always allowed. */
export function resolveQuantityError(raw, record) {
  const number = Number(raw);
  const total = Number(record.quantity);
  if (!String(raw ?? '').trim() || !Number.isFinite(number) || number <= 0) return 'La cantidad debe ser mayor que 0.';
  if (number > total) return `La cantidad supera lo pendiente en este registro (${formatQty(total)}). Indique ${formatQty(total)} o menos.`;
  if (number !== total && isIntegerUnit(record.inventory.unit) && !Number.isInteger(number)) {
    return `La cantidad de ${record.inventory.unit} debe ser un número entero.`;
  }
  return '';
}

/** These come as a text `detail` with a `code`, not as `detail.quantity`: they go by the quantity. */
export const QUANTITY_CODES = new Set(['QUANTITY_EXCEEDS_RECORD', 'QUANTITY_MUST_BE_INTEGER', 'SERIALIZED_ITEM_SINGLE_UNIT']);
export const NOTE_REQUIRED_CODE = 'OUT_OF_SERVICE_NOTE_REQUIRED';

/** No answer, or a gateway error: the request may have been saved. */
export const mayHaveBeenSaved = (status) => !status || status >= 500;
