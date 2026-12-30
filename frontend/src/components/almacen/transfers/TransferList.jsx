import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Truck } from 'lucide-react';
import { getTransfers } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { formatISODate, formatQty } from '../../../utils/almacen';
import { Card, EmptyBlock, ErrorBlock, LoadingBlock, Pagination } from '../ui';
import { btnPrimary, btnSecondary, thCls } from '../uiStyles';
import TransferStatusChip from './TransferStatusChip';
import TransferRequest from './TransferRequest';

const PAGE_SIZE = 25;

/**
 * Tabla paginada de traslados. `params` son los filtros del servidor; al cambiar vuelve a la
 * página 1. `receive` cambia el acceso de cada fila a «Recibir» cuando `can_receive`.
 */
export default function TransferList({
  params, warehouseId, caption, emptyTitle, emptyHint, receive = false, delay = 0,
}) {
  const { check } = useWarehouseErrors();
  const { search } = useLocation();
  const paramsKey = JSON.stringify(params);
  const [paging, setPaging] = useState({ key: paramsKey, page: 1 });
  const page = paging.key === paramsKey ? paging.page : 1;
  const [state, setState] = useState({ status: 'loading', rows: [], total: 0 });
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setState((prev) => ({ ...prev, status: prev.status === 'ready' ? 'refreshing' : 'loading' }));
    try {
      const res = await getTransfers({ ...JSON.parse(paramsKey), page, page_size: PAGE_SIZE }, warehouseId);
      if (mine !== seq.current) return;
      const rows = res?.data?.results ?? [];
      setState({ status: 'ready', rows, total: res?.data?.count ?? rows.length });
    } catch (err) {
      check(err);
      if (mine === seq.current) setState({ status: 'error', rows: [], total: 0 });
    }
  }, [paramsKey, page, warehouseId, check]);

  useEffect(() => {
    const timer = setTimeout(load, delay);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load, delay]);

  const { status, rows, total } = state;

  return (
    <Card className={`overflow-hidden ${status === 'refreshing' ? 'opacity-60' : ''}`} aria-busy={status === 'refreshing'}>
      <p role="status" aria-live="polite" className="sr-only">
        {status === 'ready' ? `${total} ${total === 1 ? 'traslado' : 'traslados'}.` : ''}
      </p>
      {status === 'loading' ? (
        <LoadingBlock label="Cargando traslados…" />
      ) : status === 'error' ? (
        <ErrorBlock message="No se pudieron cargar los traslados." onRetry={load} />
      ) : rows.length === 0 ? (
        <EmptyBlock icon={Truck} title={emptyTitle} hint={emptyHint} />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr className="bg-gray-50 border-b border-gray-100 text-left">
                <th scope="col" className={thCls}>Traslado</th>
                <th scope="col" className={thCls}>Origen y destino</th>
                <th scope="col" className={thCls}>Enviado el</th>
                <th scope="col" className={`${thCls} text-right hidden md:table-cell`}>Ítems</th>
                <th scope="col" className={thCls}>Estado</th>
                <th scope="col" className={thCls}><span className="sr-only">Acciones</span></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {rows.map((t) => {
                const canReceive = receive && t.can_receive;
                return (
                  <tr key={t.id} className="hover:bg-gray-50">
                    <th scope="row" className="px-4 py-3 text-left font-normal whitespace-nowrap">
                      <span className="block font-mono text-xs font-semibold text-gray-900">{t.transfer_number}</span>
                      {t.guide_number && <span className="block font-mono text-xs text-gray-500">Guía {t.guide_number}</span>}
                    </th>
                    <td className="px-4 py-3 min-w-[12rem] text-gray-800">
                      <span className="block">Desde: {t.origin?.name}</span>
                      <span className="block text-xs text-gray-600">Hacia: {t.destination?.name}</span>
                      <TransferRequest request={t.request} highlight={receive} />
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap text-xs text-gray-700">{formatISODate(t.movement_date) || '—'}</td>
                    <td className="px-4 py-3 text-right tabular-nums hidden md:table-cell">{formatQty(t.items_count)}</td>
                    <td className="px-4 py-3"><TransferStatusChip transfer={t} /></td>
                    <td className="px-4 py-3 text-right">
                      <Link
                        to={`/almacen/traslados/${t.id}${canReceive ? '?recibir=1' : ''}`}
                        state={{ from: search }}
                        aria-label={`${canReceive ? 'Recibir' : 'Ver'} el traslado ${t.transfer_number}`}
                        className={canReceive ? btnPrimary : btnSecondary}
                      >
                        {canReceive ? 'Recibir' : 'Ver'}
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {(status === 'ready' || status === 'refreshing') && total > PAGE_SIZE && (
        <Pagination page={page} pageSize={PAGE_SIZE} total={total} noun="traslados" onPage={(p) => setPaging({ key: paramsKey, page: p })} />
      )}
    </Card>
  );
}
