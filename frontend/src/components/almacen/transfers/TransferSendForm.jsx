import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { CheckCircle, Download, Loader2, Plus, Trash2, Truck, Warehouse } from 'lucide-react';
import {
  createTransfer, downloadTransferGuide, getInventory, getTransferDestinations,
} from '../../../api/almacen';
import { useActiveWarehouse, useWarehouseDirtyGuard, useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { useTransferSummary } from '../../../context/transferSummary';
import { useToast } from '../../../context/useToast';
import useFileDownload from '../../../hooks/useFileDownload';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import NumberInput from '../../ui/NumberInput';
import ConfirmModal from '../../ui/ConfirmModal';
import ItemCombobox from '../ItemCombobox';
import { Banner, Card, ErrorBlock, Field, FocusHeading, LoadingBlock } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import {
  compact, formatQty, localISODate, nextLineId, availableStock, stockShortageMessage, validateMovementDate,
  validateQuantity,
} from '../../../utils/almacen';
import {
  NOTE_MAX_LENGTH, describeTransferError, transferErrorCode, transferLineErrors,
} from '../../../utils/transfers';

const newLine = () => ({ id: nextLineId(), inventory: '', quantity: '' });
const emptyHeader = () => ({ destination: '', movement_date: '', notes: '' });

/** Envío de un traslado desde el almacén activo. */
export default function TransferSendForm() {
  const { activeId, scopeName, isCentral } = useActiveWarehouse();
  const { describeDownload, check } = useWarehouseErrors();
  const { refresh } = useTransferSummary();
  const { showToast } = useToast();
  const download = useFileDownload();
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const [data, setData] = useState({ status: 'loading', destinations: [], items: [] });
  const [header, setHeader] = useState(emptyHeader);
  const [lines, setLines] = useState(() => [newLine()]);
  const [errors, setErrors] = useState({ lines: {} });
  const [submitError, setSubmitError] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState(null);
  const inFlight = useRef(false);
  const addButtonRef = useRef(null);
  const focusTimer = useRef(null);
  const seq = useRef(0);

  useEffect(() => () => clearTimeout(focusTimer.current), []);
  const focusLater = (getTarget) => {
    clearTimeout(focusTimer.current);
    focusTimer.current = setTimeout(() => getTarget()?.focus(), 0);
  };

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const [destinations, inventory] = await Promise.all([
        getTransferDestinations(),
        getInventory({ no_page: true }, activeId),
      ]);
      if (mine !== seq.current) return;
      const items = inventory?.data?.results ?? inventory?.data;
      setData({
        status: 'ready',
        destinations: (Array.isArray(destinations?.data) ? destinations.data : []).filter((w) => w.id !== activeId),
        items: Array.isArray(items) ? items : [],
      });
    } catch (err) {
      check(err);
      if (mine === seq.current) setData((prev) => ({ ...prev, status: prev.status === 'ready' ? 'ready' : 'error' }));
    }
  }, [activeId, check]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load]);

  const itemById = (id) => data.items.find((i) => String(i.id) === String(id));
  const destination = data.destinations.find((w) => String(w.id) === String(header.destination));
  const dirty = !result && (Boolean(header.destination || header.movement_date || header.notes.trim())
    || lines.some((l) => l.inventory || l.quantity));
  useWarehouseDirtyGuard(dirty);

  const clearLineError = (id) => setErrors((prev) => {
    if (!prev.lines[id]) return prev;
    const next = { ...prev.lines };
    delete next[id];
    return { ...prev, lines: next };
  });
  const updateLine = (id, field, value) => {
    setLines((prev) => prev.map((l) => (l.id === id ? { ...l, [field]: value } : l)));
    clearLineError(id);
  };
  const setH = (field) => (e) => {
    const { value } = e.target;
    setHeader((prev) => ({ ...prev, [field]: value }));
    setErrors((prev) => ({ ...prev, [field]: undefined }));
  };
  const addLine = () => {
    const line = newLine();
    setLines((prev) => [...prev, line]);
    focusLater(() => document.getElementById(`tr-item-${line.id}`));
  };
  const removeLine = (id) => {
    const index = lines.findIndex((l) => l.id === id);
    const neighbour = lines[index - 1] ?? lines[index + 1];
    setLines((prev) => prev.filter((l) => l.id !== id));
    clearLineError(id);
    focusLater(() => (neighbour && document.getElementById(`tr-item-${neighbour.id}`)) || addButtonRef.current);
  };

  /** Aviso en vivo de stock: lo pedido del ítem contra lo disponible en el origen. */
  const shortage = (line) => {
    const item = itemById(line.inventory);
    const quantity = Number(line.quantity);
    if (!item || !(quantity > 0)) return '';
    const available = availableStock(item);
    return quantity > available ? stockShortageMessage(item.product_code, available, quantity) : '';
  };

  const validate = () => {
    const errs = { lines: {} };
    if (!header.destination) errs.destination = 'Elija a qué almacén va el material.';
    if (header.movement_date) {
      const dateError = validateMovementDate(header.movement_date).error;
      if (dateError) errs.movement_date = dateError;
    }
    const seen = new Set();
    lines.forEach((line) => {
      const item = itemById(line.inventory);
      const lineErrs = {};
      if (!item) lineErrs.item = 'Seleccione un ítem.';
      else if (seen.has(line.inventory)) lineErrs.item = 'Este ítem ya está en otra línea.';
      seen.add(line.inventory);
      const qty = validateQuantity(line.quantity, item?.unit) || shortage(line);
      if (qty) lineErrs.qty = qty;
      if (Object.keys(lineErrs).length) errs.lines[line.id] = lineErrs;
    });
    return errs;
  };

  const review = (event) => {
    event.preventDefault();
    if (inFlight.current || data.status !== 'ready') return;
    const errs = validate();
    setErrors(errs);
    setSubmitError('');
    if (errs.destination || errs.movement_date || Object.keys(errs.lines).length) {
      focusFirstInvalid();
      return;
    }
    setConfirming(true);
  };

  const send = async () => {
    setConfirming(false);
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    const sent = lines.map((l) => ({
      id: l.id, inventory: Number(l.inventory), quantity: Number(l.quantity), code: itemById(l.inventory)?.product_code,
    }));
    try {
      const { data: transfer } = await createTransfer({
        origin: activeId,
        destination: Number(header.destination),
        items: sent.map(({ inventory, quantity }) => ({ inventory, quantity })),
        ...compact({ notes: header.notes.trim(), movement_date: header.movement_date }),
      });
      showToast({ type: 'success', message: `Traslado ${transfer.transfer_number} enviado. Guía ${transfer.guide_number}.` });
      setResult(transfer);
      refresh();
      load();
    } catch (err) {
      check(err);
      const message = describeTransferError(err, 'No se pudo enviar el traslado. Intente nuevamente.');
      const byIndex = transferLineErrors(err, sent);
      const byLine = Object.fromEntries(Object.entries(byIndex)
        .filter(([index]) => sent[index])
        .map(([index, text]) => [sent[index].id, { qty: text }]));
      setErrors({ lines: byLine });
      setSubmitError(message);
      if (Object.keys(byLine).length) focusFirstInvalid();
      // El stock o los almacenes cambiaron: se vuelven a pedir sin borrar lo escrito.
      if (['INSUFFICIENT_STOCK', 'WAREHOUSE_INACTIVE', 'TRANSFER_DESTINATION_INVALID'].includes(transferErrorCode(err))) load();
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  const reset = () => {
    setHeader(emptyHeader());
    setLines([newLine()]);
    setErrors({ lines: {} });
    setSubmitError('');
    setResult(null);
    // El botón pulsado desaparece: el foco vuelve al inicio del formulario.
    focusLater(() => formRef.current?.querySelector('select'));
  };

  if (result) {
    return (
      <Card className="max-w-lg mx-auto p-8 text-center space-y-3">
        <CheckCircle size={40} className="mx-auto text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
        <FocusHeading aria-describedby="transfer-numbers">Traslado enviado</FocusHeading>
        <p className="text-sm text-gray-600">
          El material está en tránsito hasta que {result.destination?.name} confirme lo que llegó.
        </p>
        <dl id="transfer-numbers" className="rounded-xl border border-emerald-200 bg-emerald-50 dark:border-emerald-500/30 dark:bg-emerald-500/10 px-4 py-3 space-y-1">
          <div><dt className="text-xs font-semibold text-gray-600">N° de traslado</dt><dd className="text-xl font-black font-mono text-gray-900">{result.transfer_number}</dd></div>
          <div><dt className="text-xs font-semibold text-gray-600">N° de guía</dt><dd className="text-xl font-black font-mono text-gray-900">{result.guide_number}</dd></div>
        </dl>
        <div className="flex flex-col sm:flex-row gap-3 pt-2">
          <button
            type="button"
            aria-disabled={download.busy}
            onClick={() => download.run(() => downloadTransferGuide(result.id), `${result.guide_number || result.transfer_number}.pdf`, (err) => describeDownload(err, 'No se pudo descargar la guía. Intente nuevamente.'))}
            className={`${btnPrimary} flex-1`}
          >
            <Download size={16} aria-hidden="true" /> Descargar guía (PDF)
          </button>
          <Link to={`/almacen/traslados/${result.id}`} className={`${btnSecondary} flex-1`}>Ver traslado</Link>
        </div>
        <button type="button" onClick={reset} className={`${btnSecondary} w-full`}>Enviar otro traslado</button>
      </Card>
    );
  }

  if (data.status === 'loading') return <Card><LoadingBlock label="Cargando almacenes e ítems…" /></Card>;
  if (data.status === 'error') {
    return <Card><ErrorBlock message="No se pudieron cargar los almacenes y los ítems." onRetry={() => { setData((p) => ({ ...p, status: 'loading' })); load(); }} /></Card>;
  }

  const dateWarning = header.movement_date ? validateMovementDate(header.movement_date).warning : '';

  return (
    <div className="max-w-3xl mx-auto">
      <form ref={formRef} onSubmit={review} noValidate className="space-y-5">
        <div id="transfer-origin" className="flex items-center gap-2.5 rounded-xl border-2 border-emerald-300 bg-emerald-50 dark:border-emerald-500/40 dark:bg-emerald-500/10 px-4 py-3 text-sm text-emerald-900 dark:text-emerald-200">
          <Warehouse size={18} className="shrink-0" aria-hidden="true" />
          <p>Enviando desde: <strong>{scopeName}</strong></p>
        </div>

        <Card className="p-5 sm:p-6 space-y-5">
          {data.destinations.length === 0 && (
            <Banner tone="amber">No hay ningún otro almacén al que enviar. Pida a Logística que cree el almacén de obra.</Banner>
          )}
          <Field label="Almacén de destino" required error={errors.destination}>
              <select value={header.destination} onChange={setH('destination')} className={`${inputCls(!!errors.destination)} ${TOUCH_TEXT}`}>
                <option value="">Seleccione…</option>
                {data.destinations.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
              </select>
            </Field>
        </Card>

        <Card className="p-5 sm:p-6 space-y-4">
          <h2 className="text-xs font-semibold text-gray-500 uppercase tracking-wide font-display">Material que envía</h2>
          {lines.map((line, index) => {
            const item = itemById(line.inventory);
            const itemError = errors.lines[line.id]?.item;
            const qtyError = errors.lines[line.id]?.qty || shortage(line);
            return (
              <fieldset key={line.id} className="rounded-xl border border-gray-200 p-3 space-y-3">
                <legend className="px-1 text-xs font-semibold text-gray-600">Ítem {index + 1}</legend>
                <div className="grid grid-cols-1 sm:grid-cols-[1fr_10rem_auto] gap-3 sm:items-start">
                  <Field label="Ítem" id={`tr-item-${line.id}`} required error={itemError}>
                    <ItemCombobox
                      items={data.items}
                      value={line.inventory}
                      onChange={(value) => updateLine(line.id, 'inventory', value)}
                      requireStock
                      siteLocation={!isCentral}
                      inputClassName={TOUCH_TEXT}
                    />
                  </Field>
                  <Field
                    label="Cantidad"
                    required
                    error={qtyError}
                    hint={item ? `Disponible: ${formatQty(availableStock(item))} ${item.unit ?? ''}` : undefined}
                  >
                    <NumberInput value={line.quantity} onChange={(value) => updateLine(line.id, 'quantity', value)} className={`${inputCls(!!qtyError)} ${TOUCH_TEXT}`} placeholder="0" />
                  </Field>
                  <button
                    type="button"
                    onClick={() => removeLine(line.id)}
                    disabled={lines.length === 1}
                    aria-label={`Quitar el ítem ${index + 1}`}
                    className={`${btnSecondary} sm:mt-[1.4rem]`}
                  >
                    <Trash2 size={16} aria-hidden="true" /> <span className="sm:sr-only">Quitar</span>
                  </button>
                </div>
              </fieldset>
            );
          })}
          <button ref={addButtonRef} type="button" onClick={addLine} className={btnSecondary}>
            <Plus size={16} aria-hidden="true" /> Agregar ítem
          </button>
        </Card>

        <Card className="p-5 sm:p-6 space-y-5">
            <Field className="sm:max-w-xs" label="Fecha (opcional)" error={errors.movement_date} hint="Si la deja vacía, se usa la de hoy.">
              <input type="date" value={header.movement_date} max={localISODate()} onChange={setH('movement_date')} className={`${inputCls(!!errors.movement_date)} ${TOUCH_TEXT}`} />
            </Field>
          {dateWarning && <Banner tone="amber" live>{dateWarning}</Banner>}
          <Field label="Nota (opcional)">
            <textarea rows={2} maxLength={NOTE_MAX_LENGTH} value={header.notes} onChange={setH('notes')} className={`${inputCls()} ${TOUCH_TEXT} resize-none`} />
          </Field>
        </Card>

        {submitError && <Banner tone="red" live="assertive">{submitError}</Banner>}

        <button type="submit" aria-disabled={saving} aria-describedby="transfer-origin" className={`${btnPrimary} w-full sm:w-auto`}>
          {saving ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Truck size={16} aria-hidden="true" />}
          {saving ? 'Enviando…' : 'Revisar y enviar'}
        </button>
      </form>

      <ConfirmModal
        isOpen={confirming}
        title="¿Enviar el traslado?"
        message={`El material sale ahora del stock de ${scopeName} y queda en tránsito hasta que ${destination?.name ?? 'el destino'} confirme lo que llegó.`}
        confirmText="Enviar traslado"
        cancelText="Seguir editando"
        confirmColor="bg-emerald-700 hover:bg-emerald-800"
        onCancel={() => setConfirming(false)}
        onConfirm={send}
      >
        <p className="text-sm text-gray-700">De <strong>{scopeName}</strong> a <strong>{destination?.name}</strong>.</p>
        <ul tabIndex={0} aria-label="Material que se envía" className="mt-2 max-h-40 overflow-y-auto space-y-1 text-sm text-gray-700">
          {lines.map((l) => {
            const item = itemById(l.inventory);
            return <li key={l.id}>{item?.product_code} — {item?.description}: <strong>{formatQty(l.quantity)} {item?.unit}</strong></li>;
          })}
        </ul>
      </ConfirmModal>
    </div>
  );
}
