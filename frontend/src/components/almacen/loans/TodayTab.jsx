import { useCallback, useEffect, useRef, useState } from 'react';
import { CalendarDays, RotateCcw } from 'lucide-react';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { Banner, Card, Chip, EmptyBlock, ErrorBlock, Field, LoadingBlock } from '../ui';
import { TOUCH_TEXT, btnSecondary, inputCls, thCls } from '../uiStyles';
import { formatISODate, formatQty, localISODate } from '../../../utils/almacen';
import { kindLabel, parseLoanError } from '../../../utils/toolLoans';
import { relendFor, relendGroups, summarizeDay } from '../../../utils/loanDay';
import { ScrollRegion, WorkerName } from './LoanBits';
import fetchAllLoans from './fetchAllLoans';

/** Ten requests at most; beyond it the screen says the figures are partial. */
const MAX_DAY_LOANS = 1000;
const cell = 'px-4 py-3';

const CONDITION_TONE = { OK: 'emerald', DAMAGED: 'amber', LOST: 'red' };

function LentState({ loan }) {
  if (loan.status === 'closed') return <Chip tone="emerald">Ya volvió</Chip>;
  const partial = Number(loan.closed_quantity) > 0;
  return (
    <Chip tone="amber">
      {partial
        ? `Volvió en parte: ${Number(loan.pending_quantity) === 1 ? 'falta' : 'faltan'} ${formatQty(loan.pending_quantity)}`
        : 'Sigue fuera'}
    </Chip>
  );
}

function Table({ caption, columns, children }) {
  return (
    <ScrollRegion label={caption}>
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="bg-gray-50 border-b border-gray-100 text-left">
            {columns.map((c) => <th key={c} scope="col" className={thCls}>{c === 'Acciones' ? <span className="sr-only">{c}</span> : c}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">{children}</tbody>
      </table>
    </ScrollRegion>
  );
}

const ItemCells = ({ loan }) => (
  <>
    <td className={`${cell} min-w-[11rem]`}><WorkerName worker={loan.worker} /></td>
    <th scope="row" className={`${cell} text-left font-normal min-w-[12rem]`}>
      <span className="block font-mono text-xs font-semibold text-gray-900">{loan.inventory.product_code}</span>
      <span className="block text-gray-800">{loan.inventory.description}</span>
    </th>
    <td className={`${cell} text-xs text-gray-700 break-all`}>{loan.inventory.serial_number || '—'}</td>
  </>
);

/** «Hoy»: what left and what came back on a day. */
export default function TodayTab({ warehouseId, showWarehouse, canOperate, version, onLend }) {
  const { check } = useWarehouseErrors();
  // `null` = today, worked out on every render: the tab may stay open past midnight.
  const [pickedDay, setPickedDay] = useState(null);
  const [state, setState] = useState({ status: 'loading', day: null, rows: [], total: 0 });
  const seq = useRef(0);
  const today = localISODate();
  const day = pickedDay ?? today;
  const dayError = !day ? 'Elija una fecha.' : day > today ? 'La fecha no puede ser futura.' : '';

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setState((prev) => ({ ...prev, status: prev.day === day && prev.status !== 'error' ? 'refreshing' : 'loading' }));
    try {
      const { rows, total } = await fetchAllLoans({ date: day, with_returns: true, status: 'all' }, warehouseId, MAX_DAY_LOANS);
      if (mine === seq.current) setState({ status: 'ready', day, rows, total });
    } catch (err) {
      check(err);
      if (mine !== seq.current) return;
      const parsed = parseLoanError(err, 'No se pudo cargar el reporte del día.');
      setState({ status: 'error', day, rows: [], total: 0, message: parsed.message, fieldError: parsed.fields.date });
    }
  }, [day, warehouseId, check]);

  useEffect(() => {
    if (dayError) return undefined;
    const timer = setTimeout(load, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load, dayError, version]);

  const { status, rows, total } = state;
  // Never the figures of another day under the chosen date.
  const loaded = (status === 'ready' || status === 'refreshing') && state.day === day;
  const { lent, returned, totals } = summarizeDay(loaded ? rows : [], day);
  const groups = relendGroups(loaded ? rows : []);
  const partial = loaded && rows.length < total;
  const word = day === today ? 'hoy' : `el ${formatISODate(day)}`;

  const relend = (loan) => {
    const group = relendFor(groups, loan);
    if (!canOperate || loan.status !== 'closed' || !group) return null;
    return (
      <button
        type="button"
        onClick={() => onLend(group.preset)}
        aria-label={`Volver a prestar a ${loan.worker.name} (${kindLabel(loan)}): ${loan.inventory.product_code}${group.count > 1 ? ` y ${group.count - 1} más` : ''}`}
        className={btnSecondary}
      >
        <RotateCcw size={14} aria-hidden="true" /> Volver a prestar{group.count > 1 ? ` (${group.count})` : ''}
      </button>
    );
  };

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <Field className="sm:max-w-xs" label="Fecha del reporte" error={dayError || (state.day === day ? state.fieldError : undefined)}>
          <input type="date" value={day} max={today} onChange={(e) => setPickedDay(e.target.value === localISODate() ? null : e.target.value)} className={`${inputCls(!!dayError)} ${TOUCH_TEXT}`} />
        </Field>
      </Card>

      {dayError ? null : !loaded ? (
        <Card>
          {status === 'error' && state.day === day
            ? <ErrorBlock message={state.message} onRetry={load} />
            : <LoadingBlock label="Cargando el reporte del día…" />}
        </Card>
      ) : (
        <div className={`space-y-4 ${status === 'refreshing' ? 'opacity-60' : ''}`} aria-busy={status === 'refreshing'}>
          {partial && (
            <Banner tone="amber" live>
              Totales parciales: solo se cuentan {formatQty(rows.length)} de {formatQty(total)} préstamos de ese día.
            </Banner>
          )}
          {lent.length === 0 && returned.length === 0 ? (
            <Card><EmptyBlock icon={CalendarDays} title={`No hubo préstamos ni devoluciones ${word}.`} /></Card>
          ) : (
            <>
              <Card className="px-4 py-3">
                <div role="status">
                  {totals.map((t) => (
                    <p key={t.unit} className="text-base font-bold text-gray-900 font-display">
                      {totals.length > 1 ? `${t.unit}: ` : ''}Salió: {formatQty(t.out)} · Volvió: {formatQty(t.back)} · Sigue fuera: {formatQty(t.pending)}
                    </p>
                  ))}
                </div>
                <p className="text-xs text-gray-500 mt-1">
                  «Sigue fuera»: lo que salió {word} y aún no se devuelve. «Volvió» incluye préstamos de días anteriores.
                </p>
              </Card>

              <Card className="overflow-hidden">
                <h2 className="px-4 py-3 text-sm font-bold text-gray-900 font-display">Salió {word}</h2>
                {lent.length === 0 ? <p className="px-4 pb-4 text-sm text-gray-500">No salió nada.</p> : (
                  <Table caption={`Lo que salió ${word}`} columns={['Trabajador', 'Ítem', 'Serie', 'Cantidad', 'Tipo', '¿Volvió?', ...(showWarehouse ? ['Almacén'] : []), ...(canOperate ? ['Acciones'] : [])]}>
                    {lent.map((loan) => (
                      <tr key={loan.id} className={loan.status === 'open' ? 'bg-amber-50/60 dark:bg-amber-500/10' : ''}>
                        <ItemCells loan={loan} />
                        <td className={`${cell} tabular-nums whitespace-nowrap`}>{formatQty(loan.quantity)} {loan.inventory.unit}</td>
                        <td className={`${cell} whitespace-nowrap`}>{kindLabel(loan)}</td>
                        <td className={cell}><LentState loan={loan} /></td>
                        {showWarehouse && <td className={`${cell} text-xs`}>{loan.warehouse?.name}</td>}
                        {canOperate && <td className={`${cell} text-right whitespace-nowrap`}>{relend(loan)}</td>}
                      </tr>
                    ))}
                  </Table>
                )}
              </Card>

              <Card className="overflow-hidden">
                <h2 className="px-4 py-3 text-sm font-bold text-gray-900 font-display">Volvió {word}</h2>
                {returned.length === 0 ? <p className="px-4 pb-4 text-sm text-gray-500">No volvió nada.</p> : (
                  <Table caption={`Lo que volvió ${word}`} columns={['Trabajador', 'Ítem', 'Serie', 'Cantidad', 'Condición', 'Prestado el', ...(showWarehouse ? ['Almacén'] : []), ...(canOperate ? ['Acciones'] : [])]}>
                    {returned.map(({ loan, event }) => (
                      <tr key={event.id}>
                        <ItemCells loan={loan} />
                        <td className={`${cell} tabular-nums whitespace-nowrap`}>{formatQty(event.quantity)} {loan.inventory.unit}</td>
                        <td className={cell}>
                          <Chip tone={CONDITION_TONE[event.condition]}>{event.condition_display}</Chip>
                          {event.note && <span className="block text-xs text-gray-600 mt-1">{event.note}</span>}
                        </td>
                        <td className={`${cell} text-xs whitespace-nowrap`}>{formatISODate(loan.loan_date)}</td>
                        {showWarehouse && <td className={`${cell} text-xs`}>{loan.warehouse?.name}</td>}
                        {/* Loans of the day already offer it in the table above. */}
                        {canOperate && <td className={`${cell} text-right whitespace-nowrap`}>{loan.loan_date !== day && relend(loan)}</td>}
                      </tr>
                    ))}
                  </Table>
                )}
              </Card>
            </>
          )}
        </div>
      )}
    </div>
  );
}
