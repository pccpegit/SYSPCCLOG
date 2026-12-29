import { useEffect, useId, useRef, useState } from 'react';
import { CheckCircle, Loader2, XCircle } from 'lucide-react';
import { setItemLocation } from '../../api/almacen';
import { useWarehouseErrors } from '../../context/useActiveWarehouse';
import { useToast } from '../../context/useToast';
import { SITE_LOCATION_MAX } from '../../data/almacenConstants';
import { TOUCH_TEXT, inputCls } from './uiStyles';

// SYSPCC-046 — ubicación en texto libre de un ítem en un almacén de obra, editable en la misma
// fila: Enter guarda y baja a la fila siguiente, salir de la casilla también guarda.
// El error (`failure`) lo guarda la pantalla: así sobrevive a un cambio de filtro o de página.

const IDLE = { status: 'idle', message: '' };
const INPUTS = 'input[data-site-location]';
/** Desde este largo se muestra cuántos caracteres van. */
const COUNT_FROM = SITE_LOCATION_MAX - 15;

export default function SiteLocationCell({ item, warehouseId, canEdit, failure, onSaved, onNotify, onFailure }) {
  const { describe } = useWarehouseErrors();
  const { showToast } = useToast();
  const saved = item.scope_location ?? '';
  const [draft, setDraft] = useState(null); // null: sin cambios
  const [state, setState] = useState(IDLE); // idle | saving | saved
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const inputRef = useRef(null);
  const statusId = useId();
  const code = item.product_code;
  const failed = Boolean(failure) && state.status !== 'saving';
  const value = draft ?? failure?.draft ?? saved;

  const revert = () => {
    setDraft(null);
    setState(IDLE);
    onFailure(item.id, null);
  };

  const save = async () => {
    if (inFlight.current || (draft === null && !failure)) return;
    const next = value.trim();
    if (next === saved) {
      revert();
      return;
    }
    inFlight.current = true;
    setState({ status: 'saving', message: '' });
    // Vaciar el aviso permite que un reintento con el mismo error se vuelva a anunciar.
    if (failure) onNotify('', true);
    try {
      const { data } = await setItemLocation(item.id, next, warehouseId);
      const location = data?.location ?? next;
      onSaved(item.id, location);
      onFailure(item.id, null);
      setDraft(null);
      setState({ status: 'saved', message: location ? 'Guardado' : 'Ubicación borrada' });
      onNotify(location ? `Ubicación de ${code} guardada: ${location}.` : `Ubicación de ${code} borrada.`);
    } catch (err) {
      const message = describe(err, 'No se pudo guardar la ubicación. Intente nuevamente.');
      onFailure(item.id, { code, draft: next, message });
      setDraft(null);
      setState(IDLE);
      const full = `No se guardó la ubicación de ${code}. ${message}`;
      onNotify(full, true);
      // Si la fila ya no está a la vista (otra página o filtro), el error no puede perderse.
      if (!mounted.current) showToast({ type: 'error', message: full, duration: 8000 });
    } finally {
      inFlight.current = false;
    }
  };

  // Si la fila desaparece con algo a medio escribir (p. ej. botón «Atrás»), se guarda igual.
  const leaveRef = useRef(null);
  useEffect(() => {
    leaveRef.current = () => { if (draft !== null && canEdit) save(); };
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      leaveRef.current?.();
    };
  }, []);

  const focusRow = (step) => {
    const inputs = [...(inputRef.current.closest('table')?.querySelectorAll(INPUTS) ?? [])];
    inputs[inputs.indexOf(inputRef.current) + step]?.focus();
  };

  const onKeyDown = (event) => {
    if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
      event.preventDefault();
      save();
      focusRow(event.shiftKey ? -1 : 1);
    } else if (event.key === 'Escape' && (draft !== null || failure) && !inFlight.current) {
      event.preventDefault();
      revert();
    }
  };

  const onChange = (event) => {
    const text = event.target.value;
    setDraft(text);
    setState(IDLE);
    if (failure) onFailure(item.id, null);
    // El navegador corta sin avisar al llegar al máximo (también al pegar).
    if (text.length >= SITE_LOCATION_MAX && value.length < SITE_LOCATION_MAX) {
      onNotify(`Llegó al límite de ${SITE_LOCATION_MAX} caracteres.`);
    }
  };

  if (!canEdit) {
    return (
      <div className="text-xs">
        <span className={saved ? 'font-semibold text-gray-700 break-all' : 'text-gray-500'}>{saved || 'Sin ubicación'}</span>
        {failed && <p className="mt-1 font-medium text-red-600 dark:text-red-400">{failure.message}</p>}
      </div>
    );
  }

  const pending = draft !== null && draft.trim() !== saved;
  const length = value.length;
  let status = null;
  if (state.status === 'saving') {
    status = <><Loader2 size={12} className="animate-spin" aria-hidden="true" /> Guardando…</>;
  } else if (failed) {
    status = <><XCircle size={12} className="mt-0.5 shrink-0" aria-hidden="true" /> {failure.message}</>;
  } else if (pending && length >= SITE_LOCATION_MAX) {
    status = `Sin guardar. Límite de ${SITE_LOCATION_MAX} caracteres.`;
  } else if (pending && length >= COUNT_FROM) {
    status = `Sin guardar. ${length} de ${SITE_LOCATION_MAX} caracteres.`;
  } else if (pending) {
    status = 'Sin guardar. Se guarda al salir de la casilla.';
  } else if (state.status === 'saved') {
    status = <><CheckCircle size={12} aria-hidden="true" /> {state.message}</>;
  } else if (!saved) {
    status = 'Sin ubicación';
  }
  const tone = failed
    ? 'text-red-600 dark:text-red-400 font-medium'
    : state.status === 'saved' && !pending
      ? 'text-emerald-700 dark:text-emerald-400 font-medium'
      : 'text-gray-500';

  return (
    <div className="min-w-[12rem] max-w-[18rem]">
      <input
        ref={inputRef}
        data-site-location
        data-unsaved={pending || state.status === 'saving' ? '' : undefined}
        type="text"
        value={value}
        maxLength={SITE_LOCATION_MAX}
        readOnly={state.status === 'saving'}
        aria-label={`Ubicación de ${code}, ${item.description}`}
        aria-invalid={failed ? true : undefined}
        aria-describedby={statusId}
        autoComplete="off"
        enterKeyHint="next"
        onChange={onChange}
        onKeyDown={onKeyDown}
        // Tras un error no se reintenta solo al salir: se pide con Enter o «Reintentar».
        onBlur={() => { if (!failed) save(); }}
        className={`${inputCls(failed)} ${TOUCH_TEXT}`}
      />
      <p id={statusId} className={`mt-1 flex min-h-4 items-start gap-1 text-xs ${tone}`}>{status}</p>
      {failed && (
        <button
          type="button"
          onClick={() => { inputRef.current.focus(); save(); }}
          aria-label={`Reintentar guardar la ubicación de ${code}`}
          className="min-h-11 px-1 text-xs font-semibold text-emerald-700 dark:text-emerald-400 underline rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-600"
        >
          Reintentar
        </button>
      )}
    </div>
  );
}
