// SYSPCC-047 — reglas y textos puros de los traslados entre almacenes (sin React).
import { formatQty, isIntegerUnit, stockShortageMessage } from './almacen';
import { extractErrorMessage, extractLineErrors } from './apiErrors';
import { describeWarehouseError, warehouseErrorCode } from './warehouseErrors';

/** Máximos que admite el servidor. */
export const NOTE_MAX_LENGTH = 2000;
export const REASON_MAX_LENGTH = 500;

export const TRANSFER_STATUS = {
  IN_TRANSIT: { label: 'En tránsito', tone: 'blue' },
  RECEIVED: { label: 'Recibido', tone: 'emerald' },
  RECEIVED_WITH_DIFFERENCE: { label: 'Recibido con diferencia', tone: 'amber' },
  CANCELLED: { label: 'Anulado', tone: 'gray' },
};

export const RESOLUTIONS = [
  {
    value: 'RETURN_TO_ORIGIN',
    label: 'Devolver al origen',
    explain: (origin) => `Lo que faltó se vuelve a sumar al stock de ${origin} (el sistema no envía nada). Elíjalo si el material nunca salió o ya regresó.`,
  },
  {
    value: 'WRITE_OFF',
    label: 'Dar de baja',
    explain: (origin) => `Lo que faltó se da por perdido: no vuelve a ${origin} ni entra al destino.`,
  },
];

export const resolutionLabel = (value) => RESOLUTIONS.find((r) => r.value === value)?.label ?? value ?? '';

/** SYSPCC-048: almacén de obra al que viaja la entrega de un RQ, o '' si es consumo directo. */
export const deliveryDestinationName = (picking) => {
  const destination = picking?.delivery_destination;
  return destination?.mode === 'TRANSFER' ? destination.warehouse?.name || 'almacén de obra' : '';
};

/** Aviso del despacho automático del flujo cuando la obra recibe por traslado. */
export const dispatchByTransferText = (name) =>
  `Lo que se despache del Almacén Central viajará como traslado hacia el almacén «${name}». El almacenero de obra deberá confirmar la recepción.`;

/** Lo que se envía al registrar: el modo que el usuario vio en pantalla (si el servidor lo informó). */
export const expectedDestinationMode = (source) => {
  const mode = source?.delivery_destination?.mode;
  return mode ? { expected_destination_mode: mode } : {};
};

/**
 * 409 `DELIVERY_DESTINATION_CHANGED` (no se registró nada): el destino actual y qué decir, o `null`.
 */
export function destinationChange(err) {
  const data = err?.response?.data;
  if (data?.code !== 'DELIVERY_DESTINATION_CHANGED' || !data.delivery_destination) return null;
  const destination = data.delivery_destination;
  const name = deliveryDestinationName({ delivery_destination: destination });
  const now = name
    ? `Ahora esta entrega viajará como traslado hacia el almacén «${name}»`
    : 'Ahora esta entrega se registrará como consumo del Almacén Central';
  return { destination, message: `No se registró nada. ${now}. Confirme de nuevo.` };
}

export const deliveryTransferName = (transfer) => transfer?.destination?.name || 'el almacén de obra';

/** Fecha y hora de Lima (`dd/mm/aaaa HH:MM`) de una marca ISO del servidor. */
export function formatDateTime(iso) {
  const date = new Date(iso ?? '');
  if (Number.isNaN(date.getTime())) return '';
  const parts = Object.fromEntries(new Intl.DateTimeFormat('es-PE', {
    timeZone: 'America/Lima', day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(date).map((p) => [p.type, p.value]));
  return `${parts.day}/${parts.month}/${parts.year} ${parts.hour}:${parts.minute}`;
}

/** Cantidad recibida de una línea: entre 0 y lo enviado; entera si la unidad lo es. */
export function validateReceived(raw, sent, unit) {
  const text = String(raw ?? '').trim();
  const number = Number(text);
  if (!text || !Number.isFinite(number) || number < 0) return 'Escriba lo que llegó (0 si no llegó nada).';
  if (isIntegerUnit(unit) && !Number.isInteger(number)) {
    return `La cantidad de ${String(unit).trim().toUpperCase()} debe ser un número entero.`;
  }
  if (number > Number(sent)) return `No puede ser más de lo enviado (${formatQty(sent)}).`;
  return '';
}

/** Diferencia redondeada a los 3 decimales que guarda el servidor. */
export const missingQty = (sent, received) => Math.round((Number(sent) - Number(received)) * 1000) / 1000;

/** Cantidad como texto para una casilla (`"10.000"` -> `"10"`). */
export const inputQty = (value) => String(Number(value));

const TRANSFER_ERRORS = {
  TRANSFER_SAME_WAREHOUSE: 'El almacén de destino debe ser distinto del de origen.',
  TRANSFER_DESTINATION_INVALID: 'Solo se puede enviar al Almacén Central o a un almacén de obra.',
  TRANSFER_EMPTY: 'Agregue al menos un ítem con una cantidad mayor que 0.',
  TRANSFER_DUPLICATE_ITEM: 'Hay un ítem repetido. Déjelo en una sola línea.',
  INSUFFICIENT_STOCK: 'No hay stock suficiente en el almacén de origen. Corrija las cantidades.',
  DUPLICATE_TRANSFER: 'Este traslado ya se registró hace unos segundos. Revise «Enviados» antes de volver a enviarlo.',
  TRANSFER_RETRY: 'No se registró porque hubo otro registro al mismo tiempo. Intente nuevamente.',
  GUIDE_BUSY: 'No se pudo generar la guía porque se están registrando otras salidas. Intente nuevamente.',
  TRANSFER_NOT_IN_TRANSIT: 'Este traslado ya no está en tránsito: otra persona lo cerró.',
  TRANSFER_LINES_MISMATCH: 'Las líneas no coinciden con el traslado. Actualice la página y vuelva a contar.',
  QUANTITY_EXCEEDS_SENT: 'No se puede recibir más de lo enviado.',
  DIFFERENCE_NOTE_REQUIRED: 'Explique en la nota por qué llegó menos de lo enviado.',
  CANCEL_REASON_REQUIRED: 'Escriba el motivo de la anulación.',
  TRANSFER_HAS_NO_DIFFERENCE: 'Este traslado no tiene ninguna diferencia por conciliar.',
  DIFFERENCE_ALREADY_RESOLVED: 'Otra persona ya concilió esta diferencia.',
  RESOLUTION_REQUIRES_OTHER_PERSON: 'Debe conciliarla otra persona de Logística: usted envió o recibió este traslado.',
  RESOLUTION_NOTE_REQUIRED: 'Escriba la nota de la conciliación.',
};

/** El traslado cambió en el servidor: hay que volver a cargarlo. */
export const STALE_CODES = new Set([
  'TRANSFER_NOT_IN_TRANSIT', 'DIFFERENCE_ALREADY_RESOLVED', 'TRANSFER_HAS_NO_DIFFERENCE', 'TRANSFER_LINES_MISMATCH',
  'TRANSFER_LINKED_TO_REQUEST',
]);

export const transferErrorCode = (err) => {
  const code = err?.response?.data?.code;
  return typeof code === 'string' ? code.toUpperCase() : '';
};

/** Mensaje en español: manda el `detail` del servidor; el texto propio solo si no llega. */
export function describeTransferError(err, fallback) {
  if (warehouseErrorCode(err)) return describeWarehouseError(err, fallback);
  if (err?.response?.status === 429) return 'Se enviaron demasiadas solicitudes seguidas. Espere un minuto e intente de nuevo.';
  const own = TRANSFER_ERRORS[transferErrorCode(err)];
  if (!own) return extractErrorMessage(err, fallback);
  const detail = err.response.data.detail;
  return typeof detail === 'string' && detail.trim() ? detail : own;
}

/**
 * Errores por línea de un envío: `{ [índice]: mensaje }`. `sent` = `[{ inventory, code, quantity }]`
 * en el orden enviado. Cubre las formas que usa el servidor: lista alineada en `detail.items`,
 * faltantes por ítem (`items` con `available`) o un texto que nombra el código del ítem.
 */
export function transferLineErrors(err, sent) {
  const out = {};
  extractLineErrors(err).forEach(({ index, message }) => { out[index] = message; });
  if (Object.keys(out).length) return out;
  if (transferErrorCode(err) !== 'INSUFFICIENT_STOCK') return out;

  const data = err.response.data;
  const shortages = [data.items, data.detail?.items, data.shortages].find(Array.isArray) ?? [];
  shortages.forEach((s) => {
    const index = sent.findIndex((l) => l.inventory === (s?.inventory ?? s?.inventory_id)
      || (s?.product_code && l.code === s.product_code));
    if (index >= 0) {
      out[index] = s.available === undefined
        ? 'No hay stock suficiente.'
        : stockShortageMessage(sent[index].code, s.available, sent[index].quantity);
    }
  });
  if (!Object.keys(out).length && typeof data.detail === 'string') {
    sent.forEach((line, index) => {
      if (line.code && data.detail.includes(line.code)) out[index] = data.detail;
    });
  }
  return out;
}

/** El otro almacén. Al anular o devolver, el material vuelve al origen: no va «hacia» el destino. */
function sideText(kind, other) {
  if (kind === 'RECEIVED') return `Desde: ${other}`;
  if (kind === 'CANCELLED') return `Vuelve al origen. Iba a: ${other}`;
  if (kind === 'RETURNED') return `Vuelve al origen. No llegó a: ${other}`;
  return `Hacia: ${other}`;
}

/**
 * Rótulo y enlace de un movimiento que pertenece a un traslado, o `null`. El servidor manda
 * `movement.transfer = { id, transfer_number, kind, label, warehouse }` (`warehouse`: el otro
 * almacén; `kind`: SENT, RECEIVED, CANCELLED o RETURNED).
 */
export function movementTransfer(movement) {
  const transfer = movement?.transfer;
  if (!transfer?.id) return null;
  return {
    id: transfer.id,
    number: transfer.transfer_number ?? '',
    label: transfer.label,
    detail: transfer.warehouse?.name ? sideText(transfer.kind, transfer.warehouse.name) : '',
  };
}
