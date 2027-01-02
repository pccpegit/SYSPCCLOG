import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { getToolLoanSummary } from '../api/almacen';
import { useActiveWarehouse } from './useActiveWarehouse';
import { LoanSummaryContext } from './loanSummary';

/**
 * Counts again when the warehouse, the screen or the tab changes and after every action
 * (`refresh`). No polling. On failure there is simply no badge.
 */
export default function LoanSummaryProvider({ children }) {
  const { activeId, isAll, loading } = useActiveWarehouse();
  const { pathname, search } = useLocation();
  const navigation = `${pathname}?${new URLSearchParams(search).get('tab') ?? ''}`;
  const [state, setState] = useState({ key: null, summary: null });
  const [version, setVersion] = useState(0);
  const key = loading || (!isAll && activeId == null) ? null : (isAll ? 'all' : activeId);

  useEffect(() => {
    if (key === null) return undefined;
    let alive = true;
    const timer = setTimeout(async () => {
      try {
        const res = await getToolLoanSummary(key === 'all' ? null : key);
        if (alive) setState({ key, summary: res?.data ?? null });
      } catch {
        if (alive) setState({ key, summary: null });
      }
    }, 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [key, navigation, version]);

  const refresh = useCallback(() => setVersion((v) => v + 1), []);
  // The figures of another warehouse are never shown while the new ones arrive.
  const current = state.key === key;
  const summary = current ? state.summary : null;
  const status = !current || key === null ? 'loading' : summary ? 'ready' : 'error';
  const value = useMemo(() => ({ summary, status, refresh }), [summary, status, refresh]);

  return <LoanSummaryContext.Provider value={value}>{children}</LoanSummaryContext.Provider>;
}
