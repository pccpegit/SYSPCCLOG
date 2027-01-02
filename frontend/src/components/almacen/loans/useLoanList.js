import { useCallback, useEffect, useRef, useState } from 'react';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';

export const LOAN_PAGE_SIZE = 25;

/**
 * Paginated list of the loan endpoints. `fetcher` is `getToolLoans` or `getToolLoanWorkers`;
 * `params` are the server filters (a change goes back to page 1); `version` forces a reload.
 * Returns `{ status: 'loading'|'refreshing'|'ready'|'error', rows, total, error, answered, page, setPage, reload }`
 * (`error` is the Axios error, for field messages; `answered` is the JSON of the params the rows
 * answer, which lags behind `params` while a request is on its way).
 */
export default function useLoanList(fetcher, params, warehouseId, { version = 0, delay = 0 } = {}) {
  const { check } = useWarehouseErrors();
  const paramsKey = JSON.stringify(params);
  const [paging, setPaging] = useState({ key: paramsKey, page: 1 });
  const page = paging.key === paramsKey ? paging.page : 1;
  const [state, setState] = useState({ status: 'loading', rows: [], total: 0 });
  const seq = useRef(0);
  const setPage = useCallback((next) => setPaging({ key: paramsKey, page: next }), [paramsKey]);

  const reload = useCallback(async () => {
    const mine = ++seq.current;
    setState((prev) => ({ ...prev, status: ['ready', 'refreshing'].includes(prev.status) ? 'refreshing' : 'loading' }));
    try {
      const res = await fetcher({ ...JSON.parse(paramsKey), page, page_size: LOAN_PAGE_SIZE }, warehouseId);
      if (mine !== seq.current) return;
      const rows = res?.data?.results ?? [];
      setState({ status: 'ready', rows, total: res?.data?.count ?? rows.length, answered: paramsKey });
    } catch (err) {
      if (mine !== seq.current) return;
      // The page emptied after a return or a cancellation: go back to the first one.
      if (err?.response?.status === 404 && page > 1) {
        setPage(1);
        return;
      }
      check(err);
      setState({ status: 'error', rows: [], total: 0, error: err });
    }
  }, [fetcher, paramsKey, page, warehouseId, check, setPage]);

  useEffect(() => {
    const timer = setTimeout(reload, delay);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [reload, delay, version]);

  return { ...state, page, setPage, reload };
}
