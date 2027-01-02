import { useRef, useState } from 'react';
import { AlertTriangle, LogOut, Search, Undo2, Wrench } from 'lucide-react';
import { getToolLoans } from '../../../api/almacen';
import { useLoanSummary } from '../../../context/loanSummary';
import { Banner, Card, Stat } from '../ui';
import { TONES, TOUCH_TEXT, btnPrimary, btnSecondary, cardCls, inputCls } from '../uiStyles';
import { compact } from '../../../utils/almacen';
import { LOAN_KINDS, MAX_LOAN_LINES, canCancelLoan } from '../../../utils/toolLoans';
import useLoanList from './useLoanList';
import LoanListCard from './LoanListCard';
import LoanTable from './LoanTable';

const labelCls = 'block text-xs font-semibold text-gray-600 mb-1.5 font-display';

/** The «Vencidos» card is also the switch of the «Solo vencidos» filter. */
function OverdueCard({ count, highlight, pressed, onToggle }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={pressed}
      aria-label={`Vencidos: ${count}. Mostrar solo los vencidos`}
      className={`${cardCls} px-4 py-3 flex items-center gap-3 text-left hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-700 ${pressed ? 'ring-2 ring-red-500' : ''}`}
    >
      <span className={`w-9 h-9 rounded-lg flex items-center justify-center ring-1 ${highlight ? TONES.red : TONES.gray}`}>
        <AlertTriangle size={16} aria-hidden="true" />
      </span>
      <span className="min-w-0">
        <span className="block text-lg font-bold text-gray-900 tabular-nums font-display leading-tight">{count}</span>
        <span className="block text-xs text-gray-500">Vencidos</span>
        <span className="block text-xs text-gray-500">{pressed ? 'Mostrando solo estos' : 'Pulse para ver solo estos'}</span>
      </span>
    </button>
  );
}

function SummaryCards({ overdueOnly, onToggleOverdue }) {
  const { summary, status, refresh } = useLoanSummary();
  if (status === 'error') {
    return (
      <Banner tone="red" live="assertive">
        No se pudieron cargar los contadores de préstamos.{' '}
        <button type="button" onClick={refresh} className="font-semibold underline">Reintentar</button>
      </Banner>
    );
  }
  const value = (key) => (summary ? summary[key] ?? 0 : '…');
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3" aria-busy={status === 'loading'}>
      <Stat label="Vigentes" value={value('open')} tone="blue" icon={Wrench} />
      <OverdueCard count={value('overdue')} highlight={summary?.overdue > 0} pressed={overdueOnly} onToggle={onToggleOverdue} />
      <Stat label="Prestados hoy" value={value('lent_today')} tone="emerald" icon={LogOut} />
    </div>
  );
}

/** «Vigentes»: counters, filters, table with multiple selection and the per-row cancellation. */
export default function OpenLoansTab({
  warehouseId, showWarehouse, canOperate, version, onReturn, onCancel,
}) {
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('');
  const [overdueOnly, setOverdueOnly] = useState(false);
  // Selection keeps whole loans: it survives a change of page or filter.
  const [selected, setSelected] = useState(() => new Map());
  const [seenVersion, setSeenVersion] = useState(version);
  const [limitHit, setLimitHit] = useState(false);
  // After any change in the loans the selection is stale.
  if (seenVersion !== version) {
    setSeenVersion(version);
    setSelected(new Map());
    setLimitHit(false);
  }
  const params = compact({ status: overdueOnly ? 'overdue' : 'open', search: search.trim(), kind });
  const list = useLoanList(getToolLoans, params, warehouseId, { version, delay: search.trim() ? 400 : 0 });
  const filtered = Boolean(search.trim() || kind);

  /** Adds up to the limit of one return, in the order shown; says so when something is left out. */
  const select = (loans, checked) => {
    const next = new Map(selected);
    let leftOut = false;
    loans.forEach((loan) => {
      if (!checked) next.delete(loan.id);
      else if (next.has(loan.id) || next.size < MAX_LOAN_LINES) next.set(loan.id, loan);
      else leftOut = true;
    });
    setSelected(next);
    setLimitHit(leftOut);
  };
  const selection = {
    ids: new Set(selected.keys()),
    onToggle: (loan) => select([loan], !selected.has(loan.id)),
    onToggleAll: select,
  };
  const count = selected.size;
  // What is selected but not on screen is returned too: it must be said.
  const shown = new Set(list.rows.map((r) => r.id));
  const hidden = list.status === 'ready' ? [...selected.keys()].filter((id) => !shown.has(id)).length : 0;
  const where = filtered || overdueOnly ? 'con este filtro' : 'en esta página';
  const hiddenText = hidden > 0 ? `, ${hidden} no ${hidden === 1 ? 'visible' : 'visibles'} ${where}` : '';
  const returnRef = useRef(null);

  return (
    <div className="space-y-4">
      <SummaryCards overdueOnly={overdueOnly} onToggleOverdue={() => setOverdueOnly((v) => !v)} />
      <Card className="p-4">
        <div className="grid grid-cols-1 sm:grid-cols-[1fr_12rem] gap-3">
          <div>
            <label htmlFor="loan-search" className={labelCls}>Buscar</label>
            <div className="relative">
              <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" aria-hidden="true" />
              <input id="loan-search" type="search" maxLength={100} value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Trabajador, código, descripción o serie…" className={`${inputCls()} ${TOUCH_TEXT} pl-10`} />
            </div>
          </div>
          <div>
            <label htmlFor="loan-kind" className={labelCls}>Tipo</label>
            <select id="loan-kind" value={kind} onChange={(e) => setKind(e.target.value)} className={`${inputCls()} ${TOUCH_TEXT}`}>
              <option value="">Todos</option>
              {LOAN_KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </select>
          </div>
        </div>
        <label className="mt-3 inline-flex min-h-11 items-center gap-2 text-sm text-gray-700 cursor-pointer">
          <input type="checkbox" checked={overdueOnly} onChange={(e) => setOverdueOnly(e.target.checked)} className="h-5 w-5 accent-emerald-700" />
          Solo vencidos
        </label>
      </Card>

      {canOperate && (
        <div className="flex flex-wrap items-center gap-3">
          <button
            ref={returnRef}
            type="button"
            onClick={() => count > 0 && onReturn([...selected.values()])}
            aria-disabled={count === 0}
            aria-describedby="loan-selection-status"
            className={btnPrimary}
          >
            <Undo2 size={16} aria-hidden="true" /> Devolver{count > 0 ? ` (${count})` : ''}
          </button>
          {count > 0 && (
            // The button goes away when used: the focus moves to «Devolver».
            <button type="button" onClick={() => { setSelected(new Map()); setLimitHit(false); returnRef.current?.focus(); }} className={btnSecondary}>Quitar selección</button>
          )}
          <p id="loan-selection-status" role="status" className="text-sm text-gray-600">
            {count === 0
              ? 'Marque los préstamos que le devuelven.'
              : `${count} ${count === 1 ? 'préstamo seleccionado' : 'préstamos seleccionados'}${hiddenText}.`}
            {limitHit && ` Se pueden devolver hasta ${MAX_LOAN_LINES} préstamos a la vez.`}
          </p>
        </div>
      )}

      <LoanListCard
        list={list}
        emptyTitle={filtered
          ? 'Ningún préstamo vigente coincide con la búsqueda.'
          : overdueOnly ? 'No hay préstamos vencidos.' : 'No hay préstamos vigentes.'}
        emptyHint={!filtered && !overdueOnly && canOperate ? 'Pulse «Prestar» para registrar uno.' : undefined}
      >
        <LoanTable
          rows={list.rows}
          caption={overdueOnly ? 'Préstamos vencidos' : 'Préstamos vigentes'}
          selection={canOperate ? selection : undefined}
          showWarehouse={showWarehouse}
          rowActions={canOperate ? (loan) => canCancelLoan(loan) && (
            <button
              type="button"
              onClick={() => onCancel(loan)}
              aria-label={`Anular el préstamo de ${loan.inventory.product_code} a ${loan.worker.name}`}
              className={btnSecondary}
            >
              Anular
            </button>
          ) : undefined}
        />
      </LoanListCard>
    </div>
  );
}
