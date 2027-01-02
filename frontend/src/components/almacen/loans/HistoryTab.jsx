import { useRef, useState } from 'react';
import { Search } from 'lucide-react';
import { getToolLoans } from '../../../api/almacen';
import { Card, EmptyBlock, Field } from '../ui';
import { TOUCH_TEXT, btnSecondary, inputCls } from '../uiStyles';
import { compact } from '../../../utils/almacen';
import { LOAN_KINDS, parseLoanError } from '../../../utils/toolLoans';
import useLoanList from './useLoanList';
import LoanListCard from './LoanListCard';
import LoanTable from './LoanTable';
import LoanDetailDialog from './LoanDetailDialog';

const EMPTY = { status: 'all', kind: '', date_from: '', date_to: '', search: '' };
const STATUS_OPTIONS = [
  { value: 'all', label: 'Todos' },
  { value: 'open', label: 'Vigentes' },
  { value: 'closed', label: 'Devueltos' },
  { value: 'overdue', label: 'Vencidos' },
  { value: 'cancelled', label: 'Anulados' },
];
const control = (error) => `${inputCls(!!error)} ${TOUCH_TEXT}`;

/** Nothing is asked while the range is upside down. */
const fetchHistory = (params, warehouseId) => (params.invalid
  ? Promise.resolve({ data: { count: 0, results: [] } })
  : getToolLoans(params, warehouseId));

/** «Historial»: every loan of the scope, read only. */
export default function HistoryTab({ warehouseId, showWarehouse, version }) {
  const [filters, setFilters] = useState(EMPTY);
  const [openId, setOpenId] = useState(null);
  const searchRef = useRef(null);
  const set = (field) => (e) => setFilters((prev) => ({ ...prev, [field]: e.target.value }));
  const rangeError = filters.date_from && filters.date_to && filters.date_from > filters.date_to
    ? 'La fecha inicial no puede ser posterior a la final.' : '';
  const params = compact({ ...filters, search: filters.search.trim() });
  const filtered = Object.entries(params).some(([key, value]) => !(key === 'status' && value === 'all'));
  const list = useLoanList(fetchHistory, rangeError ? { invalid: true } : params, warehouseId, {
    version, delay: params.search ? 400 : 0,
  });
  const parsed = list.status === 'error' ? parseLoanError(list.error, 'No se pudieron cargar los préstamos.') : null;
  const fieldErrors = parsed?.fields ?? {};

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 items-start">
          <div className="sm:col-span-2 lg:col-span-4">
            <label htmlFor="history-search" className="block text-xs font-semibold text-gray-600 mb-1.5 font-display">Buscar</label>
            <div className="relative">
              <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" aria-hidden="true" />
              <input ref={searchRef} id="history-search" type="search" maxLength={100} value={filters.search} onChange={set('search')} placeholder="Trabajador, código, descripción o serie…" className={`${control()} pl-10`} />
            </div>
          </div>
          <Field label="Estado" error={fieldErrors.status}>
            <select value={filters.status} onChange={set('status')} className={control(fieldErrors.status)}>
              {STATUS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </Field>
          <Field label="Tipo" error={fieldErrors.kind}>
            <select value={filters.kind} onChange={set('kind')} className={control(fieldErrors.kind)}>
              <option value="">Todos</option>
              {LOAN_KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </select>
          </Field>
          <Field label="Prestado desde" error={fieldErrors.date_from}>
            <input type="date" value={filters.date_from} onChange={set('date_from')} className={control(rangeError || fieldErrors.date_from)} />
          </Field>
          <Field label="Prestado hasta" error={rangeError || fieldErrors.date_to}>
            <input type="date" value={filters.date_to} onChange={set('date_to')} className={control(rangeError || fieldErrors.date_to)} />
          </Field>
        </div>
        {filtered && (
          // The button goes away when used: the focus moves to the search box.
          <button type="button" onClick={() => { setFilters(EMPTY); searchRef.current?.focus(); }} className={`${btnSecondary} mt-3`}>Limpiar filtros</button>
        )}
      </Card>

      {rangeError ? (
        <Card role="alert"><EmptyBlock title="Corrija el rango de fechas para ver los préstamos." /></Card>
      ) : (
        <LoanListCard
          list={list}
          errorMessage={parsed?.message}
          emptyTitle={filtered ? 'Ningún préstamo coincide con los filtros.' : 'Todavía no hay préstamos.'}
        >
          <LoanTable
            rows={list.rows}
            caption="Historial de préstamos"
            showStatus
            showWarehouse={showWarehouse}
            rowActions={(loan) => (
              <button type="button" onClick={() => setOpenId(loan.id)} aria-label={`Ver el préstamo de ${loan.inventory.product_code} a ${loan.worker.name}`} className={btnSecondary}>
                Ver
              </button>
            )}
          />
        </LoanListCard>
      )}

      {openId != null && <LoanDetailDialog loanId={openId} onClose={() => setOpenId(null)} />}
    </div>
  );
}
