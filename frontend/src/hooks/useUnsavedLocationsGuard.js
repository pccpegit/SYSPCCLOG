import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useToast } from '../context/useToast';

// SYSPCC-046 — que una ubicación sin guardar no se pierda en silencio al salir del Inventario.
// Con `BrowserRouter` no hay `useBlocker`: se interceptan los enlaces de la aplicación (fase de
// captura, antes que el router) y, para lo que no pasa por un enlace («Atrás», botones de la
// cabecera), queda un aviso al salir.

const plainClick = (e) => e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);

/** `failures`: Map id → { code } de lo que no se pudo guardar. */
export default function useUnsavedLocationsGuard(failures) {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const [pending, setPending] = useState(null); // destino en espera de confirmación
  const failuresRef = useRef(failures);
  const discarded = useRef(false);
  const blocking = failures.size > 0;

  useEffect(() => { failuresRef.current = failures; }, [failures]);

  useEffect(() => {
    if (!blocking) return undefined;
    const onClick = (event) => {
      if (event.defaultPrevented || !plainClick(event)) return;
      const link = event.target.closest?.('a[href]');
      if (!link || link.target === '_blank' || link.hasAttribute('download')) return;
      const url = new URL(link.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      event.preventDefault();
      event.stopPropagation();
      setPending(url.pathname + url.search + url.hash);
    };
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, [blocking]);

  // Recargar o cerrar la pestaña: también cuenta lo que aún se está escribiendo o guardando.
  useEffect(() => {
    const onBeforeUnload = (event) => {
      if (!failuresRef.current.size && !document.querySelector('input[data-unsaved]')) return;
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, []);

  useEffect(() => () => {
    const codes = [...failuresRef.current.values()].map((f) => f.code);
    if (!codes.length || discarded.current) return;
    showToast({
      type: 'error',
      message: `No se guardó la ubicación de ${codes.join(', ')}. Vuelva a escribirla en el Inventario.`,
      duration: 8000,
    });
  }, [showToast]);

  const to = useCallback((path) => {
    if (failuresRef.current.size) setPending(path);
    else navigate(path);
  }, [navigate]);
  const stay = useCallback(() => setPending(null), []);
  const confirm = () => {
    discarded.current = true;
    navigate(pending);
  };

  return { pending, to, stay, confirm };
}
