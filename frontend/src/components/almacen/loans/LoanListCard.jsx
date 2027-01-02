import { Wrench } from 'lucide-react';
import { Card, EmptyBlock, ErrorBlock, LoadingBlock, Pagination } from '../ui';
import { LOAN_PAGE_SIZE } from './useLoanList';

/**
 * Card around a `useLoanList` result: loading, error with retry, empty, announced count and
 * pagination. `children` (usually a table) is painted only when there are rows.
 */
export default function LoanListCard({
  list, noun = ['préstamo', 'préstamos'], emptyTitle, emptyHint, errorMessage = 'No se pudieron cargar los préstamos.',
  loadingLabel = 'Cargando préstamos…', children,
}) {
  const { status, rows, total, page, setPage, reload } = list;
  return (
    <Card className={`overflow-hidden ${status === 'refreshing' ? 'opacity-60' : ''}`} aria-busy={status === 'refreshing'}>
      <p role="status" aria-live="polite" className="sr-only">
        {status === 'ready' ? `${total} ${total === 1 ? noun[0] : noun[1]}.` : ''}
      </p>
      {status === 'loading' ? (
        <LoadingBlock label={loadingLabel} />
      ) : status === 'error' ? (
        <ErrorBlock message={errorMessage} onRetry={reload} />
      ) : rows.length === 0 ? (
        <EmptyBlock icon={Wrench} title={emptyTitle} hint={emptyHint} />
      ) : (
        <div className="overflow-x-auto">{children}</div>
      )}
      {(status === 'ready' || status === 'refreshing') && total > LOAN_PAGE_SIZE && (
        <Pagination page={page} pageSize={LOAN_PAGE_SIZE} total={total} noun={noun[1]} onPage={setPage} />
      )}
    </Card>
  );
}
