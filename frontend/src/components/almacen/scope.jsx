import { useState } from 'react';
import { Link } from 'react-router-dom';
import { PackageOpen, Warehouse } from 'lucide-react';
import { useActiveWarehouse, useSiteConsult } from '../../context/useActiveWarehouse';
import { REGISTERING_IN_ID } from './registeringIn';
import { Card } from './ui';
import { btnPrimary, btnSecondary } from './uiStyles';

// SYSPCC-045 — sobre qué almacén se consulta o registra, y qué hacer cuando no se puede.


/** Pantallas de consulta: «Mostrando: Almacén X». */
export function ScopeNote() {
  const { scopeName } = useActiveWarehouse();
  return (
    <p className="flex items-center gap-1.5 text-sm text-gray-600">
      <Warehouse size={15} className="shrink-0 text-emerald-700 dark:text-emerald-400" aria-hidden="true" />
      <span>Mostrando: <strong className="text-gray-900">{scopeName}</strong></span>
    </p>
  );
}

/**
 * Formularios: el almacén en el que quedará el registro, siempre a la vista. Los botones
 * que envían llevan `aria-describedby={REGISTERING_IN_ID}` para que se lea antes de enviar.
 */
export function RegisteringIn({ name }) {
  const { scopeName } = useActiveWarehouse();
  return (
    <div
      id={REGISTERING_IN_ID}
      role="group"
      aria-label="Almacén del registro"
      className="flex items-center gap-2.5 rounded-xl border-2 border-emerald-300 bg-emerald-50 dark:border-emerald-500/40 dark:bg-emerald-500/10 px-4 py-3 text-sm text-emerald-900 dark:text-emerald-200"
    >
      <Warehouse size={18} className="shrink-0" aria-hidden="true" />
      <p>Registrando en: <strong>{name ?? scopeName}</strong></p>
    </div>
  );
}

function Explain({ title, children, heading: Heading = 'h1' }) {
  return (
    <div className="max-w-lg mx-auto mt-8 sm:mt-16">
      <Card className="p-8 text-center space-y-3">
        <div className="w-16 h-16 rounded-2xl bg-gray-50 flex items-center justify-center mx-auto">
          <PackageOpen size={30} strokeWidth={1.4} className="text-gray-500" aria-hidden="true" />
        </div>
        <Heading className="text-xl font-bold text-gray-900 font-display">{title}</Heading>
        {children}
      </Card>
    </div>
  );
}

/** Pantalla completa para quien no tiene ningún almacén. */
export function NoWarehouse() {
  const { reload } = useActiveWarehouse();
  const [check, setCheck] = useState('idle');
  const recheck = async () => {
    if (check === 'checking') return;
    setCheck('checking');
    await reload();
    // Si ya tiene almacén, esta pantalla desaparece y este aviso nunca se ve.
    setCheck('done');
  };

  return (
    <Explain title="Sin almacén asignado">
      <p className="text-sm text-gray-600">
        Todavía no tiene un almacén para trabajar, por eso no hay nada que mostrar.
      </p>
      <p className="text-sm text-gray-600">
        Pida al administrador del sistema que le asigne su proyecto y al Jefe de Logística que cree el
        almacén de ese proyecto. Después pulse «Volver a revisar».
      </p>
      <button type="button" onClick={recheck} aria-disabled={check === 'checking'} className={btnPrimary}>
        {check === 'checking' ? 'Revisando…' : 'Volver a revisar'}
      </button>
      <p role="status" className="text-sm font-medium text-gray-700">
        {check === 'done' ? 'Todavía no tiene un almacén asignado.' : ''}
      </p>
    </Explain>
  );
}

/** Envuelve un formulario que escribe: exige un almacén concreto, activo y operable. */
export function RequireOperableWarehouse({ action, heading, why = 'saber en qué almacén queda', children }) {
  const { isAll, active, warehouses, setActive } = useActiveWarehouse();
  if (isAll) {
    const options = warehouses.filter((w) => w.can_operate && w.is_active);
    return (
      <Explain title="Elija un almacén" heading={heading}>
        <p className="text-sm text-gray-600">
          Está viendo «Todos los almacenes», que solo sirve para consultar. Para registrar {action} hay que
          {' '}{why}.
        </p>
        {options.length === 0 && (
          <p className="text-sm text-gray-600">Ahora no hay ningún almacén en el que pueda registrar. Pida ayuda a Logística.</p>
        )}
        <ul className="flex flex-col gap-2">
          {options.map((w) => (
            <li key={w.id}>
              <button type="button" onClick={() => setActive(w.id)} className={`${btnSecondary} w-full`}>
                {w.name}
              </button>
            </li>
          ))}
        </ul>
      </Explain>
    );
  }
  if (!active) return <NoWarehouse />;
  if (!active.is_active) {
    return (
      <Explain title="Almacén desactivado" heading={heading}>
        <p className="text-sm text-gray-600">«{active.name}» está desactivado: no se puede registrar {action}. Puede consultar su información.</p>
      </Explain>
    );
  }
  if (!active.can_operate) {
    return (
      <Explain title="Solo consulta" heading={heading}>
        <p className="text-sm text-gray-600">En «{active.name}» puede ver la información, pero no registrar {action}.</p>
      </Explain>
    );
  }
  return children;
}

/** Funciones que solo existen en el Almacén Central. */
export function CentralOnly({ feature, allowSiteConsult = false, children }) {
  const { isCentral, central, setActive } = useActiveWarehouse();
  const siteConsult = useSiteConsult();
  if (isCentral || (allowSiteConsult && siteConsult)) return children;
  return (
    <Explain title="Función del Almacén Central">
      <p className="text-sm text-gray-600">«{feature}» solo se usa en el Almacén Central.</p>
      {central ? (
        <button type="button" onClick={() => setActive(central.id)} className={btnPrimary}>
          Cambiar a {central.name}
        </button>
      ) : (
        <Link to="/almacen" className={btnPrimary}>Ir al inicio del almacén</Link>
      )}
    </Explain>
  );
}

