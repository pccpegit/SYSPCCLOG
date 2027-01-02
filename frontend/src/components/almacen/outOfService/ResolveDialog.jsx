import { useEffect, useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { getOutOfServiceRecord, repairOutOfService, writeOffOutOfService } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import HRDialog from '../../rrhh/HRDialog';
import NumberInput from '../../ui/NumberInput';
import { Banner, Field } from '../ui';
import { TOUCH_TEXT, btnDanger, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import { formatQty } from '../../../utils/almacen';
import {
  NOTE_REQUIRED_CODE, OUT_OF_SERVICE_NOTE_MAX_LENGTH, QUANTITY_CODES, describeRecord, isLost, mayHaveBeenSaved,
  resolveQuantityError,
} from '../../../utils/outOfService';
import { parseLoanError, plainQty } from '../../../utils/toolLoans';

/** It is already done (by someone else, or by a first send): close and reload, no retry. */
const GONE_CODES = new Set(['OUT_OF_SERVICE_RESOLVED', 'OUT_OF_SERVICE_NOT_FOUND', 'DUPLICATE_RESOLUTION']);
/** This user cannot do it: sending again would change nothing. */
const FORBIDDEN_CODES = new Set(['WRITE_OFF_FORBIDDEN', 'WRITE_OFF_REQUIRES_OTHER_PERSON']);
const WARNING_ID = 'oos-write-off-warning';
/** Only if the server sends no sentence of its own. */
const BUSY_MESSAGE = 'No se registró la baja porque en ese momento se estaba guardando otro ajuste de inventario. Vuelva a intentarlo en unos segundos.';

const MODES = {
  repair: {
    title: 'Marcar como reparado',
    description: 'Lo reparado vuelve a estar disponible.',
    send: repairOutOfService,
    noteLabel: 'Nota de la reparación',
    noteRequired: 'Escriba qué se reparó.',
    submit: 'Marcar como reparado',
    failed: 'No se pudo registrar la reparación. Intente nuevamente.',
  },
  // Same action on a lost record: it turned up.
  recover: {
    title: 'Marcar como recuperado',
    description: 'Lo recuperado vuelve a estar disponible.',
    send: repairOutOfService,
    noteLabel: 'Nota de la recuperación',
    noteHint: 'Explique dónde o cómo apareció.',
    noteRequired: 'Escriba dónde o cómo apareció.',
    submit: 'Marcar como recuperado',
    failed: 'No se pudo registrar la recuperación. Intente nuevamente.',
  },
  writeOff: {
    title: 'Dar de baja',
    description: 'La baja reduce las existencias del almacén, queda registrada en el kardex como un ajuste y no se puede deshacer.',
    send: writeOffOutOfService,
    noteLabel: 'Nota de la baja',
    noteRequired: 'Escriba por qué se da de baja.',
    submit: 'Dar de baja',
    failed: 'No se pudo registrar la baja. Intente nuevamente.',
  },
};

/**
 * «Reparado» (`mode="repair"`, «Recuperado» when the record is a loss) and «Dar de baja»
 * (`mode="writeOff"`) of one record.
 * `onDone(data)` receives `{ resolved, remaining }`; `onGone(message)` when it is no longer
 * pending; `onStale()` asks to reload the list behind.
 */
export default function ResolveDialog({ mode, record: initial, onClose, onDone, onGone, onStale }) {
  const config = MODES[mode === 'repair' && isLost(initial) ? 'recover' : mode];
  const { check } = useWarehouseErrors();
  const [record, setRecord] = useState(initial);
  const [quantity, setQuantity] = useState(() => plainQty(initial.quantity));
  const [note, setNote] = useState('');
  const [errors, setErrors] = useState({});
  const [submitError, setSubmitError] = useState('');
  const [notice, setNotice] = useState('');
  /** `true` when it must not be sent again from here: maybe saved already, or not allowed. */
  const [blocked, setBlocked] = useState(false);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  /** The last send got no answer and the record has not been checked since. */
  const unverified = useRef(false);
  const noteRef = useRef(null);
  const closeRef = useRef(null);
  const messagesRef = useRef(null);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();
  // The submit button leaves when nothing can be sent. Once saving ends: until then «Cerrar» is
  // disabled and cannot take the focus.
  useEffect(() => { if (blocked && !saving) closeRef.current?.focus(); }, [blocked, saving]);
  // The dialog scrolls on short screens: what the server said must be in sight.
  useEffect(() => {
    if (submitError || notice) messagesRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [submitError, notice]);
  const serialized = Boolean(record.inventory.serial_number);

  /**
   * Reads the record again. Resolves `true` when it still stands as `sent`, so it can be sent.
   * `lost`: the send got no answer, so a change may be our own.
   */
  const refreshRecord = async (sent, { lost }) => {
    try {
      const { data } = await getOutOfServiceRecord(sent.id);
      unverified.current = false;
      const same = data.status === 'open' && Number(data.quantity) === Number(sent.quantity);
      if (same) {
        if (lost) setNotice('Se comprobó: no se registró. Puede intentarlo de nuevo.');
        return true;
      }
      if (lost) {
        setBlocked(true);
        setNotice(data.status === 'open'
          ? `Puede que sí se haya registrado: ahora lo pendiente es ${formatQty(data.quantity)} ${data.inventory.unit}. Cierre y revise «Resueltos» antes de repetirlo.`
          : 'El registro ya figura resuelto. Cierre y revíselo en «Resueltos».');
        return false;
      }
      if (data.status !== 'open') {
        onGone('Este registro ya fue resuelto.');
        return false;
      }
      setRecord(data);
      return false;
    } catch (err) {
      check(err);
      const parsed = parseLoanError(err, '');
      if (GONE_CODES.has(parsed.code)) onGone(parsed.message || 'Este registro ya no está pendiente.');
      else if (lost) setNotice('No se pudo comprobar si se registró. Revise su conexión; antes de volver a enviar se comprobará.');
      return false;
    }
  };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current || blocked) return;
    const errs = {};
    const qty = resolveQuantityError(quantity, record);
    if (qty) errs.quantity = qty;
    if (!note.trim()) errs.note = config.noteRequired;
    setErrors(errs);
    setSubmitError('');
    if (Object.keys(errs).length) {
      focusFirstInvalid();
      return;
    }
    inFlight.current = true;
    setSaving(true);
    const sent = record;
    try {
      // Nothing is sent again until it is known what the previous attempt left.
      if (unverified.current && !(await refreshRecord(sent, { lost: true }))) return;
      setNotice('');
      // The quantity always goes: what the user confirmed, not whatever is left by now.
      const { data } = await config.send(sent.id, { quantity: Number(quantity), note: note.trim() });
      onDone(data);
    } catch (err) {
      check(err);
      const parsed = parseLoanError(err, config.failed);
      if (GONE_CODES.has(parsed.code)) {
        onGone(parsed.message);
        return;
      }
      const byQuantity = QUANTITY_CODES.has(parsed.code);
      const fieldErrors = {
        quantity: byQuantity ? parsed.message : parsed.fields.quantity,
        note: parsed.code === NOTE_REQUIRED_CODE ? parsed.message : parsed.fields.note,
      };
      setErrors(fieldErrors);
      if (mayHaveBeenSaved(parsed.status)) {
        unverified.current = true;
        setSubmitError('No hubo respuesta del servidor.');
        onStale();
        await refreshRecord(sent, { lost: true });
        return;
      }
      // A clash of adjustment numbers: nothing changed, the same send can be repeated.
      if (parsed.code === 'WRITE_OFF_BUSY') {
        setSubmitError(parseLoanError(err, BUSY_MESSAGE).message);
        return;
      }
      if (fieldErrors.quantity || fieldErrors.note) {
        focusFirstInvalid();
        // The record on screen may be old (someone resolved a part): show what is pending now.
        if (fieldErrors.quantity) await refreshRecord(sent, { lost: false });
      } else {
        setSubmitError(parsed.fields.warehouse ?? parsed.message);
        if (FORBIDDEN_CODES.has(parsed.code)) setBlocked(true);
      }
      onStale();
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  const amount = resolveQuantityError(quantity, record) ? null : Number(quantity);
  // The button itself names the amount.
  const submitLabel = amount != null
    ? `${config.submit} (${formatQty(amount)} ${record.inventory.unit})`
    : config.submit;

  return (
    <HRDialog open title={config.title} description={config.description} onClose={onClose} busy={saving} initialFocusRef={noteRef}>
      <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        <div className="text-sm text-gray-700">
          <p><strong>{record.inventory.product_code} — {record.inventory.description}</strong></p>
          <p className="text-xs text-gray-600">
            {serialized ? `Serie ${record.inventory.serial_number} · ` : ''}
            Pendiente: {formatQty(record.quantity)} {record.inventory.unit} · {record.warehouse?.name}
          </p>
        </div>
        <Field label="Cantidad" required error={errors.quantity} hint={serialized ? 'Equipo con serie: va completo.' : undefined}>
          <NumberInput value={quantity} readOnly={serialized} onChange={(value) => { setQuantity(value); setErrors((p) => ({ ...p, quantity: undefined })); }} className={`${inputCls(!!errors.quantity)} ${TOUCH_TEXT}`} placeholder="0" />
        </Field>
        <Field label={config.noteLabel} required error={errors.note} hint={config.noteHint}>
          <textarea ref={noteRef} rows={3} maxLength={OUT_OF_SERVICE_NOTE_MAX_LENGTH} value={note} onChange={(e) => { setNote(e.target.value); setErrors((p) => ({ ...p, note: undefined })); }} className={`${inputCls(!!errors.note)} ${TOUCH_TEXT} resize-none`} />
        </Field>
        {mode === 'writeOff' && amount != null && !blocked && (
          <div id={WARNING_ID}>
            <Banner tone="amber">Va a dar de baja <strong>{describeRecord(record, amount)}</strong>. No se puede deshacer.</Banner>
          </div>
        )}
        {(submitError || notice) && (
          <div ref={messagesRef} className="space-y-4">
            {submitError && <Banner tone="red" live="assertive">{submitError}</Banner>}
            {notice && <Banner tone="amber" live>{notice}</Banner>}
          </div>
        )}
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button ref={closeRef} type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>
            {blocked ? 'Cerrar' : 'Cancelar'}
          </button>
          {!blocked && (
            <button
              type="submit"
              aria-disabled={saving}
              aria-describedby={mode === 'writeOff' && amount != null ? WARNING_ID : undefined}
              className={`${mode === 'writeOff' ? btnDanger : btnPrimary} flex-1`}
            >
              {mode === 'writeOff' && !saving && <Trash2 size={15} aria-hidden="true" />}
              {saving ? 'Guardando…' : submitLabel}
            </button>
          )}
        </div>
      </form>
    </HRDialog>
  );
}
