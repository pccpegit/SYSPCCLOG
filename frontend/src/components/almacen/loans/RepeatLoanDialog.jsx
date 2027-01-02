import { useRef, useState } from 'react';
import { getToolLoans } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import HRDialog from '../../rrhh/HRDialog';
import { ErrorBlock, LoadingBlock } from '../ui';
import { btnPrimary, btnSecondary } from '../uiStyles';
import { formatISODate, formatQty } from '../../../utils/almacen';

/**
 * Confirmation before sending again with a new key: the first send may have been saved. It lets
 * the user see what the worker holds without leaving the form. `worker` has the shape of
 * `WorkerCombobox`.
 */
export default function RepeatLoanDialog({ worker, warehouseId, onClose, onConfirm }) {
  const { check } = useWarehouseErrors();
  const [open, setOpen] = useState({ status: 'idle', rows: [], total: 0 });
  const closeRef = useRef(null);

  const load = async () => {
    setOpen({ status: 'loading', rows: [], total: 0 });
    const who = worker.kind === 'personal' ? { personal: worker.id } : { search: worker.name };
    try {
      const { data } = await getToolLoans({ status: 'open', ...who, page: 1, page_size: 100 }, warehouseId);
      const rows = data?.results ?? [];
      setOpen({ status: 'ready', rows, total: data?.count ?? rows.length });
    } catch (err) {
      check(err);
      setOpen({ status: 'error', rows: [], total: 0 });
    }
  };

  return (
    <HRDialog
      open
      title="¿Registrar como un préstamo nuevo?"
      description="Es posible que el primer envío sí se haya registrado. Revise los préstamos vigentes de este trabajador antes de registrar de nuevo."
      onClose={onClose}
      initialFocusRef={closeRef}
      footer={(
        <>
          <button ref={closeRef} type="button" onClick={onClose} className={`${btnSecondary} flex-1`}>No registrar</button>
          <button type="button" onClick={onConfirm} className={`${btnPrimary} flex-1`}>Registrar como nuevo</button>
        </>
      )}
    >
      {open.status === 'idle' && (
        <button type="button" onClick={load} className={`${btnSecondary} w-full`}>Ver lo vigente de {worker.name}</button>
      )}
      {open.status === 'loading' && <LoadingBlock label="Cargando lo vigente…" className="h-24" />}
      {open.status === 'error' && <ErrorBlock message="No se pudo cargar lo vigente." onRetry={load} />}
      {open.status === 'ready' && (
        <div role="status">
          {open.rows.length === 0 ? (
            <p className="text-sm text-gray-700">{worker.name} no tiene préstamos vigentes en este almacén.</p>
          ) : (
            <>
              <p className="text-sm font-semibold text-gray-900">Vigentes de {worker.name}: {open.total}</p>
              <ul tabIndex={0} aria-label={`Préstamos vigentes de ${worker.name}`} className="mt-1 max-h-48 overflow-y-auto space-y-1 text-sm text-gray-700">
                {open.rows.map((loan) => (
                  <li key={loan.id}>
                    {formatISODate(loan.loan_date)} · {loan.inventory.product_code} — {loan.inventory.description}: {formatQty(loan.pending_quantity)} {loan.inventory.unit}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </HRDialog>
  );
}
