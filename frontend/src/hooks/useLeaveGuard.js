import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useToast } from '../context/useToast';

// SYSPCC-046/047 — que lo escrito y sin guardar no se pierda en silencio al salir de la pantalla.
// Con `BrowserRouter` no hay `useBlocker`: se interceptan los enlaces de la aplicación (fase de
// captura, antes que el router) y, para lo que no pasa por un enlace («Atrás», botones de la
// cabecera), queda un aviso al salir.

const plainClick = (e) => e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);

/**
 * `blocking`: los enlaces piden confirmación. `hasPending()`: avisar al recargar o cerrar.
 * `leftMessage()`: aviso si se salió por otra vía. `keepBubbling`: el clic sigue su curso (sin
 * navegar), para que el menú lateral se cierre en la tableta. `release()`: ya no hay nada que
 * cuidar (se guardó o se descartó a propósito).
 */
export default function useLeaveGuard({ blocking, hasPending, leftMessage, keepBubbling = false }) {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const [pending, setPending] = useState(null); // destino en espera de confirmación
  const latest = useRef({ blocking, hasPending, leftMessage });
  const released = useRef(false);

  useEffect(() => { latest.current = { blocking, hasPending, leftMessage }; });

  useEffect(() => {
    if (!blocking) return undefined;
    const onClick = (event) => {
      if (released.current || event.defaultPrevented || !plainClick(event)) return;
      const link = event.target.closest?.('a[href]');
      if (!link || link.target === '_blank' || link.hasAttribute('download')) return;
      const url = new URL(link.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      event.preventDefault();
      if (!keepBubbling) event.stopPropagation();
      setPending(url.pathname + url.search + url.hash);
    };
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, [blocking, keepBubbling]);

  useEffect(() => {
    const onBeforeUnload = (event) => {
      if (released.current || !latest.current.hasPending()) return;
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, []);

  useEffect(() => () => {
    const message = released.current ? '' : latest.current.leftMessage();
    if (message) showToast({ type: 'error', message, duration: 8000 });
  }, [showToast]);

  const to = useCallback((path) => {
    if (latest.current.blocking) setPending(path);
    else navigate(path);
  }, [navigate]);
  const stay = useCallback(() => setPending(null), []);
  const release = useCallback(() => { released.current = true; }, []);
  const confirm = () => {
    released.current = true;
    navigate(pending);
  };

  return { pending, to, stay, confirm, release };
}
