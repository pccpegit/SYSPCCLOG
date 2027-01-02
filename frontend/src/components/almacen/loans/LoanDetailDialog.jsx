import { useCallback, useEffect, useRef, useState } from 'react';
import { getToolLoan } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import HRDialog from '../../rrhh/HRDialog';
import { ErrorBlock, LoadingBlock } from '../ui';
import { formatISODate, formatQty } from '../../../utils/almacen';
import { kindLabel, parseLoanError } from '../../../utils/toolLoans';
import { formatDateTime } from '../../../utils/transfers';
import { DueDate, LoanStatusChip, WorkerName } from './LoanBits';

function Row({ label, children }) {
  return (
    <div>
      <dt className="text-xs font-semibold text-gray-500">{label}</dt>
      <dd className="text-sm text-gray-900">{children}</dd>
    </div>
  );
}

/** Read-only detail of a loan with its returns. */
export default function LoanDetailDialog({ loanId, onClose }) {
  const { check } = useWarehouseErrors();
  const [state, setState] = useState({ status: 'loading' });
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setState({ status: 'loading' });
    try {
      const { data } = await getToolLoan(loanId);
      if (mine === seq.current) setState({ status: 'ready', loan: data });
    } catch (err) {
      check(err);
      if (mine === seq.current) setState({ status: 'error', message: parseLoanError(err, 'No se pudo cargar el préstamo.').message });
    }
  }, [loanId, check]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load]);

  const { status, loan } = state;
  const unit = loan?.inventory.unit;

  return (
    <HRDialog open variant="drawer" title="Detalle del préstamo" onClose={onClose}>
      {status === 'loading' && <LoadingBlock label="Cargando el préstamo…" />}
      {status === 'error' && <ErrorBlock message={state.message} onRetry={load} />}
      {status === 'ready' && (
        <div className="space-y-4">
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Row label="Estado"><LoanStatusChip loan={loan} /></Row>
            <Row label="Trabajador"><WorkerName worker={loan.worker} /></Row>
            <Row label="Ítem">{loan.inventory.product_code} — {loan.inventory.description}</Row>
            <Row label="N° de serie">{loan.inventory.serial_number || '—'}</Row>
            <Row label="Cantidad prestada">{formatQty(loan.quantity)} {unit}</Row>
            {loan.status === 'open' && <Row label="Pendiente de devolver">{formatQty(loan.pending_quantity)} {unit}</Row>}
            <Row label="Tipo">{kindLabel(loan)}</Row>
            <Row label="Fecha">{formatISODate(loan.loan_date)}</Row>
            <Row label="Devolución prevista"><DueDate loan={loan} /></Row>
            <Row label="Almacén">{loan.warehouse?.name}</Row>
            <Row label="Registrado por">{loan.registered_by?.full_name}{loan.created_at ? ` · ${formatDateTime(loan.created_at)}` : ''}</Row>
            {loan.note && <Row label="Nota">{loan.note}</Row>}
            {loan.status === 'cancelled' && (
              <>
                <Row label="Anulado el">{formatDateTime(loan.cancelled_at)}</Row>
                <Row label="Motivo de la anulación">{loan.cancel_reason}</Row>
              </>
            )}
          </dl>
          <div>
            <h3 className="text-sm font-bold text-gray-900 font-display mb-2">Devoluciones</h3>
            {(loan.returns ?? []).length === 0 ? (
              <p className="text-sm text-gray-500">No tiene devoluciones.</p>
            ) : (
              <ul className="space-y-2">
                {loan.returns.map((r) => (
                  <li key={r.id} className="rounded-xl border border-gray-200 p-3 text-sm text-gray-800">
                    <span className="block font-semibold">{formatISODate(r.returned_on)} · {formatQty(r.quantity)} {unit} · {r.condition_display}</span>
                    {r.note && <span className="block text-gray-600">{r.note}</span>}
                    <span className="block text-xs text-gray-500">Recibió: {r.received_by?.full_name}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </HRDialog>
  );
}
