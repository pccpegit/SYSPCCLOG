import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { getTransferSummary } from '../api/almacen';
import { useActiveWarehouse } from './useActiveWarehouse';
import { TransferSummaryContext } from './transferSummary';

/**
 * Vuelve a contar al cambiar de almacén o de pantalla y tras cada acción (`refresh`). Sin sondeo.
 * Si falla, simplemente no hay insignia.
 */
export default function TransferSummaryProvider({ children }) {
  const { activeId, isAll, loading } = useActiveWarehouse();
  const { pathname, search } = useLocation();
  // Los filtros del Historial cambian la URL y no deben recontar: solo la pantalla y la pestaña.
  const navigation = `${pathname}?${new URLSearchParams(search).get('tab') ?? ''}`;
  const [state, setState] = useState({ key: null, summary: null });
  const [version, setVersion] = useState(0);
  const key = loading || (!isAll && activeId == null) ? null : (isAll ? 'all' : activeId);

  useEffect(() => {
    if (key === null) return undefined;
    let alive = true;
    const timer = setTimeout(async () => {
      try {
        const res = await getTransferSummary(key === 'all' ? null : key);
        if (alive) setState({ key, summary: res?.data ?? null });
      } catch {
        if (alive) setState({ key, summary: null });
      }
    }, 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [key, navigation, version]);

  const refresh = useCallback(() => setVersion((v) => v + 1), []);
  // Nunca se muestra la cifra de otro almacén mientras llega la nueva.
  const summary = state.key === key ? state.summary : null;
  const value = useMemo(() => ({ summary, refresh }), [summary, refresh]);

  return <TransferSummaryContext.Provider value={value}>{children}</TransferSummaryContext.Provider>;
}
