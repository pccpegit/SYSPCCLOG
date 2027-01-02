import fetchAllLoans from './fetchAllLoans';
import { formatQty } from '../../../utils/almacen';
import { plainQty } from '../../../utils/toolLoans';

const MAX_PER_WORKER = 1000;

/**
 * Brings the lines of a return up to date with the server (one query per worker). Lines of loans
 * no longer open are dropped; condition and note stay. A quantity is changed only when it was the
 * whole pending amount or no longer fits. With `dropChanged` (the last send got no answer) a line
 * whose pending amount moved is dropped instead: it may already be saved, and sending it again
 * would return it twice. Returns `{ lines, notices }`.
 */
export default async function syncReturnLines(lines, warehouseId, { dropChanged = false } = {}) {
  const open = new Map();
  const partial = new Set();
  for (const key of new Set(lines.map((l) => l.loan.worker.key))) {
    const { rows, total } = await fetchAllLoans({ status: 'open', worker_key: key }, warehouseId, MAX_PER_WORKER);
    rows.forEach((loan) => open.set(loan.id, loan));
    if (rows.length < total) partial.add(key);
  }
  const notices = [];
  const updated = lines.flatMap((line) => {
    const loan = open.get(line.loan.id);
    const name = `${line.loan.inventory.product_code} de ${line.loan.worker.name}`;
    if (!loan) {
      // Not seen because the list was cut short: nothing can be said about it.
      if (partial.has(line.loan.worker.key)) return [line];
      notices.push(`${name} ya estaba devuelto o anulado: se quitó de la lista.`);
      return [];
    }
    const pending = Number(loan.pending_quantity);
    if (pending === Number(line.loan.pending_quantity)) return [{ ...line, loan }];
    if (dropChanged) {
      notices.push(`${name}: ahora está pendiente de devolver ${formatQty(pending)}. Puede que la devolución sí se haya guardado: se quitó de esta lista. Revise antes de devolver de nuevo.`);
      return [];
    }
    notices.push(`${name}: ahora está pendiente de devolver ${formatQty(pending)}.`);
    const typed = Number(line.quantity);
    const follows = typed === Number(line.loan.pending_quantity) || typed > pending;
    return [{ ...line, loan, quantity: follows ? plainQty(loan.pending_quantity) : line.quantity }];
  });
  return { lines: updated, notices };
}
