import { useRef, useState } from 'react';
import { cancelTransfer, resolveTransferDifference } from '../../../api/almacen';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import HRDialog from '../../rrhh/HRDialog';
import { Banner, Field } from '../ui';
import { TOUCH_TEXT, btnDanger, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import {
  NOTE_MAX_LENGTH, REASON_MAX_LENGTH, RESOLUTIONS, STALE_CODES, describeTransferError, missingQty, transferErrorCode,
} from '../../../utils/transfers';
import { formatQty } from '../../../utils/almacen';

/** Envío de una acción del diálogo: protege del doble clic y distingue el traslado ya cambiado. */
function useDialogAction(onStale) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const inFlight = useRef(false);
  const run = async (request, onDone, fallback) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    setError('');
    try {
      const { data } = await request();
      onDone(data);
    } catch (err) {
      const message = describeTransferError(err, fallback);
      if (STALE_CODES.has(transferErrorCode(err))) onStale(message);
      else setError(message);
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };
  return { saving, error, run };
}

export function CancelDialog({ transfer, onClose, onDone, onStale }) {
  const [reason, setReason] = useState('');
  const [fieldError, setFieldError] = useState('');
  const reasonRef = useRef(null);
  const { saving, error, run } = useDialogAction(onStale);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const submit = (event) => {
    event.preventDefault();
    if (!reason.trim()) {
      setFieldError('Escriba el motivo de la anulación.');
      focusFirstInvalid();
      return;
    }
    run(() => cancelTransfer(transfer.id, { reason: reason.trim() }), (data) => onDone(data, 'Traslado anulado.'),
      'No se pudo anular el traslado. Intente nuevamente.');
  };

  return (
    <HRDialog
      open
      title="Anular el traslado"
      description={`Anule solo si el material no va a llegar a ${transfer.destination.name}. Lo enviado vuelve al stock de ${transfer.origin.name} y ya no se podrá recibir. El traslado queda registrado como anulado; no se borra.`}
      onClose={onClose}
      busy={saving}
      initialFocusRef={reasonRef}
    >
      <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        <Field label="Motivo de la anulación" required error={fieldError}>
          <textarea ref={reasonRef} rows={3} maxLength={REASON_MAX_LENGTH} value={reason} onChange={(e) => { setReason(e.target.value); setFieldError(''); }} className={`${inputCls(!!fieldError)} ${TOUCH_TEXT} resize-none`} />
        </Field>
        {error && <Banner tone="red" live="assertive">{error}</Banner>}
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>No anular</button>
          <button type="submit" aria-disabled={saving} className={`${btnDanger} flex-1`}>
            {saving ? 'Anulando…' : 'Anular traslado'}
          </button>
        </div>
      </form>
    </HRDialog>
  );
}

export function ResolveDialog({ transfer, onClose, onDone, onStale }) {
  const [action, setAction] = useState('');
  const [note, setNote] = useState('');
  const [errors, setErrors] = useState({});
  const firstRef = useRef(null);
  const { saving, error, run } = useDialogAction(onStale);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const missing = (transfer.items ?? []).filter((l) => l.quantity_received != null
    && missingQty(l.quantity_sent, l.quantity_received) > 0);
  const confirmLabel = {
    RETURN_TO_ORIGIN: 'Conciliar y devolver', WRITE_OFF: 'Conciliar y dar de baja',
  }[action] ?? 'Conciliar';

  const submit = (event) => {
    event.preventDefault();
    const errs = {};
    if (!action) errs.action = 'Elija qué hacer con lo que faltó.';
    if (!note.trim()) errs.note = 'Escriba la nota de la conciliación.';
    setErrors(errs);
    if (errs.action || errs.note) {
      focusFirstInvalid();
      return;
    }
    run(() => resolveTransferDifference(transfer.id, { action, note: note.trim() }),
      (data) => onDone(data, 'Diferencia conciliada.'), 'No se pudo conciliar la diferencia. Intente nuevamente.');
  };

  return (
    <HRDialog
      open
      title="Conciliar la diferencia"
      description="Decida qué pasa con lo que no llegó. No se puede cambiar después."
      onClose={onClose}
      busy={saving}
      initialFocusRef={firstRef}
    >
      <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        {missing.length > 0 && (
          <div className="text-sm text-gray-700">
            <p className="font-semibold text-gray-800">No llegó:</p>
            <ul aria-label="Lo que no llegó" tabIndex={0} className="max-h-32 overflow-y-auto">
              {missing.map((l) => (
                <li key={l.inventory.id}>
                  {l.inventory.product_code} — {l.inventory.description}:{' '}
                  <strong>{formatQty(missingQty(l.quantity_sent, l.quantity_received))} {l.inventory.unit}</strong>
                </li>
              ))}
            </ul>
          </div>
        )}
        <fieldset aria-describedby={errors.action ? 'resolve-action-error' : undefined} className="space-y-2">
          <legend className="text-xs font-semibold text-gray-600 mb-1.5">Qué hacer con lo que faltó</legend>
          {RESOLUTIONS.map((r, index) => (
            <label key={r.value} className="flex gap-3 rounded-xl border border-gray-200 p-3 cursor-pointer has-[:checked]:border-emerald-600 has-[:checked]:ring-1 has-[:checked]:ring-emerald-600">
              <input
                ref={index === 0 ? firstRef : undefined}
                type="radio"
                name="resolution"
                value={r.value}
                checked={action === r.value}
                onChange={() => { setAction(r.value); setErrors((p) => ({ ...p, action: undefined })); }}
                aria-invalid={errors.action && index === 0 ? true : undefined}
                aria-labelledby={`resolution-${r.value}`}
                aria-describedby={errors.action && index === 0 ? `resolve-action-error resolution-${r.value}-help` : `resolution-${r.value}-help`}
                className="mt-1 h-4 w-4 shrink-0 accent-emerald-700"
              />
              <span className="text-sm">
                <span id={`resolution-${r.value}`} className="block font-semibold text-gray-900">{r.label}</span>
                <span id={`resolution-${r.value}-help`} className="block text-gray-600">{r.explain(transfer.origin.name)}</span>
              </span>
            </label>
          ))}
          {errors.action && <p id="resolve-action-error" className="text-xs font-medium text-red-600 dark:text-red-400">{errors.action}</p>}
        </fieldset>
        {transfer.request && action && (
          <Banner tone="blue" live>
            {action === 'RETURN_TO_ORIGIN'
              ? `Lo que faltó se descontará de lo entregado al requerimiento ${transfer.request.request_number} y podrá volver a entregarse, siempre que el requerimiento todavía admita cambios en sus entregas. Si no, seguirá figurando como entregado.`
              : `El requerimiento ${transfer.request.request_number} seguirá contando como entregado lo que faltó.`}
          </Banner>
        )}
        <Field label="Nota" required error={errors.note}>
          <textarea rows={3} maxLength={NOTE_MAX_LENGTH} value={note} onChange={(e) => { setNote(e.target.value); setErrors((p) => ({ ...p, note: undefined })); }} className={`${inputCls(!!errors.note)} ${TOUCH_TEXT} resize-none`} />
        </Field>
        {error && <Banner tone="red" live="assertive">{error}</Banner>}
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>Cancelar</button>
          <button type="submit" aria-disabled={saving} className={`${btnPrimary} flex-1`}>
            {saving ? 'Guardando…' : confirmLabel}
          </button>
        </div>
      </form>
    </HRDialog>
  );
}
