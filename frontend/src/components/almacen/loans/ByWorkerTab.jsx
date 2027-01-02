import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, ArrowLeft, ChevronRight, Search, Undo2, UserX } from 'lucide-react';
import { getToolLoans, getToolLoanWorkers } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { Banner, Card, Chip } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import { compact, formatISODate } from '../../../utils/almacen';
import { MAX_LOAN_LINES, parseLoanError } from '../../../utils/toolLoans';
import useLoanList from './useLoanList';
import LoanListCard from './LoanListCard';
import LoanTable from './LoanTable';
import fetchAllLoans from './fetchAllLoans';

const itemsInCharge = (n) => `${n} ${n === 1 ? 'préstamo' : 'préstamos'} a cargo`;

/** What one worker holds, with «Devolver todo» and the return line by line. */
function WorkerLoans({ worker, warehouseId, showWarehouse, canOperate, version, onReturn, onBack }) {
  const { check } = useWarehouseErrors();
  const list = useLoanList(getToolLoans, { status: 'open', worker_key: worker.key }, warehouseId, { version });
  const [collecting, setCollecting] = useState(false);
  const [error, setError] = useState('');
  const headingRef = useRef(null);
  const inFlight = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    headingRef.current?.focus();
    return () => { alive.current = false; };
  }, []);

  /** The dialog needs every loan, not only the ones of the page on screen. */
  const returnAll = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setCollecting(true);
    setError('');
    try {
      const { rows } = await fetchAllLoans({ status: 'open', worker_key: worker.key }, warehouseId, MAX_LOAN_LINES);
      if (!alive.current) return;
      if (rows.length > 0) onReturn(rows);
      else list.reload();
    } catch (err) {
      check(err);
      if (alive.current) setError(parseLoanError(err, 'No se pudo reunir lo que tiene a cargo. Intente nuevamente.').message);
    } finally {
      inFlight.current = false;
      if (alive.current) setCollecting(false);
    }
  };

  return (
    <div className="space-y-4">
      <button type="button" onClick={onBack} className={btnSecondary}>
        <ArrowLeft size={16} aria-hidden="true" /> Buscar otro trabajador
      </button>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h2 ref={headingRef} tabIndex={-1} className="text-lg font-bold text-gray-900 font-display focus:outline-none">{worker.name}</h2>
          <p className="text-sm text-gray-600">
            {worker.position ? `${worker.position} · ` : ''}
            {list.status === 'ready' || list.status === 'refreshing' ? itemsInCharge(list.total) : 'A cargo'}
          </p>
          {worker.is_active === false && <Chip tone="amber" icon={UserX} className="mt-1">Cesado</Chip>}
        </div>
        {canOperate && list.total > 0 && (
          <button type="button" onClick={returnAll} aria-disabled={collecting} className={btnPrimary}>
            <Undo2 size={16} aria-hidden="true" /> {collecting ? 'Preparando…' : 'Devolver todo'}
          </button>
        )}
      </div>
      {canOperate && list.total > MAX_LOAN_LINES && (
        <Banner tone="amber">«Devolver todo» toma los primeros {MAX_LOAN_LINES} préstamos. Después, repita para el resto.</Banner>
      )}
      {error && <Banner tone="red" live="assertive">{error}</Banner>}
      <LoanListCard list={list} emptyTitle="Este trabajador ya no tiene nada a cargo.">
        <LoanTable
          rows={list.rows}
          caption={`Préstamos vigentes de ${worker.name}`}
          showWorker={false}
          showWarehouse={showWarehouse}
          rowActions={canOperate ? (loan) => (
            <button type="button" onClick={() => onReturn([loan])} aria-label={`Devolver ${loan.inventory.product_code}`} className={btnSecondary}>
              Devolver
            </button>
          ) : undefined}
        />
      </LoanListCard>
    </div>
  );
}

/** «Por trabajador»: search by name, or complete DNI / fotocheck, then what that worker holds. */
export default function ByWorkerTab({ warehouseId, showWarehouse, canOperate, version, onReturn }) {
  const [search, setSearch] = useState('');
  const [worker, setWorker] = useState(null);
  const term = search.trim();
  const list = useLoanList(getToolLoanWorkers, compact({ search: term }), warehouseId, { version, delay: term ? 300 : 0 });
  const searchRef = useRef(null);
  const returning = useRef(false);
  useEffect(() => {
    if (!worker && returning.current) {
      returning.current = false;
      searchRef.current?.focus();
    }
  }, [worker]);

  if (worker) {
    return (
      <WorkerLoans
        worker={worker}
        warehouseId={warehouseId}
        showWarehouse={showWarehouse}
        canOperate={canOperate}
        version={version}
        onReturn={onReturn}
        onBack={() => { returning.current = true; setWorker(null); }}
      />
    );
  }

  const onSubmit = (event) => {
    event.preventDefault();
    // Enter picks the only result, but never a list that still answers the previous text.
    const fresh = list.status === 'ready' && list.answered === JSON.stringify(compact({ search: term }));
    if (fresh && list.total === 1) setWorker(list.rows[0].worker);
  };

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <form role="search" onSubmit={onSubmit}>
          <label htmlFor="worker-search" className="block text-xs font-semibold text-gray-600 mb-1.5 font-display">Buscar trabajador con préstamos vigentes</label>
          <div className="relative">
            <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" aria-hidden="true" />
            <input ref={searchRef} id="worker-search" type="search" maxLength={100} autoComplete="off" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Nombre, o DNI o fotocheck completos" aria-describedby="worker-search-hint" className={`${inputCls()} ${TOUCH_TEXT} pl-10`} />
          </div>
          <p id="worker-search-hint" className="mt-1 text-xs text-gray-500">Escriba el nombre, o el DNI o fotocheck completos. Si queda un solo resultado, pulse Enter para abrirlo.</p>
        </form>
      </Card>

      <LoanListCard
        list={list}
        noun={['trabajador', 'trabajadores']}
        loadingLabel="Cargando trabajadores…"
        errorMessage="No se pudieron cargar los trabajadores."
        emptyTitle={term ? 'Ningún trabajador con préstamos vigentes coincide con la búsqueda.' : 'Nadie tiene préstamos vigentes.'}
      >
        <ul aria-label="Trabajadores con préstamos vigentes" className="divide-y divide-gray-100">
          {list.rows.map((row) => (
            <li key={row.worker.key}>
              <button type="button" onClick={() => setWorker(row.worker)} className="w-full flex items-center justify-between gap-3 px-4 py-3 text-left hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-emerald-700">
                <span className="min-w-0">
                  <span className="block font-semibold text-gray-900">{row.worker.name}</span>
                  {row.worker.position && <span className="block text-xs text-gray-600">{row.worker.position}</span>}
                  <span className="block text-xs text-gray-600">
                    {itemsInCharge(row.open_loans)} · el más antiguo, del {formatISODate(row.oldest_loan_date)}
                  </span>
                </span>
                <span className="flex shrink-0 items-center gap-2">
                  {row.worker.is_active === false && <Chip tone="amber" icon={UserX}>Cesado</Chip>}
                  {row.overdue_loans > 0 && (
                    <Chip tone="red" icon={AlertTriangle}>{row.overdue_loans} {row.overdue_loans === 1 ? 'vencido' : 'vencidos'}</Chip>
                  )}
                  <ChevronRight size={16} className="text-gray-400" aria-hidden="true" />
                </span>
              </button>
            </li>
          ))}
        </ul>
      </LoanListCard>
    </div>
  );
}
