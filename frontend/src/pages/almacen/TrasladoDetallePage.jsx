import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { ArrowLeft, Ban, Download, PackageCheck, Scale } from 'lucide-react';
import { downloadTransferGuide, getTransfer } from '../../api/almacen';
import { useWarehouseErrors } from '../../context/useActiveWarehouse';
import { useTransferSummary } from '../../context/transferSummary';
import { useToast } from '../../context/useToast';
import useFileDownload from '../../hooks/useFileDownload';
import ReceiveForm from '../../components/almacen/transfers/ReceiveForm';
import { CancelDialog, ResolveDialog } from '../../components/almacen/transfers/TransferDialogs';
import TransferStatusChip from '../../components/almacen/transfers/TransferStatusChip';
import TransferRequest from '../../components/almacen/transfers/TransferRequest';
import { Banner, Card, ErrorBlock, LoadingBlock } from '../../components/almacen/ui';
import { btnDanger, btnPrimary, btnSecondary, thCls } from '../../components/almacen/uiStyles';
import { useAuth } from '../../context/useAuth';
import { TRANSFER_RESOLVER_ROLES } from '../../data/almacenRoles';
import { formatISODate, formatQty, hasAnyRole } from '../../utils/almacen';
import { formatDateTime, missingQty, resolutionLabel } from '../../utils/transfers';

function TimelineStep({ title, who, when, children, pending = false }) {
  return (
    <li className="relative pl-6">
      <span aria-hidden="true" className={`absolute left-0 top-1.5 h-3 w-3 rounded-full ${pending ? 'border-2 border-gray-400' : 'bg-emerald-600'}`} />
      <p className="text-sm font-semibold text-gray-900">{title}</p>
      {(who || when) && (
        <p className="text-xs text-gray-600">{[who?.full_name, formatDateTime(when)].filter(Boolean).join(' · ')}</p>
      )}
      {children && <div className="text-sm text-gray-700 break-words">{children}</div>}
    </li>
  );
}

function Timeline({ transfer }) {
  const { difference = {} } = transfer;
  return (
    <ol role="list" className="space-y-4" aria-label="Línea de tiempo del traslado">
      <TimelineStep title="Enviado" who={transfer.created_by} when={transfer.created_at}>
        {transfer.movement_date && <p>Fecha de envío: {formatISODate(transfer.movement_date)}</p>}
        {transfer.notes && <p>Nota: {transfer.notes}</p>}
      </TimelineStep>
      {transfer.status === 'IN_TRANSIT' && (
        <TimelineStep pending title={`Pendiente: ${transfer.destination.name} debe confirmar lo que llegó`} />
      )}
      {transfer.received_at && (
        <TimelineStep title={transfer.status === 'RECEIVED' ? 'Recibido' : 'Recibido con diferencia'} who={transfer.received_by} when={transfer.received_at}>
          {transfer.reception_date && <p>Fecha de recepción: {formatISODate(transfer.reception_date)}</p>}
          {transfer.difference_note && <p>Nota: {transfer.difference_note}</p>}
        </TimelineStep>
      )}
      {transfer.status === 'CANCELLED' && (
        <TimelineStep title="Anulado" who={transfer.cancelled_by} when={transfer.cancelled_at}>
          {transfer.cancel_reason && <p>Motivo: {transfer.cancel_reason}</p>}
        </TimelineStep>
      )}
      {difference.has_difference && !difference.resolved && (
        <TimelineStep pending title="Pendiente: Logística debe conciliar la diferencia" />
      )}
      {difference.resolved && (
        <TimelineStep title={`Diferencia conciliada: ${resolutionLabel(difference.resolution)}`} who={difference.resolved_by} when={difference.resolved_at}>
          {difference.resolution_note && <p>Nota: {difference.resolution_note}</p>}
        </TimelineStep>
      )}
    </ol>
  );
}

function ItemsTable({ transfer }) {
  const items = transfer.items ?? [];
  const showLocation = items.some((l) => l.origin_location);
  const showNote = items.some((l) => l.line_note);
  return (
    <Card className="overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="sr-only">Ítems del traslado {transfer.transfer_number}</caption>
          <thead>
            <tr className="bg-gray-50 border-b border-gray-100 text-left">
              <th scope="col" className={thCls}>Ítem</th>
              {showLocation && <th scope="col" className={thCls}>Ubicación en origen</th>}
              <th scope="col" className={`${thCls} text-right`}>Enviado</th>
              <th scope="col" className={`${thCls} text-right`}>Recibido</th>
              <th scope="col" className={`${thCls} text-right`}>Diferencia</th>
              {showNote && <th scope="col" className={thCls}>Nota</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {items.map((l) => {
              const counted = l.quantity_received != null;
              const missing = counted ? missingQty(l.quantity_sent, l.quantity_received) : 0;
              return (
                <tr key={l.inventory.id}>
                  <th scope="row" className="px-4 py-3 text-left font-normal min-w-[14rem]">
                    <span className="block font-mono text-xs text-gray-500">{l.inventory.product_code}</span>
                    <span className="block text-gray-900">{l.inventory.description}</span>
                    <span className="block text-xs text-gray-500">{l.inventory.unit}</span>
                  </th>
                  {showLocation && <td className="px-4 py-3 text-xs text-gray-700 break-words">{l.origin_location || '—'}</td>}
                  <td className="px-4 py-3 text-right tabular-nums">{formatQty(l.quantity_sent)}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{counted ? formatQty(l.quantity_received) : '—'}</td>
                  <td className="px-4 py-3 text-right tabular-nums whitespace-nowrap">
                    {!counted ? '—' : missing > 0
                      ? <span className="font-semibold text-amber-800 dark:text-amber-300">Faltan {formatQty(missing)}</span>
                      : 'Completo'}
                  </td>
                  {showNote && <td className="px-4 py-3 text-xs text-gray-700 break-words">{l.line_note || '—'}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

/** SYSPCC-048: qué pasó en el requerimiento al conciliar (solo traslados ligados y conciliados). */
function RequestOutcome({ transfer }) {
  if (transfer.request_delivery_adjusted == null) return null;
  const unchanged = !transfer.request_delivery_adjusted && transfer.difference?.resolution === 'RETURN_TO_ORIGIN';
  return (
    <Banner tone={unchanged ? 'amber' : 'blue'} live>
      {unchanged
        ? 'El stock volvió al Almacén Central, pero el requerimiento ya no admite cambios en sus entregas y sigue mostrando la cantidad original.'
        : transfer.request_delivery_message}
    </Banner>
  );
}

export default function TrasladoDetallePage() {
  const { id } = useParams();
  return <TransferDetail key={id} id={id} />;
}

function TransferDetail({ id }) {
  const [searchParams] = useSearchParams();
  // La pestaña desde la que se llegó, para volver a ella.
  const from = useLocation().state?.from ?? '';
  const { check, describeDownload } = useWarehouseErrors();
  const { refresh } = useTransferSummary();
  const { showToast } = useToast();
  const download = useFileDownload();
  const { userRoles = [], currentUser } = useAuth();
  const [state, setState] = useState({ status: 'loading', transfer: null });
  const [mode, setMode] = useState(searchParams.get('recibir') === '1' ? 'receive' : null);
  const [notice, setNotice] = useState('');
  const seq = useRef(0);
  const titleRef = useRef(null);
  const receiveButtonRef = useRef(null);
  const focusAfter = useRef(null);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const { data } = await getTransfer(id);
      if (mine === seq.current) setState({ status: 'ready', transfer: data });
    } catch (err) {
      check(err);
      if (mine === seq.current) setState({ status: err?.response?.status === 404 ? 'missing' : 'error', transfer: null });
    }
  }, [id, check]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load]);

  // Tras una acción el botón que se pulsó ya no existe: el foco va donde corresponde.
  useEffect(() => {
    if (!focusAfter.current) return;
    const target = focusAfter.current === 'title' ? titleRef.current : receiveButtonRef.current;
    focusAfter.current = null;
    target?.focus();
  });

  const done = (transfer, message) => {
    focusAfter.current = 'title';
    setMode(null);
    setNotice('');
    setState({ status: 'ready', transfer });
    showToast({ type: 'success', message });
    refresh();
  };
  const stale = (message) => {
    focusAfter.current = 'title';
    setMode(null);
    setNotice(message);
    refresh();
    load();
  };

  const back = (
    <Link to={`/almacen/traslados${from}`} className="inline-flex min-h-11 items-center gap-2 text-sm text-gray-600 hover:text-gray-900">
      <ArrowLeft size={16} aria-hidden="true" /> Volver a traslados
    </Link>
  );

  if (state.status === 'loading') return <LoadingBlock label="Cargando el traslado…" className="h-64" />;
  if (state.status !== 'ready') {
    return (
      <div className="max-w-3xl mx-auto space-y-4">
        {back}
        <Card>
          {state.status === 'missing'
            ? <ErrorBlock message="No se encontró el traslado o su almacén no participa en él." />
            : <ErrorBlock message="No se pudo cargar el traslado." onRetry={() => { setState({ status: 'loading', transfer: null }); load(); }} />}
        </Card>
      </div>
    );
  }

  const { transfer } = state;
  const receiving = mode === 'receive' && transfer.can_receive;
  // Separación de funciones: quien envió o recibió no concilia, aunque tenga el rol.
  const needsAnotherPerson = !transfer.can_resolve
    && transfer.status === 'RECEIVED_WITH_DIFFERENCE' && !transfer.difference?.resolved
    && hasAnyRole(userRoles, TRANSFER_RESOLVER_ROLES)
    && [transfer.created_by?.id, transfer.received_by?.id].includes(currentUser?.id);

  return (
    <div className="space-y-5 max-w-5xl mx-auto">
      {back}
      {notice && <Banner tone="amber" live="assertive">{notice}</Banner>}
      <RequestOutcome transfer={transfer} />

      <Card className="p-5 sm:p-6 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 ref={titleRef} tabIndex={-1} className="text-xl sm:text-2xl font-bold text-gray-900 font-display focus:outline-none">
              Traslado {transfer.transfer_number}
            </h1>
            <p className="text-sm text-gray-600">Guía <span className="font-mono font-semibold">{transfer.guide_number}</span></p>
          </div>
          <TransferStatusChip transfer={transfer} />
        </div>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div><dt className="text-xs font-semibold text-gray-500 uppercase tracking-wider">Origen</dt><dd className="text-sm font-medium text-gray-900">{transfer.origin.name}</dd></div>
          <div><dt className="text-xs font-semibold text-gray-500 uppercase tracking-wider">Destino</dt><dd className="text-sm font-medium text-gray-900">{transfer.destination.name}</dd></div>
        </dl>
        {transfer.request && (
          <div className="space-y-1">
            <TransferRequest request={transfer.request} highlight />
            <Link
              to={`/almacen/traslados?tab=historial&request=${transfer.request.id}`}
              className="flex w-fit min-h-11 items-center text-xs text-gray-600 underline"
            >
              Ver todos los traslados de este requerimiento
            </Link>
          </div>
        )}
        <div className="flex flex-wrap gap-3 pt-2">
          {transfer.can_receive && !receiving && (
            <button ref={receiveButtonRef} type="button" onClick={() => setMode('receive')} className={btnPrimary}>
              <PackageCheck size={16} aria-hidden="true" /> Recibir
            </button>
          )}
          {transfer.can_resolve && !receiving && (
            <button type="button" onClick={() => setMode('resolve')} className={btnPrimary}>
              <Scale size={16} aria-hidden="true" /> Conciliar la diferencia
            </button>
          )}
          <button
            type="button"
            aria-disabled={download.busy}
            onClick={() => download.run(() => downloadTransferGuide(transfer.id), `${transfer.guide_number || transfer.transfer_number}.pdf`, (err) => describeDownload(err, 'No se pudo descargar la guía. Intente nuevamente.'))}
            className={btnSecondary}
          >
            <Download size={16} aria-hidden="true" /> Descargar guía (PDF)
          </button>
          {transfer.can_cancel && !transfer.request && !receiving && (
            <button type="button" onClick={() => setMode('cancel')} className={`${btnDanger} sm:ml-auto`}>
              <Ban size={16} aria-hidden="true" /> Anular traslado
            </button>
          )}
        </div>
        {transfer.request && transfer.status === 'IN_TRANSIT' && (
          <Banner tone="blue">
            Este traslado es la entrega del requerimiento {transfer.request.request_number} y no se anula desde Traslados.
            Si el requerimiento todavía admite anular entregas, el Almacén Central o el Jefe de Logística pueden
            anularla en Picking y entrega. Si ya no, el almacén de obra debe recibir el traslado indicando lo que
            llegó (aunque sea cero) y Logística conciliará la diferencia.
          </Banner>
        )}
        {needsAnotherPerson && (
          <Banner tone="blue">Debe conciliarla otra persona de Logística: usted envió o recibió este traslado.</Banner>
        )}
      </Card>

      {receiving && (
        <ReceiveForm
          transfer={transfer}
          onDone={done}
          onStale={stale}
          onCancel={() => { focusAfter.current = 'receive'; setMode(null); }}
        />
      )}

      <ItemsTable transfer={transfer} />

      <Card className="p-5 sm:p-6">
        <h2 className="text-sm font-bold text-gray-700 uppercase tracking-wider font-display mb-3">Seguimiento</h2>
        <Timeline transfer={transfer} />
      </Card>

      {mode === 'cancel' && <CancelDialog transfer={transfer} onClose={() => setMode(null)} onDone={done} onStale={stale} />}
      {mode === 'resolve' && <ResolveDialog transfer={transfer} onClose={() => setMode(null)} onDone={done} onStale={stale} />}
    </div>
  );
}
