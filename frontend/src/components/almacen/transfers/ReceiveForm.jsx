import { useRef, useState } from 'react';
import { Loader2, PackageCheck } from 'lucide-react';
import { receiveTransfer } from '../../../api/almacen';
import { useWarehouseDirtyGuard } from '../../../context/useActiveWarehouse';
import useFocusFirstInvalid from '../../../hooks/useFocusFirstInvalid';
import useLeaveGuard from '../../../hooks/useLeaveGuard';
import NumberInput from '../../ui/NumberInput';
import ConfirmModal from '../../ui/ConfirmModal';
import { Banner, Card, Field, FocusHeading } from '../ui';
import { TOUCH_TEXT, btnPrimary, btnSecondary, inputCls } from '../uiStyles';
import { compact, formatQty, localISODate, validateMovementDate } from '../../../utils/almacen';
import {
  NOTE_MAX_LENGTH, STALE_CODES, describeTransferError, inputQty, missingQty, transferErrorCode, transferLineErrors,
  validateReceived,
} from '../../../utils/transfers';

/** Conteo de lo que llegó, línea por línea. Una sola recepción cierra el traslado. */
export default function ReceiveForm({ transfer, onDone, onStale, onCancel }) {
  const [counts, setCounts] = useState(() => Object.fromEntries(
    transfer.items.map((l) => [l.inventory.id, inputQty(l.quantity_sent)]),
  ));
  // Lo enviado viene precargado: cada línea pide marcar que se contó, para no confirmar a ciegas.
  const [counted, setCounted] = useState({});
  const [note, setNote] = useState('');
  const [date, setDate] = useState('');
  const [errors, setErrors] = useState({ lines: {}, counted: {} });
  const [submitError, setSubmitError] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const shortfalls = transfer.items.filter((l) => {
    const raw = counts[l.inventory.id];
    return !validateReceived(raw, l.quantity_sent, l.inventory.unit) && missingQty(l.quantity_sent, raw) > 0;
  });
  const hasDifference = shortfalls.length > 0;
  const totalLines = transfer.items.length;
  const countedLines = transfer.items.filter((l) => counted[l.inventory.id]).length;
  const itemsText = `${totalLines} ${totalLines === 1 ? 'ítem' : 'ítems'}`;
  const dirty = countedLines > 0 || note.trim() !== '' || date !== ''
    || transfer.items.some((l) => counts[l.inventory.id] !== inputQty(l.quantity_sent));
  useWarehouseDirtyGuard(dirty);
  const leave = useLeaveGuard({
    blocking: dirty,
    hasPending: () => dirty,
    leftMessage: () => (dirty
      ? `No se registró la recepción del traslado ${transfer.transfer_number}. Vuelva a contar.`
      : ''),
    keepBubbling: true,
  });

  const clearLine = (id) => setErrors((prev) => ({
    ...prev,
    lines: { ...prev.lines, [id]: undefined },
    counted: { ...prev.counted, [id]: undefined },
  }));

  const review = (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    const errs = { lines: {}, counted: {} };
    transfer.items.forEach((l) => {
      const error = validateReceived(counts[l.inventory.id], l.quantity_sent, l.inventory.unit);
      if (error) errs.lines[l.inventory.id] = error;
      else if (!counted[l.inventory.id]) errs.counted[l.inventory.id] = 'Cuente este ítem y marque la casilla.';
    });
    if (hasDifference && !note.trim()) errs.note = 'Explique por qué llegó menos de lo enviado.';
    if (date) {
      const dateError = validateMovementDate(date).error
        || (transfer.movement_date && date < transfer.movement_date ? 'No puede ser anterior a la fecha del envío.' : '');
      if (dateError) errs.date = dateError;
    }
    setErrors(errs);
    setSubmitError('');
    if (errs.note || errs.date || Object.keys(errs.lines).length || Object.keys(errs.counted).length) {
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
    const sent = transfer.items.map((l) => ({
      inventory: l.inventory.id, code: l.inventory.product_code, quantity: Number(counts[l.inventory.id]),
    }));
    try {
      const { data } = await receiveTransfer(transfer.id, {
        items: sent.map(({ inventory, quantity }) => ({ inventory, quantity_received: quantity })),
        ...compact({ note: note.trim(), reception_date: date }),
      });
      leave.release();
      onDone(data, hasDifference
        ? 'Recepción registrada con diferencia. Logística debe conciliarla.'
        : 'Recepción registrada.');
    } catch (err) {
      const message = describeTransferError(err, 'No se pudo registrar la recepción. Intente nuevamente.');
      if (STALE_CODES.has(transferErrorCode(err))) {
        leave.release();
        onStale(message);
        return;
      }
      const byLine = Object.fromEntries(Object.entries(transferLineErrors(err, sent))
        .filter(([index]) => sent[index])
        .map(([index, text]) => [sent[index].inventory, text]));
      setErrors({ lines: byLine, counted: {} });
      setSubmitError(message);
      if (Object.keys(byLine).length) focusFirstInvalid();
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <Card className="p-5 sm:p-6">
      <form
        ref={formRef}
        onSubmit={review}
        // «Ir» o Enter en una casilla (teclado de la tableta) no debe saltar a la revisión.
        onKeyDown={(e) => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') e.preventDefault(); }}
        noValidate className="space-y-4" aria-labelledby="receive-title">
        <FocusHeading id="receive-title" className="text-lg font-bold text-gray-900 font-display">Recibir el traslado</FocusHeading>
        <p className="text-sm text-gray-600">
          Cuente lo que llegó. Cada casilla trae lo enviado: cámbiela si llegó menos y marque «Ya conté» en cada ítem.
        </p>
        <Banner tone="amber">
          <span id="receive-once">Con una sola recepción se cierra el traslado; no podrá registrar otra después.</span>
        </Banner>
        <ul className="divide-y divide-gray-100">
          {transfer.items.map((l) => {
            const id = l.inventory.id;
            const short = shortfalls.includes(l);
            return (
              <li key={id} className={`py-3 grid grid-cols-1 sm:grid-cols-[1fr_12rem] gap-3 ${short ? 'border-l-4 border-amber-500 pl-3' : ''}`}>
                <div className="min-w-0 text-sm">
                  <p className="font-mono text-xs text-gray-500">{l.inventory.product_code}</p>
                  <p className="text-gray-900">{l.inventory.description}</p>
                  <p className="text-gray-600">Enviado: <strong>{formatQty(l.quantity_sent)} {l.inventory.unit}</strong></p>
                  {short && (
                    <p className="font-semibold text-amber-800 dark:text-amber-300">
                      Faltan {formatQty(missingQty(l.quantity_sent, counts[id]))} {l.inventory.unit}
                    </p>
                  )}
                </div>
                <div className="space-y-2">
                  <Field
                    label={(
                      <>
                        Recibido de {l.inventory.product_code} ({l.inventory.unit})
                        <span className="sr-only">, {l.inventory.description}. Enviado: {formatQty(l.quantity_sent)}</span>
                      </>
                    )}
                    required
                    error={errors.lines[id]}
                  >
                    <NumberInput
                      value={counts[id]}
                      onChange={(value) => {
                        setCounts((prev) => ({ ...prev, [id]: value }));
                        setCounted((prev) => ({ ...prev, [id]: value !== '' }));
                        clearLine(id);
                      }}
                      className={`${inputCls(!!errors.lines[id])} ${TOUCH_TEXT}`}
                      placeholder="0"
                    />
                  </Field>
                  <label className="flex min-h-11 cursor-pointer items-center gap-2.5 text-sm font-medium text-gray-800">
                    <input
                      type="checkbox"
                      checked={!!counted[id]}
                      onChange={(e) => { setCounted((prev) => ({ ...prev, [id]: e.target.checked })); clearLine(id); }}
                      aria-invalid={errors.counted[id] ? true : undefined}
                      aria-describedby={errors.counted[id] ? `counted-${id}-error` : undefined}
                      className="h-6 w-6 shrink-0 accent-emerald-700"
                    />
                    <span>Ya conté <span className="sr-only">{l.inventory.product_code}, {l.inventory.description}</span></span>
                  </label>
                  {errors.counted[id] && (
                    <p id={`counted-${id}-error`} className="text-xs font-medium text-red-600 dark:text-red-400">{errors.counted[id]}</p>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
        <p className="text-sm font-semibold text-gray-800">Contados: {countedLines} de {totalLines}</p>
        <p role="status" aria-live="polite" className="text-sm font-medium text-gray-700">
          {hasDifference
            ? `Llega menos de lo enviado en ${shortfalls.length} ${shortfalls.length === 1 ? 'línea' : 'líneas'}. La nota es obligatoria.`
            : ''}
        </p>
        <Field label={hasDifference ? 'Nota sobre la diferencia' : 'Nota (opcional)'} required={hasDifference} error={errors.note}>
          <textarea
            rows={2}
            maxLength={NOTE_MAX_LENGTH}
            value={note}
            onChange={(e) => { setNote(e.target.value); setErrors((prev) => ({ ...prev, note: undefined })); }}
            className={`${inputCls(!!errors.note)} ${TOUCH_TEXT} resize-none`}
          />
        </Field>
        <Field label="Fecha de recepción (opcional)" error={errors.date} hint="Si la deja vacía, se usa la de hoy." className="sm:max-w-xs">
          <input type="date" value={date} min={transfer.movement_date || undefined} max={localISODate()} onChange={(e) => setDate(e.target.value)} className={`${inputCls(!!errors.date)} ${TOUCH_TEXT}`} />
        </Field>
        {submitError && <Banner tone="red" live="assertive">{submitError}</Banner>}
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button type="button" onClick={() => { leave.release(); onCancel(); }} disabled={saving} className={btnSecondary}>Salir sin recibir</button>
          <button type="submit" aria-disabled={saving} aria-describedby="receive-once" className={btnPrimary}>
            {saving ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <PackageCheck size={16} aria-hidden="true" />}
            {saving ? 'Registrando…' : 'Revisar y recibir'}
          </button>
        </div>
      </form>

      <ConfirmModal
        isOpen={confirming}
        title={hasDifference ? '¿Recibir con diferencia?' : '¿Confirmar la recepción?'}
        message={hasDifference
          ? `Lo recibido entra al stock de ${transfer.destination.name} y el traslado se cierra. Lo que falta no entra a ningún almacén hasta que Logística concilie la diferencia. No podrá registrar otra recepción.`
          : `Todo lo enviado entra al stock de ${transfer.destination.name} y el traslado se cierra. No podrá registrar otra recepción.`}
        confirmText={hasDifference ? 'Confirmar recepción con diferencia' : `Confirmar recepción de ${itemsText}`}
        cancelText="Seguir contando"
        confirmColor="bg-emerald-700 hover:bg-emerald-800"
        onCancel={() => setConfirming(false)}
        onConfirm={send}
      >
        {hasDifference ? (
          <>
            <p className="text-sm font-semibold text-gray-800">Falta:</p>
            <ul tabIndex={0} aria-label="Ítems con diferencia" className="mt-1 max-h-40 overflow-y-auto space-y-1 text-sm text-gray-700">
              {shortfalls.map((l) => (
                <li key={l.inventory.id}>
                  {l.inventory.product_code} — {l.inventory.description}:{' '}
                  <strong>{formatQty(missingQty(l.quantity_sent, counts[l.inventory.id]))} {l.inventory.unit}</strong>
                  {' '}(enviado {formatQty(l.quantity_sent)}, recibido {formatQty(counts[l.inventory.id])})
                </li>
              ))}
            </ul>
          </>
        ) : (
          <ul tabIndex={0} aria-label="Ítems que entran" className="max-h-40 overflow-y-auto space-y-1 text-sm text-gray-700">
            {transfer.items.map((l) => (
              <li key={l.inventory.id}>
                {l.inventory.product_code} — {l.inventory.description}:{' '}
                <strong>{formatQty(counts[l.inventory.id])} {l.inventory.unit}</strong>
              </li>
            ))}
          </ul>
        )}
      </ConfirmModal>

      <ConfirmModal
        isOpen={Boolean(leave.pending)}
        title="¿Salir sin registrar la recepción?"
        message="Lo que contó no se guarda. El traslado sigue en tránsito."
        confirmText="Salir sin guardar"
        cancelText="Seguir contando"
        confirmColor="bg-rose-600 hover:bg-rose-700"
        onCancel={leave.stay}
        onConfirm={leave.confirm}
      />
    </Card>
  );
}
