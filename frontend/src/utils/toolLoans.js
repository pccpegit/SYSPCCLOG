// SYSPCC-051 — pure rules and texts of the tool loans (no React).
import { extractLineErrors } from './apiErrors';
import { formatQty, isIntegerUnit } from './almacen';

export const LOAN_NOTE_MAX_LENGTH = 300;
export const MAX_LOAN_LINES = 200;

export const LOAN_KINDS = [
  { value: 'REGULAR', label: 'Préstamo' },
  { value: 'DAILY', label: 'Diario' },
  { value: 'FIELD', label: 'En campo' },
];

export const RETURN_CONDITIONS = [
  { value: 'OK', label: 'Bien' },
  { value: 'DAMAGED', label: 'Dañado' },
  { value: 'LOST', label: 'Perdido' },
];

export const THROTTLED_MESSAGE = 'Demasiadas solicitudes seguidas. Espere unos segundos e intente de nuevo.';

/** «2.000» -> «2», «0.500» -> «0.5»: what goes into a quantity input. */
export const plainQty = (value) => String(Number(value));

export const kindLabel = (loan) =>
  loan.kind_display || LOAN_KINDS.find((k) => k.value === loan.kind)?.label || loan.kind;

/** Only a loan with nothing returned can be cancelled. */
export const canCancelLoan = (loan) => loan.status === 'open' && Number(loan.closed_quantity) === 0;

/** Idempotency key of one lend form. `randomUUID` only exists on secure origins. */
export function newRequestKey() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/**
 * Quantity error of a return line. Returning exactly what is pending is always allowed; a part of
 * it must be a whole number for whole units.
 */
export function returnQuantityError(raw, loan) {
  const number = Number(raw);
  const pending = Number(loan.pending_quantity);
  if (!String(raw ?? '').trim() || !Number.isFinite(number) || number <= 0) return 'La cantidad debe ser mayor que 0.';
  if (number > pending) return `Solo está pendiente de devolver ${formatQty(pending)}.`;
  if (number !== pending && isIntegerUnit(loan.inventory.unit) && !Number.isInteger(number)) {
    return `La cantidad de ${loan.inventory.unit} debe ser un número entero.`;
  }
  return '';
}

/**
 * Reads an error of the loan endpoints: `{ status, code, message, fields, lines }`.
 * `fields` maps a header field to its message; `lines` is `[{ index, field, message }]`.
 * `message` is the server's sentence, or a summary when there are only field errors.
 */
export function parseLoanError(err, fallback) {
  const status = err?.response?.status;
  const data = err?.response?.data;
  const code = typeof data?.code === 'string' ? data.code : '';
  if (status === 429) return { status, code: 'throttled', message: THROTTLED_MESSAGE, fields: {}, lines: [] };

  const detail = data && typeof data === 'object' ? data.detail : undefined;
  const fields = {};
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    for (const [key, value] of Object.entries(detail)) {
      const message = Array.isArray(value) ? value[0] : value;
      if (typeof message === 'string') fields[key] = message;
    }
    // A list-level error (`items: { non_field_errors: [...] }`) has no line to point at.
    const general = detail.items?.non_field_errors?.[0];
    if (general) fields.items = general;
  }
  const lines = extractLineErrors(err).filter((l) => Number.isInteger(l.index));
  const text = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail[0] : '';
  const message = (typeof text === 'string' && text.trim())
    || (Object.keys(fields).length || lines.length ? 'Revise los campos marcados.' : fallback);
  return { status, code, message, fields, lines };
}
