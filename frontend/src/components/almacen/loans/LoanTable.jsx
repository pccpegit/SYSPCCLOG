import { useEffect, useRef } from 'react';
import { thCls } from '../uiStyles';
import { formatISODate, formatQty } from '../../../utils/almacen';
import { kindLabel } from '../../../utils/toolLoans';
import { DueDate, LoanStatusChip, ScrollRegion, WorkerName } from './LoanBits';

const checkCls = 'h-5 w-5 accent-emerald-700 cursor-pointer';
const loanName = (loan) => `${loan.inventory.product_code} de ${loan.worker.name}`;
// 44 px touch area around the checkbox without making the row taller (tablet at the counter).
const checkAreaCls = '-m-3 inline-flex min-h-11 min-w-11 cursor-pointer items-center justify-center';

function SelectAll({ checked, partial, onChange }) {
  const ref = useRef(null);
  useEffect(() => { if (ref.current) ref.current.indeterminate = partial; }, [partial]);
  return (
    <label className={checkAreaCls}>
      <input ref={ref} type="checkbox" checked={checked} onChange={onChange} aria-label="Seleccionar todos los de esta página" className={checkCls} />
    </label>
  );
}

/**
 * Loans as a table.
 * - `selection`: `{ ids: Set, onToggle(loan), onToggleAll(rows, checked) }`; omit it for no checkboxes.
 * - `showWarehouse`: adds the warehouse column («Todos los almacenes»).
 * - `showStatus`: adds the state column (Historial, Hoy).
 * - `showWorker`: false when the table is already under one worker.
 * - `rowActions(loan)`: node for the last column; omit it for no column.
 */
export default function LoanTable({
  rows, caption, selection, showWarehouse = false, showStatus = false, showWorker = true, rowActions,
}) {
  const picked = selection ? rows.filter((r) => selection.ids.has(r.id)).length : 0;
  return (
    <ScrollRegion label={caption}>
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="bg-gray-50 border-b border-gray-100 text-left">
            {selection && (
              <th scope="col" className={thCls}>
                <SelectAll
                  checked={rows.length > 0 && picked === rows.length}
                  partial={picked > 0 && picked < rows.length}
                  onChange={(e) => selection.onToggleAll(rows, e.target.checked)}
                />
              </th>
            )}
            <th scope="col" className={thCls}>Fecha</th>
            {showWorker && <th scope="col" className={thCls}>Trabajador</th>}
            <th scope="col" className={thCls}>Código</th>
            <th scope="col" className={thCls}>Descripción</th>
            <th scope="col" className={thCls}>Serie</th>
            <th scope="col" className={`${thCls} text-right`}>Pendiente de devolver</th>
            <th scope="col" className={thCls}>Tipo</th>
            <th scope="col" className={thCls}>Devolución prevista</th>
            {showStatus && <th scope="col" className={thCls}>Estado</th>}
            {showWarehouse && <th scope="col" className={thCls}>Almacén</th>}
            {rowActions && <th scope="col" className={thCls}><span className="sr-only">Acciones</span></th>}
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {rows.map((loan) => (
            <tr key={loan.id} className={loan.is_overdue ? 'bg-red-50/60 dark:bg-red-500/10' : 'hover:bg-gray-50'}>
              {selection && (
                <td className="px-4 py-3">
                  <label className={checkAreaCls}>
                    <input
                      type="checkbox"
                      checked={selection.ids.has(loan.id)}
                      onChange={() => selection.onToggle(loan)}
                      aria-label={`Seleccionar ${loanName(loan)}`}
                      className={checkCls}
                    />
                  </label>
                </td>
              )}
              <td className="px-4 py-3 whitespace-nowrap text-xs text-gray-700">{formatISODate(loan.loan_date)}</td>
              {showWorker && <td className="px-4 py-3 min-w-[11rem]"><WorkerName worker={loan.worker} /></td>}
              <th scope="row" className="px-4 py-3 text-left font-mono text-xs font-semibold text-gray-900 whitespace-nowrap">{loan.inventory.product_code}</th>
              <td className="px-4 py-3 min-w-[12rem] text-gray-800">{loan.inventory.description}</td>
              <td className="px-4 py-3 text-xs text-gray-700 break-all">{loan.inventory.serial_number || '—'}</td>
              <td className="px-4 py-3 text-right tabular-nums whitespace-nowrap">
                {loan.status === 'cancelled' ? (
                  // Nothing is owed on a cancelled loan.
                  <span className="text-gray-500">—</span>
                ) : (
                  <>
                    <span className="font-semibold text-gray-900">{formatQty(loan.pending_quantity)} {loan.inventory.unit}</span>
                    {Number(loan.closed_quantity) > 0 && <span className="block text-xs text-gray-600">de {formatQty(loan.quantity)}</span>}
                  </>
                )}
              </td>
              <td className="px-4 py-3 whitespace-nowrap text-gray-700">{kindLabel(loan)}</td>
              <td className="px-4 py-3 whitespace-nowrap text-xs text-gray-700"><DueDate loan={loan} /></td>
              {showStatus && <td className="px-4 py-3"><LoanStatusChip loan={loan} /></td>}
              {showWarehouse && <td className="px-4 py-3 text-xs text-gray-700">{loan.warehouse?.name}</td>}
              {rowActions && <td className="px-4 py-3 text-right whitespace-nowrap">{rowActions(loan)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}
