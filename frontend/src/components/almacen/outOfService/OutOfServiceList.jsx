import { useRef, useState } from 'react';
import { Search } from 'lucide-react';
import { getOutOfService } from '../../../api/almacen';
import useLoanList from '../loans/useLoanList';
import LoanListCard from '../loans/LoanListCard';
import { Card, Field } from '../ui';
import { TOUCH_TEXT, btnSecondary, inputCls } from '../uiStyles';
import { compact } from '../../../utils/almacen';
import { REASONS, RESOLUTIONS } from '../../../utils/outOfService';
import { parseLoanError } from '../../../utils/toolLoans';
import OutOfServiceTable from './OutOfServiceTable';

const EMPTY = { search: '', reason: '', resolution: '' };
const control = `${inputCls()} ${TOUCH_TEXT}`;

/** One view of the screen: «Pendientes» or «Resueltos», with its filters. */
export default function OutOfServiceList({
  resolved, warehouseId, showWarehouse, version, onRepair, onWriteOff, explainOtherPerson,
}) {
  const [filters, setFilters] = useState(EMPTY);
  const searchRef = useRef(null);
  const set = (field) => (e) => setFilters((prev) => ({ ...prev, [field]: e.target.value }));
  const active = compact({ ...filters, search: filters.search.trim() });
  const filtered = Object.keys(active).length > 0;
  const list = useLoanList(
    getOutOfService,
    { status: resolved ? 'resolved' : 'open', ...active },
    warehouseId,
    { version, delay: active.search ? 400 : 0 },
  );
  const errorMessage = list.status === 'error'
    ? parseLoanError(list.error, 'No se pudieron cargar los inoperativos.').message : undefined;
  const emptyTitle = filtered
    ? 'Ningún registro coincide con los filtros.'
    : resolved ? 'Todavía no hay registros resueltos.' : 'No hay inoperativos pendientes.';

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className={`grid grid-cols-1 gap-3 items-start ${resolved ? 'sm:grid-cols-[1fr_12rem_12rem]' : 'sm:grid-cols-[1fr_12rem]'}`}>
          <div>
            <label htmlFor="oos-search" className="block text-xs font-semibold text-gray-600 mb-1.5 font-display">Buscar</label>
            <div className="relative">
              <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" aria-hidden="true" />
              <input ref={searchRef} id="oos-search" type="search" maxLength={100} value={filters.search} onChange={set('search')} placeholder="Código, descripción, serie o nota…" className={`${control} pl-10`} />
            </div>
          </div>
          <Field label="Motivo">
            <select value={filters.reason} onChange={set('reason')} className={control}>
              <option value="">Todos</option>
              {REASONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          </Field>
          {resolved && (
            <Field label="Resolución">
              <select value={filters.resolution} onChange={set('resolution')} className={control}>
                <option value="">Todas</option>
                {RESOLUTIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
              </select>
            </Field>
          )}
        </div>
        {filtered && (
          // The button goes away when used: the focus moves to the search box.
          <button type="button" onClick={() => { setFilters(EMPTY); searchRef.current?.focus(); }} className={`${btnSecondary} mt-3`}>Limpiar filtros</button>
        )}
      </Card>

      <LoanListCard
        list={list}
        noun={['registro', 'registros']}
        emptyTitle={emptyTitle}
        errorMessage={errorMessage}
        loadingLabel="Cargando inoperativos…"
      >
        <OutOfServiceTable
          rows={list.rows}
          resolved={resolved}
          caption={resolved ? 'Inoperativos resueltos' : 'Inoperativos pendientes'}
          showWarehouse={showWarehouse}
          onRepair={onRepair}
          onWriteOff={onWriteOff}
          explainOtherPerson={explainOtherPerson}
        />
      </LoanListCard>
    </div>
  );
}
