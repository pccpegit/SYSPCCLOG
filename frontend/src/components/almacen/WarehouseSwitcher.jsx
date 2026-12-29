import { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronDown, Warehouse } from 'lucide-react';
import { ALL_WAREHOUSES } from '../../utils/activeWarehouse';
import { useActiveWarehouse } from '../../context/useActiveWarehouse';
import ConfirmModal from '../ui/ConfirmModal';

/**
 * Cabecera de /almacen (SYSPCC-045): con un solo almacén, un rótulo fijo; con varios, un
 * selector. No es un <select> nativo porque, cerrado, las flechas cambian el valor al
 * instante y aquí cada cambio recarga la pantalla (WCAG 3.2.2): sigue el patrón
 * «select-only combobox» de ARIA, donde las flechas solo recorren y Enter elige.
 * Si hay datos escritos, confirma antes de cambiar.
 */
export default function WarehouseSwitcher() {
  const { warehouses, active, activeId, isAll, canViewAll, loading, error, setActive, isDirty, announcement } = useActiveWarehouse();
  const [pending, setPending] = useState(null);

  if (loading || error) return null;

  const several = warehouses.length > 1 || (canViewAll && warehouses.length > 0);
  const options = [
    ...(canViewAll ? [{ value: ALL_WAREHOUSES, label: 'Todos los almacenes' }] : []),
    ...warehouses.map((w) => ({ value: w.id, label: w.is_active ? w.name : `${w.name} (desactivado)` })),
  ];
  const current = isAll ? ALL_WAREHOUSES : activeId;
  const choose = (next) => {
    if (next === current) return;
    if (isDirty()) setPending(next);
    else setActive(next);
  };

  return (
    <div className="flex items-center gap-2 min-w-0">
      {(warehouses.length > 0 || canViewAll) && (
        <Warehouse size={17} className="shrink-0 text-emerald-700 dark:text-emerald-400" aria-hidden="true" />
      )}
      {several && <Picker options={options} value={current} onChoose={choose} />}
      {!several && active && (
        <p className="truncate text-sm text-gray-600">
          Almacén: <strong className="text-gray-900">{active.name}</strong>
          {!active.is_active && ' (desactivado)'}
        </p>
      )}
      {/* Siempre montada: así se anuncia también cuando el usuario se queda sin almacén. */}
      <p role="status" aria-live="polite" className="sr-only">{announcement}</p>

      <ConfirmModal
        isOpen={pending !== null}
        title="¿Cambiar de almacén?"
        message="Lo que escribió en este formulario todavía no se registró y se borrará al cambiar."
        confirmText="Cambiar y borrar"
        cancelText="Seguir aquí"
        confirmColor="bg-rose-600 hover:bg-rose-700"
        onCancel={() => setPending(null)}
        onConfirm={() => { setActive(pending); setPending(null); }}
      />
    </div>
  );
}

function Picker({ options, value, onChoose }) {
  const uid = useId();
  const labelId = `${uid}-label`;
  const listId = `${uid}-list`;
  const rootRef = useRef(null);
  const buttonRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);
  const selected = Math.max(0, options.findIndex((o) => o.value === value));
  const last = options.length - 1;
  const index = Math.min(highlight, last);
  const optionId = (i) => `${uid}-option-${i}`;

  const show = (at = selected) => {
    // Safari no enfoca los botones al tocarlos y sin foco no hay teclado ni cierre.
    buttonRef.current?.focus();
    setHighlight(at);
    setOpen(true);
  };
  const pick = (i) => {
    setOpen(false);
    buttonRef.current?.focus();
    onChoose(options[i].value);
  };

  useEffect(() => {
    if (!open) return undefined;
    const outside = (e) => { if (!rootRef.current?.contains(e.target)) setOpen(false); };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);

  useEffect(() => {
    if (open) document.getElementById(`${uid}-option-${index}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [open, index, uid]);

  const onKeyDown = (e) => {
    const moves = open
      ? { ArrowDown: Math.min(index + 1, last), ArrowUp: Math.max(index - 1, 0), Home: 0, End: last }
      : { ArrowDown: selected, ArrowUp: selected, Home: 0, End: last, Enter: selected, ' ': selected };
    if (e.key in moves) {
      e.preventDefault();
      if (open) setHighlight(moves[e.key]);
      else show(moves[e.key]);
    } else if (open && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      pick(index);
    } else if (open && e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
    }
  };

  return (
    <div ref={rootRef} className="flex items-center gap-2 min-w-0">
      <span id={labelId} className="sr-only md:not-sr-only text-sm font-semibold text-gray-600">Almacén</span>
      <div className="relative min-w-0">
        <button
          ref={buttonRef}
          type="button"
          role="combobox"
          aria-labelledby={labelId}
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-controls={listId}
          aria-activedescendant={open ? optionId(index) : undefined}
          onClick={() => (open ? setOpen(false) : show())}
          onKeyDown={onKeyDown}
          // El Espacio dispara `click` al soltarlo en algunos navegadores.
          onKeyUp={(e) => { if (e.key === ' ') e.preventDefault(); }}
          onBlur={() => setOpen(false)}
          className="flex items-center gap-2 max-w-full min-h-11 rounded-xl border border-gray-200 bg-gray-50 px-3 text-sm font-semibold text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-600"
        >
          <span className="truncate">{options[selected]?.label}</span>
          <ChevronDown size={16} className="shrink-0 text-gray-500" aria-hidden="true" />
        </button>
        <ul
          id={listId}
          role="listbox"
          aria-labelledby={labelId}
          hidden={!open}
          className="absolute left-0 top-full z-20 mt-1 max-h-[60vh] w-[min(20rem,calc(100vw-5rem))] overflow-y-auto rounded-xl border border-gray-200 bg-white p-1 shadow-xl"
        >
          {options.map((o, i) => (
            <li
              key={o.value}
              id={optionId(i)}
              role="option"
              aria-selected={i === selected}
              onMouseDown={(e) => e.preventDefault()}
              onMouseEnter={() => setHighlight(i)}
              onClick={() => pick(i)}
              className={`flex min-h-11 cursor-pointer items-center gap-2 rounded-lg px-3 py-2 text-sm text-gray-900 ${
                i === index ? 'bg-gray-100 ring-2 ring-inset ring-emerald-600' : ''
              } ${i === selected ? 'font-bold' : ''}`}
            >
              <Check size={15} className={`shrink-0 ${i === selected ? '' : 'invisible'}`} aria-hidden="true" />
              <span className="min-w-0">{o.label}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
