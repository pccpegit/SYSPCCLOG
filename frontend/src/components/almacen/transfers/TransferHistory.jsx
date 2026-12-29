import { useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Search } from 'lucide-react';
import { useActiveWarehouse } from '../../../context/useActiveWarehouse';
import { TRANSFER_STATUS } from '../../../utils/transfers';
import { compact } from '../../../utils/almacen';
import { Banner, Card, EmptyBlock } from '../ui';
import { TOUCH_TEXT, btnSecondary, inputCls } from '../uiStyles';
import TransferList from './TransferList';
import ExportTransfersButton from './ExportTransfersButton';

const EMPTY = { status: '', direction: '', date_from: '', date_to: '', search: '', request: '' };
const labelCls = 'block text-xs font-semibold text-gray-600 mb-1.5 font-display';

/** Historial de todos los traslados del alcance, con filtros. */
export default function TransferHistory() {
  const { activeId, isAll } = useActiveWarehouse();
  // Los filtros se copian a la URL: «Volver a traslados» desde un detalle los conserva.
  const [searchParams, setSearchParams] = useSearchParams();
  const [filters, setFilters] = useState(() => Object.fromEntries(
    Object.keys(EMPTY).map((key) => [key, searchParams.get(key) ?? '']),
  ));
  const apply = (next) => {
    setFilters(next);
    setSearchParams({ tab: 'historial', ...compact(next) }, { replace: true });
  };
  const searchRef = useRef(null);
  // «Limpiar filtros» desaparece al usarlo: el foco pasa a la búsqueda.
  const clear = () => { apply(EMPTY); searchRef.current?.focus(); };
  const set = (field) => (e) => apply({ ...filters, [field]: e.target.value });
  const rangeError = filters.date_from && filters.date_to && filters.date_from > filters.date_to
    ? 'La fecha inicial no puede ser posterior a la final.' : '';
  const params = compact({ ...filters, search: filters.search.trim() });
  const filtered = Object.keys(params).length > 0;

  return (
    <div className="space-y-4">
      {filters.request && <Banner tone="blue">Se muestran solo los traslados de un requerimiento.</Banner>}
      <Card className="p-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 items-end">
          <div className="sm:col-span-2 lg:col-span-5">
            <label htmlFor="tr-search" className={labelCls}>Buscar</label>
            <div className="relative">
              <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" aria-hidden="true" />
              <input ref={searchRef} id="tr-search" type="search" value={filters.search} onChange={set('search')} placeholder="N° de traslado, guía, código o descripción…" className={`${inputCls()} ${TOUCH_TEXT} pl-10`} />
            </div>
          </div>
          <div>
            <label htmlFor="tr-status" className={labelCls}>Estado</label>
            <select id="tr-status" value={filters.status} onChange={set('status')} className={`${inputCls()} ${TOUCH_TEXT}`}>
              <option value="">Todos</option>
              {Object.entries(TRANSFER_STATUS).map(([value, s]) => <option key={value} value={value}>{s.label}</option>)}
            </select>
          </div>
          {!isAll && (
            <div>
              <label htmlFor="tr-direction" className={labelCls}>Mostrar</label>
              <select id="tr-direction" value={filters.direction} onChange={set('direction')} className={`${inputCls()} ${TOUCH_TEXT}`}>
                <option value="">Enviados y recibidos</option>
                <option value="outgoing">Enviados desde este almacén</option>
                <option value="incoming">Dirigidos a este almacén</option>
              </select>
            </div>
          )}
          <div>
            <label htmlFor="tr-from" className={labelCls}>Desde</label>
            <input id="tr-from" type="date" value={filters.date_from} max={filters.date_to || undefined} aria-invalid={rangeError ? true : undefined} aria-describedby={rangeError ? 'tr-range-error' : undefined} onChange={set('date_from')} className={`${inputCls(!!rangeError)} ${TOUCH_TEXT}`} />
          </div>
          <div>
            <label htmlFor="tr-to" className={labelCls}>Hasta</label>
            <input id="tr-to" type="date" value={filters.date_to} min={filters.date_from || undefined} aria-invalid={rangeError ? true : undefined} aria-describedby={rangeError ? 'tr-range-error' : undefined} onChange={set('date_to')} className={`${inputCls(!!rangeError)} ${TOUCH_TEXT}`} />
          </div>
          {filtered && (
            <button type="button" onClick={clear} className={btnSecondary}>Limpiar filtros</button>
          )}
        </div>
        {rangeError && <p id="tr-range-error" role="alert" className="mt-2 text-xs font-medium text-red-600 dark:text-red-400">{rangeError}</p>}
      </Card>

      <div className="flex justify-end">
        <ExportTransfersButton params={params} warehouseId={activeId} disabled={Boolean(rangeError)} />
      </div>

      {rangeError ? (
        <Card><EmptyBlock title="Corrija el rango de fechas para ver los traslados." /></Card>
      ) : (
        <TransferList
          params={params}
          warehouseId={activeId}
          delay={params.search ? 400 : 0}
          caption="Historial de traslados"
          emptyTitle={filtered ? 'Ningún traslado coincide con los filtros.' : 'Todavía no hay traslados.'}
        />
      )}
    </div>
  );
}
