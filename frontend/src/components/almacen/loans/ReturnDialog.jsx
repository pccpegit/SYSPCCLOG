import { useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { returnToolLoans } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import HRDialog from '../../rrhh/HRDialog';
import NumberInput from '../../ui/NumberInput';
import { Banner, Field } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import { formatISODate, formatQty, localISODate } from '../../../utils/almacen';
import {
  LOAN_NOTE_MAX_LENGTH, RETURN_CONDITIONS, parseLoanError, plainQty, returnQuantityError,
} from '../../../utils/toolLoans';
import syncReturnLines from './syncReturnLines';

const FORM_ID = 'loan-return-form';
/** What the screen shows is no longer true: reload the list behind the dialog. */
const STALE_CODES = new Set(['DUPLICATE_RETURN', 'LOAN_CLOSED', 'LOAN_NOT_FOUND', 'RETURN_EXCEEDS_PENDING', 'LOAN_STOCK_MISMATCH']);

/** The pending quantities on screen are old: ask for them again. */
const SYNC_CODES = new Set(['RETURN_EXCEEDS_PENDING', 'LOAN_CLOSED', 'LOAN_NOT_FOUND']);

const lineOf = (loan) => ({ loan, quantity: plainQty(loan.pending_quantity), condition: 'OK', note: '' });

/**
 * Return of one or several loans of the same warehouse, one condition per loan.
 * `onDone(data)` receives `{ returns, loans, out_of_service }`; `onStale()` asks to reload.
 */
export default function ReturnDialog({ loans, warehouseId, onClose, onDone, onStale }) {
  const { check } = useWarehouseErrors();
  const [lines, setLines] = useState(() => loans.map(lineOf));
  // Only a chosen date is kept (`null` = today): the dialog may stay open past midnight.
  const [pickedDate, setPickedDate] = useState(null);
  const returnedOn = pickedDate ?? localISODate();
  /** The last send got no answer and what is pending has not been checked since. */
  const unverified = useRef(false);
  const [errors, setErrors] = useState({ lines: {} });
  const [submitError, setSubmitError] = useState('');
  const [notices, setNotices] = useState([]);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const dateRef = useRef(null);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();
  // Nothing can be returned before it was lent.
  const minDate = lines.reduce((max, l) => (l.loan.loan_date > max ? l.loan.loan_date : max), '');

  const update = (id, field, value) => {
    setLines((prev) => prev.map((l) => (l.loan.id === id ? { ...l, [field]: value } : l)));
    setErrors((prev) => ({ ...prev, lines: { ...prev.lines, [id]: { ...prev.lines[id], [field]: undefined } } }));
  };

  const validate = (date) => {
    const errs = { lines: {} };
    if (!date) errs.returned_on = 'Indique la fecha de devolución.';
    else if (date > localISODate()) errs.returned_on = 'La fecha no puede ser futura.';
    else if (date < minDate) errs.returned_on = `La fecha no puede ser anterior al préstamo (${formatISODate(minDate)}).`;
    lines.forEach(({ loan, quantity, condition, note }) => {
      const line = {};
      const qty = returnQuantityError(quantity, loan);
      if (qty) line.quantity = qty;
      if (condition !== 'OK' && !note.trim()) line.note = 'Explique qué se dañó o se perdió.';
      if (Object.keys(line).length) errs.lines[loan.id] = line;
    });
    return errs;
  };

  /** The focus goes to the next loan (or the previous one), not back to the top. */
  const skip = (index) => {
    const neighbour = lines[index + 1] ?? lines[index - 1];
    document.getElementById(`return-qty-${neighbour.loan.id}`)?.focus();
    const { id } = lines[index].loan;
    setLines((prev) => prev.filter((l) => l.loan.id !== id));
  };

  /** `true` when the lines on screen still stand as they were sent. */
  const sync = async (sent, options) => {
    try {
      const updated = await syncReturnLines(sent, warehouseId, options);
      unverified.current = false;
      setLines(updated.lines);
      setNotices(updated.notices);
      setErrors({ lines: {} });
      return updated.notices.length === 0;
    } catch (err) {
      check(err);
      setNotices(['No se pudo actualizar lo pendiente. Cierre y revise los préstamos vigentes.']);
      return false;
    }
  };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current || lines.length === 0) return;
    const date = pickedDate ?? localISODate();
    const errs = validate(date);
    setErrors(errs);
    setSubmitError('');
    setNotices([]);
    if (errs.returned_on || Object.keys(errs.lines).length) {
      focusFirstInvalid();
      return;
    }
    inFlight.current = true;
    setSaving(true);
    const sent = lines;
    try {
      // Nothing is sent again until it is known what the previous attempt left.
      if (unverified.current && !(await sync(sent, { dropChanged: true }))) return;
      const { data } = await returnToolLoans({
        returned_on: date,
        items: sent.map(({ loan, quantity, condition, note }) => ({
          loan_id: loan.id,
          quantity: Number(quantity),
          condition,
          ...(note.trim() ? { note: note.trim() } : {}),
        })),
      }, warehouseId);
      onDone(data);
    } catch (err) {
      check(err);
      const parsed = parseLoanError(err, 'No se pudo registrar la devolución. Revise los préstamos vigentes e intente nuevamente.');
      const byLine = {};
      parsed.lines.forEach(({ index, field, message }) => {
        const id = sent[index]?.loan.id;
        if (id != null) byLine[id] = { ...byLine[id], [field]: message };
      });
      setErrors({ returned_on: parsed.fields.returned_on, lines: byLine });
      setSubmitError(parsed.fields.items ?? parsed.fields.warehouse ?? parsed.message);
      if (parsed.fields.returned_on || Object.keys(byLine).length) focusFirstInvalid();
      if (STALE_CODES.has(parsed.code)) onStale();
      if (SYNC_CODES.has(parsed.code)) await sync(sent);
      // No answer (or a gateway error): the return may have been saved.
      if (!parsed.status || parsed.status >= 500) {
        unverified.current = true;
        onStale();
        await sync(sent, { dropChanged: true });
      }
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <HRDialog
      open
      variant="drawer"
      title={lines.length === 0 ? 'Devolver' : lines.length === 1 ? 'Devolver un préstamo' : `Devolver ${lines.length} préstamos`}
      description="Revise la cantidad y la condición de cada uno. Lo dañado o perdido queda inoperativo."
      onClose={onClose}
      busy={saving}
      initialFocusRef={dateRef}
      footer={(
        <>
          {/* In the footer: it stays in sight however far down the list is. */}
          {submitError && <Banner tone="red" live="assertive" className="sm:basis-full">{submitError}</Banner>}
          {lines.length > 0 && (
            <button type="submit" form={FORM_ID} aria-disabled={saving} className={btnPrimary}>
              {saving ? 'Guardando…' : 'Registrar devolución'}
            </button>
          )}
          <button type="button" onClick={onClose} disabled={saving} className={btnSecondary}>{lines.length > 0 ? 'Cancelar' : 'Cerrar'}</button>
        </>
      )}
    >
      <form id={FORM_ID} ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        {notices.length > 0 && (
          <Banner tone="amber" live>
            {notices.map((notice) => <p key={notice}>{notice}</p>)}
            {lines.length === 0 && <p>No queda nada por devolver en esta lista.</p>}
          </Banner>
        )}
        <Field label="Fecha de devolución" required error={errors.returned_on}>
          <input ref={dateRef} type="date" value={returnedOn} min={minDate || undefined} max={localISODate()} onChange={(e) => { setPickedDate(e.target.value); setErrors((p) => ({ ...p, returned_on: undefined })); }} className={`${inputCls(!!errors.returned_on)} ${TOUCH_TEXT}`} />
        </Field>
        {lines.map(({ loan, quantity, condition, note }, index) => {
          const lineErrors = errors.lines[loan.id] ?? {};
          const serialized = Boolean(loan.inventory.serial_number);
          const name = `${loan.inventory.product_code} de ${loan.worker.name}`;
          return (
            <fieldset key={loan.id} className="rounded-xl border border-gray-200 p-3 space-y-3">
              <legend className="px-1 text-sm font-semibold text-gray-900">
                {loan.inventory.product_code} — {loan.inventory.description}
                {/* Two workers may hold the same item: the group name tells them apart. */}
                <span className="sr-only">, {loan.worker.name}</span>
              </legend>
              <p className="text-xs text-gray-600">
                {loan.worker.name} · Pendiente de devolver: {formatQty(loan.pending_quantity)} {loan.inventory.unit}
                {serialized ? ` · Serie ${loan.inventory.serial_number}` : ''}
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Field label="Cantidad" id={`return-qty-${loan.id}`} required error={lineErrors.quantity} hint={serialized ? 'Equipo con serie: se devuelve completo.' : undefined}>
                  <NumberInput value={quantity} readOnly={serialized} onChange={(value) => update(loan.id, 'quantity', value)} className={`${inputCls(!!lineErrors.quantity)} ${TOUCH_TEXT}`} placeholder="0" />
                </Field>
                <Field label="Condición" required error={lineErrors.condition}>
                  <select value={condition} onChange={(e) => update(loan.id, 'condition', e.target.value)} className={`${inputCls(!!lineErrors.condition)} ${TOUCH_TEXT}`}>
                    {RETURN_CONDITIONS.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
                  </select>
                </Field>
              </div>
              <Field label={condition === 'OK' ? 'Nota (opcional)' : 'Nota'} required={condition !== 'OK'} error={lineErrors.note}>
                <textarea rows={2} maxLength={LOAN_NOTE_MAX_LENGTH} value={note} onChange={(e) => update(loan.id, 'note', e.target.value)} className={`${inputCls(!!lineErrors.note)} ${TOUCH_TEXT} resize-none`} />
              </Field>
              {lines.length > 1 && (
                <button type="button" onClick={() => skip(index)} aria-label={`No devolver ahora ${name}`} className={btnSecondary}>
                  <Trash2 size={16} aria-hidden="true" /> No devolver ahora
                </button>
              )}
            </fieldset>
          );
        })}
      </form>
    </HRDialog>
  );
}
