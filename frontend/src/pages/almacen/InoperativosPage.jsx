import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { CheckCircle, Clock, PackageX } from 'lucide-react';
import { useActiveWarehouse } from '../../context/useActiveWarehouse';
import { useAuth } from '../../context/useAuth';
import { useLoanSummary } from '../../context/loanSummary';
import { useToast } from '../../context/useToast';
import MasterTabs from '../../components/requestMaster/MasterTabs';
import MarkForm from '../../components/almacen/outOfService/MarkForm';
import OutOfServiceList from '../../components/almacen/outOfService/OutOfServiceList';
import ResolutionSummary from '../../components/almacen/outOfService/ResolutionSummary';
import ResolveDialog from '../../components/almacen/outOfService/ResolveDialog';
import { RequireOperableWarehouse, ScopeNote } from '../../components/almacen/scope';
import { PageHeader } from '../../components/almacen/ui';
import { btnPrimary } from '../../components/almacen/uiStyles';
import { WRITE_OFF_ROLES, isLost } from '../../utils/outOfService';
import { hasAnyRole } from '../../utils/almacen';
import { panelDomId, tabDomId } from '../../utils/requestMaster';

const TABS = [
  { id: 'pendientes', label: 'Pendientes', icon: Clock },
  { id: 'resueltos', label: 'Resueltos', icon: CheckCircle },
];
const RESULT_ID = 'oos-result';

/** Unserviceable tools and equipment (SYSPCC-054). The view lives in the URL (`?tab=`). */
export default function InoperativosPage() {
  const { active, activeId, isAll } = useActiveWarehouse();
  const { userRoles = [], currentUser } = useAuth();
  // UX only: the server checks again. «Todos» shows the button to say a warehouse is needed.
  const canMark = isAll || Boolean(active?.is_active && active?.can_operate);
  const { refresh } = useLoanSummary();
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const current = TABS.find((t) => t.id === searchParams.get('tab')) ?? TABS[0];

  const [version, setVersion] = useState(0);
  // Choosing a warehouse from the panel mounts the page again: `?marcar=1` brings the panel back.
  const resume = searchParams.get('marcar') === '1';
  const [mark, setMark] = useState({ open: resume, visited: resume });
  const markSectionRef = useRef(null);
  const keepResume = useCallback((on) => setSearchParams((prev) => {
    const next = new URLSearchParams(prev);
    if (on) next.set('marcar', '1');
    else next.delete('marcar');
    return next;
  }, { replace: true }), [setSearchParams]);
  useEffect(() => { if (resume && !isAll) keepResume(false); }, [resume, isAll, keepResume]);
  const [resolving, setResolving] = useState(null);
  const [result, setResult] = useState(null);
  const markButtonRef = useRef(null);
  const resultRef = useRef(null);
  const panelRef = useRef(null);
  const focusTimer = useRef(null);
  useEffect(() => () => clearTimeout(focusTimer.current), []);
  const focusLater = (run) => {
    clearTimeout(focusTimer.current);
    focusTimer.current = setTimeout(run, 0);
  };

  const changed = useCallback(() => { setVersion((v) => v + 1); refresh(); }, [refresh]);

  const explainOtherPerson = (record) =>
    hasAnyRole(userRoles, WRITE_OFF_ROLES) && record.reported_by?.id === currentUser?.id;

  const openMark = () => {
    setMark({ open: true, visited: true });
    if (!isAll) return;
    keepResume(true);
    // No form to take the focus: it goes to the explanation and the warehouses to choose from.
    focusLater(() => markSectionRef.current?.focus());
  };
  const closeMark = () => {
    setMark((p) => ({ ...p, open: false }));
    if (resume) keepResume(false);
    focusLater(() => markButtonRef.current?.focus());
  };

  // The result takes the focus: the row may leave with the reload, or stay with its buttons. As an
  // effect it runs after the dialog has handed the focus back to the one that opened it.
  useEffect(() => { if (result) resultRef.current?.focus(); }, [result]);

  const finish = (next) => {
    setResolving(null);
    setResult(next);
    changed();
  };
  const duplicated = (message) => {
    setMark((p) => ({ ...p, open: false }));
    finish({ gone: message });
  };
  const done = (data) => {
    const repaired = isLost(data.resolved) ? 'Recuperación registrada.' : 'Reparación registrada.';
    showToast({ type: 'success', message: data.resolved.status === 'written_off' ? 'Baja registrada.' : repaired });
    finish(data);
  };
  const closeDialog = () => {
    setResolving(null);
    // The button that opened it may be gone after a reload: do not lose the focus.
    focusLater(() => { if (document.activeElement === document.body) panelRef.current?.focus(); });
  };

  return (
    <div className="space-y-5 max-w-7xl mx-auto">
      <div className="space-y-2">
        <PageHeader
          title="Inoperativos"
          subtitle="Equipos y herramientas dañados o perdidos, pendientes de reparar o de dar de baja. La baja la aprueba Logística."
          icon={PackageX}
          actions={canMark && (
            <button
              ref={markButtonRef}
              type="button"
              onClick={() => (mark.open ? closeMark() : openMark())}
              aria-expanded={mark.open}
              className={btnPrimary}
            >
              Marcar inoperativo
            </button>
          )}
        />
        <ScopeNote />
      </div>

      {canMark && mark.visited && (
        <section ref={markSectionRef} tabIndex={-1} aria-label="Marcar inoperativo" hidden={!mark.open} className="max-w-3xl focus:outline-none">
          <RequireOperableWarehouse action="un inoperativo" heading="h2">
            <MarkForm
              open={mark.open}
              version={version}
              userId={currentUser?.id}
              onSaved={changed}
              onStale={changed}
              onClose={closeMark}
              onDuplicate={duplicated}
            />
          </RequireOperableWarehouse>
        </section>
      )}

      {result && (
        <div ref={resultRef} tabIndex={-1} role="group" aria-labelledby={RESULT_ID} aria-describedby={result.gone ? undefined : `${RESULT_ID}-detail`} className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-700">
          <ResolutionSummary result={result} titleId={RESULT_ID} onDismiss={() => { setResult(null); focusLater(() => panelRef.current?.focus()); }} />
        </div>
      )}

      <MasterTabs
        accent="emerald"
        label="Vistas de inoperativos"
        tabs={TABS}
        active={current.id}
        onChange={(id) => setSearchParams(resume ? { tab: id, marcar: '1' } : { tab: id }, { replace: true })}
      />

      <div
        ref={panelRef}
        role="tabpanel"
        id={panelDomId(current.id)}
        aria-labelledby={tabDomId(current.id)}
        tabIndex={0}
        className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-700"
      >
        <OutOfServiceList
          key={current.id}
          resolved={current.id === 'resueltos'}
          warehouseId={activeId}
          showWarehouse={isAll}
          version={version}
          onRepair={(record) => setResolving({ mode: 'repair', record })}
          onWriteOff={(record) => setResolving({ mode: 'writeOff', record })}
          explainOtherPerson={explainOtherPerson}
        />
      </div>

      {resolving && (
        <ResolveDialog
          mode={resolving.mode}
          record={resolving.record}
          onClose={closeDialog}
          onDone={done}
          onGone={(message) => finish({ gone: message })}
          onStale={changed}
        />
      )}
    </div>
  );
}
