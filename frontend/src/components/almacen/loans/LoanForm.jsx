import { useCallback, useEffect, useRef, useState } from 'react';
import { HandHelping, Loader2, Plus, Trash2 } from 'lucide-react';
import { createToolLoans, getInventory } from '../../../api/almacen';
import { useActiveWarehouse, useWarehouseDirtyGuard, useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { useToast } from '../../../context/useToast';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import NumberInput from '../../ui/NumberInput';
import ItemCombobox from '../ItemCombobox';
import WorkerCombobox from '../WorkerCombobox';
import { RegisteringIn } from '../scope';
import { REGISTERING_IN_ID } from '../registeringIn';
import { Banner, Card, ErrorBlock, Field, LoadingBlock } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import {
  availableStock, formatQty, localISODate, nextLineId, stockShortageMessage, validateQuantity,
} from '../../../utils/almacen';
import { LOAN_KINDS, LOAN_NOTE_MAX_LENGTH, MAX_LOAN_LINES, newRequestKey, parseLoanError } from '../../../utils/toolLoans';
import RepeatLoanDialog from './RepeatLoanDialog';

const WORKER_ID = 'loan-worker';
const newLine = (initial) => ({ id: nextLineId(), inventory: '', quantity: '', note: '', ...initial });
const WORKER_CODES = new Set(['WORKER_REQUIRED', 'WORKER_NOT_FOUND', 'WORKER_INACTIVE']);
const RELOAD_CODES = new Set(['INSUFFICIENT_AVAILABLE_STOCK', 'ITEM_NOT_FOUND', 'SERIALIZED_ITEM_SINGLE_UNIT', 'QUANTITY_MUST_BE_INTEGER']);
const LINE_FIELDS = { inventory_id: 'item', quantity: 'qty', note: 'note' };

/**
 * «Prestar»: one worker, several items, from the active warehouse. Stays mounted while hidden so
 * nothing typed is lost.
 * - `open`: visible; on opening the focus goes to the worker.
 * - `version`: changes after every return or cancellation. The available stock is asked again on
 *   every opening and on every change; what was typed stays.
 * - `initial`: prefill («Volver a prestar»): `{ worker, position, kind, lines: [{ inventory, quantity }] }`
 *   with the `worker` shape of `WorkerCombobox`. Read on mount only: remount with another `key`.
 * - `onSaved()`, `onStale()` (reload the lists), `onClose()`, `onDirtyChange(dirty)`.
 */
export default function LoanForm({ open, version, initial, onSaved, onStale, onClose, onDirtyChange }) {
  const { activeId, isCentral } = useActiveWarehouse();
  const { check } = useWarehouseErrors();
  const { showToast } = useToast();
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const [data, setData] = useState({ status: 'loading', items: [] });
  const [worker, setWorker] = useState(initial?.worker ?? null);
  const [position, setPosition] = useState(initial?.position ?? '');
  const [kind, setKind] = useState(initial?.kind ?? 'REGULAR');
  // Only the date the user chooses is kept (`null` = today): the panel stays mounted overnight.
  const [pickedDate, setPickedDate] = useState(null);
  const loanDate = pickedDate ?? localISODate();
  const [dueDate, setDueDate] = useState('');
  const [lines, setLines] = useState(() => (initial?.lines?.length ? initial.lines.map(newLine) : [newLine()]));
  const [errors, setErrors] = useState({ lines: {} });
  const [submitError, setSubmitError] = useState({ message: '', code: '' });
  const [saved, setSaved] = useState({ message: '', repeated: false });
  const [confirmingNew, setConfirmingNew] = useState(false);
  const [renewed, setRenewed] = useState(false);
  const [saving, setSaving] = useState(false);
  // The same key on every retry of this form; a new one only after saving.
  const [requestKey, setRequestKey] = useState(newRequestKey);
  const inFlight = useRef(false);
  const addButtonRef = useRef(null);
  const submitRef = useRef(null);
  const focusTimer = useRef(null);
  const seq = useRef(0);

  useEffect(() => () => clearTimeout(focusTimer.current), []);
  const focusLater = useCallback((getTarget) => {
    clearTimeout(focusTimer.current);
    focusTimer.current = setTimeout(() => getTarget()?.focus(), 0);
  }, []);
  const focusWorker = useCallback(() => focusLater(() => document.getElementById(WORKER_ID)), [focusLater]);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const res = await getInventory({ no_page: true }, activeId);
      if (mine !== seq.current) return;
      const items = res?.data?.results ?? res?.data;
      const list = Array.isArray(items) ? items : [];
      setData({ status: 'ready', items: list, stale: false });
      return list;
    } catch (err) {
      check(err);
      // With items on screen they stay, marked as possibly out of date.
      if (mine === seq.current) setData((prev) => ({ ...prev, status: prev.status === 'ready' ? 'ready' : 'error', stale: true }));
    }
  }, [activeId, check]);

  useEffect(() => {
    if (!open) return undefined;
    const timer = setTimeout(() => {
      // What the server said about a quantity belonged to the previous stock.
      setErrors((prev) => ({
        ...prev,
        lines: Object.fromEntries(Object.entries(prev.lines).map(([id, line]) => [id, { ...line, qty: undefined }])),
      }));
      load();
    }, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load, open, version]);

  const ready = data.status === 'ready';
  useEffect(() => { if (open && ready) focusWorker(); }, [open, ready, focusWorker]);

  const dirty = Boolean(worker || position.trim() || dueDate || lines.some((l) => l.inventory || l.quantity || l.note));
  useWarehouseDirtyGuard(dirty);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);

  const itemById = (id, items = data.items) => items.find((i) => String(i.id) === String(id));
  const isSerialized = (item) => Boolean(item?.serial_number);
  const quantityOf = (line, items) => (isSerialized(itemById(line.inventory, items)) ? '1' : line.quantity);

  const clearError = (field) => setErrors((prev) => ({ ...prev, [field]: undefined }));
  const updateLine = (id, field, value) => {
    setLines((prev) => prev.map((l) => (l.id === id
      ? { ...l, [field]: value, ...(field === 'inventory' && isSerialized(itemById(l.inventory)) ? { quantity: '' } : {}) }
      : l)));
    setErrors((prev) => {
      const next = { ...prev.lines };
      delete next[id];
      return { ...prev, lines: next };
    });
  };
  const addLine = () => {
    const line = newLine();
    setLines((prev) => [...prev, line]);
    focusLater(() => document.getElementById(`loan-item-${line.id}`));
  };
  const removeLine = (id) => {
    const index = lines.findIndex((l) => l.id === id);
    const neighbour = lines[index - 1] ?? lines[index + 1];
    setLines((prev) => prev.filter((l) => l.id !== id));
    focusLater(() => (neighbour && document.getElementById(`loan-item-${neighbour.id}`)) || addButtonRef.current);
  };

  /** Live warning: what is asked against what is available in the warehouse. */
  const shortage = (line, items) => {
    const item = itemById(line.inventory, items);
    const quantity = Number(quantityOf(line, items));
    if (!item || !(quantity > 0)) return '';
    const available = availableStock(item);
    return quantity > available ? stockShortageMessage(item.product_code, available, quantity) : '';
  };

  const validate = (date, items) => {
    const errs = { lines: {}, short: false };
    if (!worker) errs.worker = 'Indique el trabajador: elíjalo de la lista o escriba su nombre.';
    if (!date) errs.loan_date = 'Indique la fecha del préstamo.';
    else if (date > localISODate()) errs.loan_date = 'La fecha no puede ser futura.';
    if (kind !== 'DAILY' && dueDate && date && dueDate < date) {
      errs.due_date = 'La devolución prevista no puede ser anterior al préstamo.';
    }
    const seen = new Set();
    lines.forEach((line) => {
      const item = itemById(line.inventory, items);
      const lineErrs = {};
      if (!item) lineErrs.item = 'Seleccione un ítem.';
      else if (seen.has(line.inventory)) lineErrs.item = 'Este ítem ya está en otra línea.';
      seen.add(line.inventory);
      const invalid = validateQuantity(quantityOf(line, items), item?.unit);
      const lacking = invalid ? '' : shortage(line, items);
      if (lacking) errs.short = true;
      const qty = invalid || lacking;
      if (qty) lineErrs.qty = qty;
      if (Object.keys(lineErrs).length) errs.lines[line.id] = lineErrs;
    });
    return errs;
  };

  const showServerError = (err, sent) => {
    const parsed = parseLoanError(err, 'No se pudo registrar el préstamo. Intente nuevamente.');
    const { fields } = parsed;
    const byLine = {};
    parsed.lines.forEach(({ index, field, message }) => {
      const line = sent[index];
      if (line && LINE_FIELDS[field]) byLine[line.id] = { ...byLine[line.id], [LINE_FIELDS[field]]: message };
    });
    (err?.response?.data?.items ?? []).forEach((short) => {
      const line = sent.find((l) => l.inventory_id === short.inventory);
      if (!line) return;
      const held = [['existencias', short.quantity], ['prestado', short.loaned], ['inoperativo', short.unserviceable]]
        .filter(([, value]) => Number(value) > 0)
        .map(([name, value]) => `${name}: ${formatQty(value)}`);
      byLine[line.id] = {
        qty: `Disponible: ${formatQty(short.available)}${held.length ? ` (${held.join(', ')})` : ''}.`,
      };
    });
    const workerError = fields.personal ?? fields.worker_name ?? (WORKER_CODES.has(parsed.code) ? parsed.message : undefined);
    setErrors({
      lines: byLine,
      worker: workerError,
      position: fields.worker_position,
      kind: fields.kind,
      loan_date: fields.loan_date,
      due_date: fields.due_date,
    });
    setSubmitError({ message: fields.items ?? fields.warehouse ?? fields.request_key ?? parsed.message, code: parsed.code });
    // A chosen worker is not an invalid control: it takes the focus by id.
    if (workerError) focusWorker();
    else focusFirstInvalid();
    if (RELOAD_CODES.has(parsed.code)) load();
    if (parsed.code === 'REQUEST_KEY_REUSED') onStale?.();
  };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current || !ready) return;
    const date = pickedDate ?? localISODate();
    let items = data.items;
    let errs = validate(date, items);
    inFlight.current = true;
    // Someone else may have received or returned stock since it was asked: check again first.
    if (errs.short) {
      setSaving(true);
      items = (await load()) ?? items;
      errs = validate(date, items);
    }
    setErrors(errs);
    setSubmitError({ message: '', code: '' });
    setSaved({ message: '', repeated: false });
    setRenewed(false);
    if (errs.worker || errs.loan_date || errs.due_date || Object.keys(errs.lines).length) {
      inFlight.current = false;
      setSaving(false);
      focusFirstInvalid();
      return;
    }
    setSaving(true);
    const sent = lines.map((l) => ({
      id: l.id, inventory_id: Number(l.inventory), quantity: Number(quantityOf(l, items)), note: l.note.trim(),
    }));
    try {
      const { data: batch, status } = await createToolLoans({
        ...(worker.kind === 'personal'
          ? { personal: worker.id }
          : { worker_name: worker.name, ...(position.trim() ? { worker_position: position.trim() } : {}) }),
        kind,
        loan_date: date,
        ...(kind !== 'DAILY' && dueDate ? { due_date: dueDate } : {}),
        request_key: requestKey,
        items: sent.map(({ inventory_id, quantity, note }) => ({ inventory_id, quantity, ...(note ? { note } : {}) })),
      }, activeId);
      const count = batch?.loans?.length ?? sent.length;
      // 200: this key had already saved a loan; the server answers with what it kept then.
      const repeated = status === 200;
      const message = repeated
        ? 'Este préstamo ya estaba registrado; no se registró otra vez. Revise en «Vigentes» lo que quedó guardado.'
        : `Préstamo registrado a ${worker.name}: ${count} ${count === 1 ? 'ítem' : 'ítems'}.`;
      showToast({ type: repeated ? 'info' : 'success', message });
      setSaved({ message, repeated });
      // Ready for the next worker: the kind stays, the rest starts over.
      setRequestKey(newRequestKey());
      setWorker(null);
      setPosition('');
      setPickedDate(null);
      setDueDate('');
      setLines([newLine()]);
      setErrors({ lines: {} });
      focusWorker();
      // The page changes `version`, which asks for the stock again.
      onSaved?.();
    } catch (err) {
      check(err);
      showServerError(err, sent);
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  const startOver = () => {
    setConfirmingNew(false);
    setRequestKey(newRequestKey());
    setSubmitError({ message: '', code: '' });
    setRenewed(true);
    // After the dialog has handed the focus back to the button that is leaving.
    focusLater(() => submitRef.current);
  };

  if (data.status === 'loading') return <Card><LoadingBlock label="Cargando ítems del almacén…" /></Card>;
  if (data.status === 'error') {
    return <Card><ErrorBlock message="No se pudieron cargar los ítems del almacén." onRetry={() => { setData((p) => ({ ...p, status: 'loading' })); load(); }} /></Card>;
  }

  return (
    <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
      <RegisteringIn />
      {saved.message && (
        <Banner tone={saved.repeated ? 'amber' : 'emerald'} live>
          {saved.message}{saved.repeated ? '' : ' Puede registrar el siguiente.'}
        </Banner>
      )}
      {data.stale && (
        <Banner tone="amber" live>
          No se pudo actualizar lo disponible.{' '}
          <button type="button" onClick={load} className="font-semibold underline">Reintentar</button>
        </Banner>
      )}

      <Card className="p-5 space-y-4">
        <Field label="Trabajador" id={WORKER_ID} required error={errors.worker}>
          <WorkerCombobox
            value={worker}
            onChange={(value) => { setWorker(value); setPosition(''); clearError('worker'); setSaved({ message: '', repeated: false }); }}
            manualNotice="Este trabajador no figura en Personal; el préstamo se registrará con el nombre escrito."
            hint="Escriba el nombre, o el DNI o fotocheck completos."
            // A document number must never end up stored as the worker's name.
            manualNameOnly
          />
        </Field>
        {worker?.kind === 'manual' && (
          <Field label="Cargo (opcional)" error={errors.position}>
            <input type="text" maxLength={200} value={position} onChange={(e) => { setPosition(e.target.value); clearError('position'); }} className={`${inputCls(!!errors.position)} ${TOUCH_TEXT}`} />
          </Field>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 sm:items-start">
          <Field label="Tipo" required error={errors.kind}>
            <select value={kind} onChange={(e) => { setKind(e.target.value); clearError('kind'); clearError('due_date'); }} className={`${inputCls(!!errors.kind)} ${TOUCH_TEXT}`}>
              {LOAN_KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </select>
          </Field>
          <Field label="Fecha" required error={errors.loan_date}>
            <input type="date" value={loanDate} max={localISODate()} onChange={(e) => { setPickedDate(e.target.value); clearError('loan_date'); }} className={`${inputCls(!!errors.loan_date)} ${TOUCH_TEXT}`} />
          </Field>
          {kind !== 'DAILY' && (
            <Field label="Devolución prevista (opcional)" error={errors.due_date}>
              <input type="date" value={dueDate} min={loanDate || undefined} onChange={(e) => { setDueDate(e.target.value); clearError('due_date'); }} className={`${inputCls(!!errors.due_date)} ${TOUCH_TEXT}`} />
            </Field>
          )}
        </div>
        {kind === 'DAILY' && <p className="text-xs text-gray-600">Un préstamo diario se devuelve el mismo día.</p>}
      </Card>

      <Card className="p-5 space-y-3">
        <h3 className="text-xs font-semibold text-gray-500 uppercase tracking-wide font-display">Qué se presta</h3>
        {lines.map((line, index) => {
          const item = itemById(line.inventory);
          const lineErrors = errors.lines[line.id] ?? {};
          const qtyError = lineErrors.qty || shortage(line);
          const serialized = isSerialized(item);
          const available = item ? `Disponible: ${formatQty(availableStock(item))} ${item.unit ?? ''}` : '';
          return (
            <fieldset key={line.id} className="rounded-xl border border-gray-200 p-3 space-y-3">
              <legend className="px-1 text-xs font-semibold text-gray-600">Ítem {index + 1}</legend>
              <div className="grid grid-cols-1 sm:grid-cols-[1fr_11rem_auto] gap-3 sm:items-start">
                <Field label="Ítem" id={`loan-item-${line.id}`} required error={lineErrors.item} hint={serialized ? `Serie: ${item.serial_number}` : undefined}>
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
                  hint={serialized ? `${available}. Equipo con serie: se presta 1 por vez.` : available || undefined}
                >
                  <NumberInput value={quantityOf(line)} readOnly={serialized} onChange={(value) => updateLine(line.id, 'quantity', value)} className={`${inputCls(!!qtyError)} ${TOUCH_TEXT}`} placeholder="0" />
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
              <Field label="Nota (opcional)" error={lineErrors.note}>
                <input type="text" maxLength={LOAN_NOTE_MAX_LENGTH} value={line.note} onChange={(e) => updateLine(line.id, 'note', e.target.value)} className={`${inputCls(!!lineErrors.note)} ${TOUCH_TEXT}`} />
              </Field>
            </fieldset>
          );
        })}
        <button ref={addButtonRef} type="button" onClick={addLine} disabled={lines.length >= MAX_LOAN_LINES} className={btnSecondary}>
          <Plus size={16} aria-hidden="true" /> Agregar ítem
        </button>
      </Card>

      {submitError.message && (
        <Banner tone="red" live="assertive">
          {submitError.message}
          {submitError.code === 'REQUEST_KEY_REUSED' && (
            <button type="button" onClick={() => setConfirmingNew(true)} className="mt-2 flex min-h-11 items-center font-semibold underline">
              Registrar como préstamo nuevo
            </button>
          )}
        </Banner>
      )}

      {renewed && <Banner tone="blue" live>Pulse «Registrar préstamo» para enviarlo como préstamo nuevo.</Banner>}
      {confirmingNew && worker && (
        <RepeatLoanDialog worker={worker} warehouseId={activeId} onClose={() => setConfirmingNew(false)} onConfirm={startOver} />
      )}

      <div className="flex flex-col sm:flex-row gap-3">
        <button ref={submitRef} type="submit" aria-disabled={saving} aria-describedby={REGISTERING_IN_ID} className={btnPrimary}>
          {saving ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <HandHelping size={16} aria-hidden="true" />}
          {saving ? 'Guardando…' : 'Registrar préstamo'}
        </button>
        <button type="button" onClick={onClose} className={btnSecondary}>Cerrar</button>
      </div>
    </form>
  );
}
