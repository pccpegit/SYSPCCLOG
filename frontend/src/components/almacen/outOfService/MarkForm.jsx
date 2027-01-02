import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, PackageX } from 'lucide-react';
import { createOutOfService, getInventory, getOutOfService } from '../../../api/almacen';
import { useActiveWarehouse, useWarehouseDirtyGuard, useWarehouseErrors } from '../../../context/useActiveWarehouse';
import { useToast } from '../../../context/useToast';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import NumberInput from '../../ui/NumberInput';
import ItemCombobox from '../ItemCombobox';
import { RegisteringIn } from '../scope';
import { REGISTERING_IN_ID } from '../registeringIn';
import { Banner, Card, ErrorBlock, Field, LoadingBlock } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import {
  availableStock, formatQty, localISODate, stockShortageMessage, validateQuantity,
} from '../../../utils/almacen';
import {
  NOTE_REQUIRED_CODE, OUT_OF_SERVICE_NOTE_MAX_LENGTH, QUANTITY_CODES, REASONS, describeRecord, mayHaveBeenSaved,
} from '../../../utils/outOfService';
import { parseLoanError } from '../../../utils/toolLoans';

const ITEM_ID = 'oos-item';
const RELOAD_CODES = new Set(['INSUFFICIENT_AVAILABLE_STOCK', 'ITEM_NOT_FOUND', 'SERIALIZED_ITEM_SINGLE_UNIT', 'QUANTITY_MUST_BE_INTEGER']);

/** Whether the pending list already has a record like the one whose send got no answer. */
async function findSent(payload, warehouseId, userId) {
  const res = await getOutOfService({ status: 'open', inventory: payload.inventory_id, page_size: 100 }, warehouseId);
  return (res?.data?.results ?? []).some((r) => r.source === 'SHELF' && r.reported_by?.id === userId
    && Number(r.quantity) === payload.quantity && r.reason === payload.reason
    && r.note === payload.note && r.reported_on === payload.reported_on);
}

/**
 * «Marcar inoperativo»: units on the shelf of the active warehouse. Stays mounted while hidden so
 * nothing typed is lost.
 * - `open`: visible. `version`: changes after every resolution; the available stock is asked again.
 * - `onSaved()`, `onStale()` (reload the list), `onClose()`.
 * - `onDuplicate(message)`: it was already registered; the page closes the panel and warns.
 */
export default function MarkForm({ open, version, userId, onSaved, onStale, onClose, onDuplicate }) {
  const { activeId, isCentral } = useActiveWarehouse();
  const { check } = useWarehouseErrors();
  const { showToast } = useToast();
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const [data, setData] = useState({ status: 'loading', items: [] });
  const [itemId, setItemId] = useState('');
  const [quantity, setQuantity] = useState('');
  const [reason, setReason] = useState('');
  const [note, setNote] = useState('');
  // Only the date the user chooses is kept (`null` = today): the panel stays mounted overnight.
  const [pickedDate, setPickedDate] = useState(null);
  const reportedOn = pickedDate ?? localISODate();
  const [errors, setErrors] = useState({});
  const [submitError, setSubmitError] = useState('');
  const [saved, setSaved] = useState('');
  const [saving, setSaving] = useState(false);
  /** `''`, or what the check said after a send with no answer: 'found' | 'absent' | 'unknown'. */
  const [lost, setLost] = useState('');
  const unverified = useRef(null);
  const inFlight = useRef(false);
  const headingRef = useRef(null);
  const seq = useRef(0);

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
      setErrors((prev) => ({ ...prev, quantity: undefined }));
      load();
    }, 0);
    return () => { clearTimeout(timer); seq.current += 1; };
  }, [load, open, version]);

  const ready = data.status === 'ready';
  useEffect(() => { if (open && ready) headingRef.current?.focus(); }, [open, ready]);
  useWarehouseDirtyGuard(Boolean(itemId || quantity || reason || note));

  const itemById = (items) => items.find((i) => String(i.id) === String(itemId));
  const item = itemById(data.items);
  const serialized = Boolean(item?.serial_number);
  const quantityOf = (current) => (current?.serial_number ? '1' : quantity);

  const shortage = (current) => {
    const asked = Number(quantityOf(current));
    if (!current || !(asked > 0)) return '';
    const available = availableStock(current);
    return asked > available ? stockShortageMessage(current.product_code, available, asked) : '';
  };

  const clearError = (field) => setErrors((prev) => ({ ...prev, [field]: undefined }));
  const change = (setter, field) => (value) => { setter(value); clearError(field); setSaved(''); };

  const validate = (date, current) => {
    const errs = {};
    if (!current) errs.item = 'Seleccione un ítem.';
    const qty = validateQuantity(quantityOf(current), current?.unit) || shortage(current);
    if (qty) errs.quantity = qty;
    if (!reason) errs.reason = 'Indique el motivo.';
    if (!note.trim()) errs.note = 'Explique qué pasó.';
    if (!date) errs.reported_on = 'Indique la fecha.';
    else if (date > localISODate()) errs.reported_on = 'La fecha no puede ser futura.';
    return errs;
  };

  const reset = () => {
    setItemId('');
    setQuantity('');
    setReason('');
    setNote('');
    setPickedDate(null);
    setErrors({});
    setSubmitError('');
    setLost('');
    unverified.current = null;
    headingRef.current?.focus();
  };

  const verify = async () => {
    const payload = unverified.current;
    try {
      const found = await findSent(payload, activeId, userId);
      setLost(found ? 'found' : 'absent');
      if (!found) unverified.current = null;
      return !found;
    } catch (err) {
      check(err);
      setLost('unknown');
      return false;
    }
  };

  const showServerError = (err, sent) => {
    const parsed = parseLoanError(err, 'No se pudo marcar como inoperativo. Intente nuevamente.');
    const { fields } = parsed;
    const short = (err?.response?.data?.items ?? []).find((s) => s.inventory === sent.inventory_id);
    let quantityError = QUANTITY_CODES.has(parsed.code) ? parsed.message : fields.quantity;
    if (short) {
      const held = [['existencias', short.quantity], ['prestado', short.loaned], ['inoperativo', short.unserviceable]]
        .filter(([, value]) => Number(value) > 0)
        .map(([name, value]) => `${name}: ${formatQty(value)}`);
      quantityError = `Disponible: ${formatQty(short.available)}${held.length ? ` (${held.join(', ')})` : ''}.`;
    }
    const byField = {
      item: parsed.code === 'ITEM_NOT_FOUND' ? parsed.message : fields.inventory_id,
      quantity: quantityError,
      reason: fields.reason,
      note: parsed.code === NOTE_REQUIRED_CODE ? parsed.message : fields.note,
      reported_on: fields.reported_on,
    };
    setErrors(byField);
    const marked = Object.values(byField).some(Boolean);
    // What goes next to its field is not repeated below (a shortage keeps the server sentence).
    const onlyByField = marked && (QUANTITY_CODES.has(parsed.code) || parsed.code === NOTE_REQUIRED_CODE || parsed.code === 'ITEM_NOT_FOUND');
    setSubmitError(onlyByField ? '' : fields.warehouse ?? parsed.message);
    if (marked) focusFirstInvalid();
    if (RELOAD_CODES.has(parsed.code)) load();
    return parsed;
  };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current || !ready || lost === 'found') return;
    const date = pickedDate ?? localISODate();
    inFlight.current = true;
    try {
      let items = data.items;
      let errs = validate(date, itemById(items));
      // Stock may have changed since it was asked: check again before refusing.
      if (shortage(itemById(items))) {
        setSaving(true);
        items = (await load()) ?? items;
        errs = validate(date, itemById(items));
      }
      const current = itemById(items);
      setErrors(errs);
      setSubmitError('');
      setSaved('');
      if (Object.keys(errs).length) {
        focusFirstInvalid();
        return;
      }
      setSaving(true);
      // Nothing is sent again until it is known what the previous attempt left.
      if (unverified.current && !(await verify())) return;
      setLost('');
      const sent = {
        inventory_id: Number(itemId), quantity: Number(quantityOf(current)), reason, note: note.trim(), reported_on: date,
      };
      try {
        const { data: record } = await createOutOfService(sent, activeId);
        const message = `Marcado como inoperativo: ${describeRecord(record)}. Ya no cuenta como disponible.`;
        showToast({ type: 'success', message: 'Marcado como inoperativo.' });
        reset();
        setSaved(message);
        // The page changes `version`, which asks for the stock again.
        onSaved?.();
      } catch (err) {
        check(err);
        const parsed = parseLoanError(err, '');
        // The same record was registered seconds ago: nothing to send again.
        if (parsed.code === 'DUPLICATE_OUT_OF_SERVICE') {
          reset();
          onDuplicate(parsed.message);
          return;
        }
        showServerError(err, sent);
        if (mayHaveBeenSaved(parsed.status)) {
          unverified.current = sent;
          setSubmitError('No hubo respuesta del servidor.');
          onStale?.();
          load();
          await verify();
        }
      }
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  if (data.status === 'loading') return <Card><LoadingBlock label="Cargando ítems del almacén…" /></Card>;
  if (data.status === 'error') {
    return <Card><ErrorBlock message="No se pudieron cargar los ítems del almacén." onRetry={() => { setData((p) => ({ ...p, status: 'loading' })); load(); }} /></Card>;
  }

  const available = item ? `Disponible: ${formatQty(availableStock(item))} ${item.unit ?? ''}` : '';
  const quantityError = errors.quantity || shortage(item);

  return (
    <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
      <h2 ref={headingRef} tabIndex={-1} className="text-lg font-bold text-gray-900 font-display focus:outline-none">Marcar inoperativo</h2>
      <RegisteringIn />
      {/* Always mounted: a live region that appears with its text is often not announced. */}
      <div role="status" className="!my-0">
        {saved && <Banner tone="emerald" className="my-4">{saved}</Banner>}
      </div>
      {data.stale && (
        <Banner tone="amber" live>
          No se pudo actualizar lo disponible.{' '}
          <button
            type="button"
            // The warning, and this button, leave when it works.
            onClick={async () => { if (await load()) headingRef.current?.focus(); }}
            className="inline-flex min-h-11 items-center font-semibold underline"
          >
            Reintentar
          </button>
        </Banner>
      )}

      <Card className="p-5 space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-[1fr_11rem] gap-3 sm:items-start">
          <Field label="Ítem" id={ITEM_ID} required error={errors.item} hint={serialized ? `N° de serie: ${item.serial_number}` : undefined}>
            <ItemCombobox
              items={data.items}
              value={itemId}
              onChange={(value) => { setItemId(value); if (serialized) setQuantity(''); clearError('item'); clearError('quantity'); setSaved(''); }}
              requireStock
              siteLocation={!isCentral}
              inputClassName={TOUCH_TEXT}
            />
          </Field>
          <Field label="Cantidad" required error={quantityError} hint={serialized ? `${available}. Equipo con serie: 1 por vez.` : available || 'Como máximo, lo disponible del ítem.'}>
            <NumberInput value={quantityOf(item)} readOnly={serialized} onChange={change(setQuantity, 'quantity')} className={`${inputCls(!!quantityError)} ${TOUCH_TEXT}`} placeholder="0" />
          </Field>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 sm:items-start">
          <Field label="Motivo" required error={errors.reason}>
            <select value={reason} onChange={(e) => change(setReason, 'reason')(e.target.value)} className={`${inputCls(!!errors.reason)} ${TOUCH_TEXT}`}>
              <option value="">Seleccione…</option>
              {REASONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          </Field>
          <Field label="Fecha" required error={errors.reported_on}>
            <input type="date" value={reportedOn} max={localISODate()} onChange={(e) => change(setPickedDate, 'reported_on')(e.target.value)} className={`${inputCls(!!errors.reported_on)} ${TOUCH_TEXT}`} />
          </Field>
        </div>
        <Field label="Nota" required error={errors.note} hint="Qué se dañó o cómo se perdió.">
          <textarea rows={2} maxLength={OUT_OF_SERVICE_NOTE_MAX_LENGTH} value={note} onChange={(e) => change(setNote, 'note')(e.target.value)} className={`${inputCls(!!errors.note)} ${TOUCH_TEXT} resize-none`} />
        </Field>
      </Card>

      {submitError && <Banner tone="red" live="assertive">{submitError}</Banner>}
      {lost === 'found' && (
        <Banner tone="amber" live>
          Puede que sí se haya guardado: ya hay un registro igual en «Pendientes». Revíselo antes de enviar otra vez.
          <span className="flex flex-wrap gap-x-5">
            <button type="button" onClick={reset} className="inline-flex min-h-11 items-center font-semibold underline">Ya quedó registrado: limpiar</button>
            <button type="button" onClick={() => { unverified.current = null; setLost(''); setSubmitError(''); headingRef.current?.focus(); }} className="inline-flex min-h-11 items-center font-semibold underline">Es otro: permitir registrarlo</button>
          </span>
        </Banner>
      )}
      {lost === 'absent' && <Banner tone="amber" live>Se comprobó: no figura en «Pendientes», no se guardó. Puede intentarlo de nuevo.</Banner>}
      {lost === 'unknown' && <Banner tone="amber" live>No se pudo comprobar si se guardó. Revise su conexión; antes de volver a enviar se comprobará.</Banner>}

      <div className="flex flex-col sm:flex-row gap-3">
        <button type="submit" aria-disabled={saving || lost === 'found'} aria-describedby={REGISTERING_IN_ID} className={btnPrimary}>
          {saving ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <PackageX size={16} aria-hidden="true" />}
          {saving ? 'Guardando…' : 'Registrar inoperativo'}
        </button>
        <button type="button" onClick={onClose} className={btnSecondary}>Cerrar</button>
      </div>
    </form>
  );
}
