import { useRef, useState } from 'react';
import { cancelToolLoan } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import HRDialog from '../../rrhh/HRDialog';
import { Banner, Field } from '../ui';
import { TOUCH_TEXT, btnDanger, btnSecondary, inputCls } from '../uiStyles';
import { formatQty } from '../../../utils/almacen';
import { LOAN_NOTE_MAX_LENGTH, parseLoanError } from '../../../utils/toolLoans';

const STALE_CODES = new Set(['LOAN_CLOSED', 'LOAN_HAS_RETURNS', 'LOAN_NOT_FOUND', 'LOAN_STOCK_MISMATCH']);

/** Cancellation of a loan registered by mistake (reason required). */
export default function CancelLoanDialog({ loan, onClose, onDone, onStale }) {
  const { check } = useWarehouseErrors();
  const [reason, setReason] = useState('');
  const [fieldError, setFieldError] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const reasonRef = useRef(null);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    if (!reason.trim()) {
      setFieldError('Escriba el motivo de la anulación.');
      focusFirstInvalid();
      return;
    }
    inFlight.current = true;
    setSaving(true);
    setError('');
    try {
      const { data } = await cancelToolLoan(loan.id, { reason: reason.trim() });
      onDone(data);
    } catch (err) {
      check(err);
      const parsed = parseLoanError(err, 'No se pudo anular el préstamo. Intente nuevamente.');
      if (parsed.fields.reason) {
        setFieldError(parsed.fields.reason);
        focusFirstInvalid();
      } else {
        setError(parsed.message);
      }
      // With no answer the cancellation may have been saved: the list says so.
      if (STALE_CODES.has(parsed.code) || !parsed.status || parsed.status >= 500) onStale();
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <HRDialog
      open
      title="Anular el préstamo"
      description="Anule solo un préstamo registrado por error. Si el préstamo sí se hizo, no lo anule: registre la devolución cuando el material vuelva. El préstamo queda registrado como anulado; no se borra."
      onClose={onClose}
      busy={saving}
      initialFocusRef={reasonRef}
    >
      <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        <p className="text-sm text-gray-700">
          <strong>{loan.inventory.product_code} — {loan.inventory.description}</strong>:{' '}
          {formatQty(loan.quantity)} {loan.inventory.unit} a {loan.worker.name}.
        </p>
        <Field label="Motivo de la anulación" required error={fieldError}>
          <textarea ref={reasonRef} rows={3} maxLength={LOAN_NOTE_MAX_LENGTH} value={reason} onChange={(e) => { setReason(e.target.value); setFieldError(''); }} className={`${inputCls(!!fieldError)} ${TOUCH_TEXT} resize-none`} />
        </Field>
        {error && <Banner tone="red" live="assertive">{error}</Banner>}
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>No anular</button>
          <button type="submit" aria-disabled={saving} className={`${btnDanger} flex-1`}>
            {saving ? 'Anulando…' : 'Anular préstamo'}
          </button>
        </div>
      </form>
    </HRDialog>
  );
}
