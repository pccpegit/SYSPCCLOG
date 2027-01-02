import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CalendarDays, History, Users, Wrench } from 'lucide-react';
import { useActiveWarehouse, useCanHandToPerson } from '../../context/useActiveWarehouse';
import { useLoanSummary } from '../../context/loanSummary';
import { useToast } from '../../context/useToast';
import MasterTabs from '../../components/requestMaster/MasterTabs';
import ConfirmModal from '../../components/ui/ConfirmModal';
import ByWorkerTab from '../../components/almacen/loans/ByWorkerTab';
import CancelLoanDialog from '../../components/almacen/loans/CancelLoanDialog';
import HistoryTab from '../../components/almacen/loans/HistoryTab';
import LoanForm from '../../components/almacen/loans/LoanForm';
import OpenLoansTab from '../../components/almacen/loans/OpenLoansTab';
import ReturnDialog from '../../components/almacen/loans/ReturnDialog';
import TodayTab from '../../components/almacen/loans/TodayTab';
import { ScopeNote } from '../../components/almacen/scope';
import { Banner, PageHeader } from '../../components/almacen/ui';
import { btnPrimary } from '../../components/almacen/uiStyles';
import { formatQty } from '../../utils/almacen';
import { panelDomId, tabDomId } from '../../utils/requestMaster';

const TABS = [
  { id: 'vigentes', label: 'Vigentes', icon: Wrench, Panel: OpenLoansTab },
  { id: 'trabajador', label: 'Por trabajador', icon: Users, Panel: ByWorkerTab },
  { id: 'hoy', label: 'Hoy', icon: CalendarDays, Panel: TodayTab },
  { id: 'historial', label: 'Historial', icon: History, Panel: HistoryTab },
];

function ReturnSummary({ result, onDismiss }) {
  const count = result.returns?.length ?? 0;
  const broken = result.out_of_service ?? [];
  return (
    <Banner tone={broken.length ? 'amber' : 'emerald'} live>
      <p id="loan-return-result" className="font-semibold">Devolución registrada: {count} {count === 1 ? 'línea' : 'líneas'}.</p>
      {broken.length > 0 && (
        <>
          <p className="mt-1">Quedó inoperativo (no se puede prestar):</p>
          <ul className="list-disc pl-5">
            {broken.map((b) => (
              <li key={b.id}>
                {b.inventory.product_code} — {b.inventory.description}: {formatQty(b.quantity)} {b.inventory.unit} ({b.reason_display}). {b.note}
              </li>
            ))}
          </ul>
          <Link to="/almacen/inoperativos" className="mt-1 mr-5 inline-flex min-h-11 items-center font-semibold underline">Ver inoperativos</Link>
        </>
      )}
      <button type="button" onClick={onDismiss} className="mt-1 inline-flex min-h-11 items-center font-semibold underline">Cerrar aviso</button>
    </Banner>
  );
}

/** Loans of tools and equipment (SYSPCC-051). The tab lives in the URL (`?tab=`). */
export default function PrestamosPage() {
  const { active, activeId, isAll } = useActiveWarehouse();
  const canHand = useCanHandToPerson();
  // UX only: the server checks again. Logistics reads and never lends.
  const canOperate = canHand && Boolean(active?.is_active && active?.can_operate);
  const { refresh } = useLoanSummary();
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const requested = searchParams.get('tab');
  const current = TABS.find((t) => t.id === requested) ?? TABS[0];
  const { Panel } = current;

  const [version, setVersion] = useState(0);
  const [lend, setLend] = useState({ open: false, visited: false, seq: 0, initial: undefined });
  const [replacing, setReplacing] = useState(null);
  const [returning, setReturning] = useState(null);
  const [cancelling, setCancelling] = useState(null);
  const [cancelledCount, setCancelledCount] = useState(0);
  const [result, setResult] = useState(null);
  const lendButtonRef = useRef(null);
  const resultRef = useRef(null);
  const panelRef = useRef(null);
  const formDirty = useRef(false);
  const onDirtyChange = useCallback((dirty) => { formDirty.current = dirty; }, []);
  const focusTimer = useRef(null);
  useEffect(() => () => clearTimeout(focusTimer.current), []);
  const focusLater = (run) => {
    clearTimeout(focusTimer.current);
    focusTimer.current = setTimeout(run, 0);
  };

  const changed = useCallback(() => { setVersion((v) => v + 1); refresh(); }, [refresh]);

  /** The button that opened a dialog may be gone after reloading: do not lose the focus. */
  const rescueFocus = () => focusLater(() => {
    if (document.activeElement === document.body) panelRef.current?.focus();
  });

  const startLend = (initial) => setLend((p) => ({ open: true, visited: true, seq: p.seq + 1, initial }));
  /** `preset` (optional) prefills the form; without it the form is shown as it was left. */
  const openLend = (preset) => {
    if (!preset) {
      setLend((p) => ({ ...p, open: true, visited: true }));
    } else if (formDirty.current) {
      setReplacing(preset);
    } else {
      startLend(preset);
    }
  };
  const closeLend = () => {
    setLend((p) => ({ ...p, open: false }));
    focusLater(() => lendButtonRef.current?.focus());
  };

  const returned = (data) => {
    setReturning(null);
    setResult(data);
    showToast({ type: 'success', message: 'Devolución registrada.' });
    changed();
    focusLater(() => resultRef.current?.focus());
  };
  const cancelled = () => {
    setCancelling(null);
    showToast({ type: 'success', message: 'Préstamo anulado.' });
    changed();
    setCancelledCount((n) => n + 1);
  };
  // The row, and its «Anular» button, leave with the reload: go to the list. As an effect it runs
  // after the dialog has handed the focus back to that button.
  useEffect(() => { if (cancelledCount > 0) panelRef.current?.focus(); }, [cancelledCount]);

  return (
    <div className="space-y-5 max-w-7xl mx-auto">
      <div className="space-y-2">
        <PageHeader
          title="Préstamos"
          subtitle="Herramientas y equipos que están a cargo de los trabajadores."
          icon={Wrench}
          actions={canOperate && (
            <button
              ref={lendButtonRef}
              type="button"
              onClick={() => (lend.open ? closeLend() : openLend())}
              aria-expanded={lend.open}
              className={btnPrimary}
            >
              Prestar
            </button>
          )}
        />
        <ScopeNote />
      </div>

      {canOperate && lend.visited && (
        <section aria-label="Prestar" hidden={!lend.open} className="max-w-3xl space-y-3">
          <h2 className="text-lg font-bold text-gray-900 font-display">Prestar</h2>
          <LoanForm
            key={lend.seq}
            open={lend.open}
            version={version}
            initial={lend.initial}
            onSaved={changed}
            onStale={changed}
            onClose={closeLend}
            onDirtyChange={onDirtyChange}
          />
        </section>
      )}

      {result && (
        <div ref={resultRef} tabIndex={-1} role="group" aria-labelledby="loan-return-result" className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-700">
          <ReturnSummary result={result} onDismiss={() => { setResult(null); focusLater(() => panelRef.current?.focus()); }} />
        </div>
      )}

      <MasterTabs
        accent="emerald"
        label="Secciones de préstamos"
        tabs={TABS}
        active={current.id}
        onChange={(id) => setSearchParams({ tab: id }, { replace: true })}
      />

      <div
        ref={panelRef}
        role="tabpanel"
        id={panelDomId(current.id)}
        aria-labelledby={tabDomId(current.id)}
        tabIndex={0}
        className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-700"
      >
        <Panel
          warehouseId={activeId}
          showWarehouse={isAll}
          canOperate={canOperate}
          version={version}
          onReturn={setReturning}
          onCancel={setCancelling}
          onLend={openLend}
        />
      </div>

      {returning && (
        <ReturnDialog
          loans={returning}
          warehouseId={activeId}
          onClose={() => { setReturning(null); rescueFocus(); }}
          onDone={returned}
          onStale={changed}
        />
      )}
      {cancelling && (
        <CancelLoanDialog
          loan={cancelling}
          onClose={() => { setCancelling(null); rescueFocus(); }}
          onDone={cancelled}
          onStale={changed}
        />
      )}
      <ConfirmModal
        isOpen={Boolean(replacing)}
        title="¿Reemplazar lo escrito?"
        message="El formulario de préstamo tiene datos sin guardar. Si continúa, se reemplazan."
        confirmText="Reemplazar"
        cancelText="Seguir editando"
        confirmColor="bg-emerald-700 hover:bg-emerald-800"
        onCancel={() => { setReplacing(null); setLend((p) => ({ ...p, open: true })); }}
        onConfirm={() => { startLend(replacing); setReplacing(null); }}
      />
    </div>
  );
}
