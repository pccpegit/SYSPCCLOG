import { useId } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Truck } from 'lucide-react';
import { useAuth } from '../../context/useAuth';
import TransferStatusChip from '../almacen/transfers/TransferStatusChip';
import { WAREHOUSE_MODULE_ROLES } from '../../data/almacenRoles';
import { formatQty, hasAnyRole } from '../../utils/almacen';
import { formatDateTime } from '../../utils/transfers';

// SYSPCC-048 — solo lectura: los traslados con los que viajó lo entregado al requerimiento. No trae
// datos de stock y no cambia el estado del flujo.

const OUTCOMES = {
  RETURN_TO_ORIGIN: ['devuelta al Almacén Central', 'devueltas al Almacén Central'],
  WRITE_OFF: ['dada de baja', 'dadas de baja'],
};

/** «Faltaron 2 unidades: devueltas al Almacén Central». */
function differenceText({ missing_units: missing, resolution }) {
  const outcome = OUTCOMES[resolution];
  if (!(Number(missing) > 0)) return 'La obra recibió menos de lo enviado.';
  const one = Number(missing) === 1;
  const head = one ? 'Faltó 1 unidad' : `Faltaron ${formatQty(missing)} unidades`;
  return outcome
    ? `${head}: ${outcome[one ? 0 : 1]}.`
    : `${head}: por conciliar. Logística revisa la diferencia; usted no tiene que hacer nada.`;
}

export default function SiteTransfersSection({ transfers }) {
  const { userRoles = [] } = useAuth();
  const titleId = useId();
  if (!transfers?.length) return null;
  const canOpen = hasAnyRole(userRoles, WAREHOUSE_MODULE_ROLES);
  // Solo al almacenero de obra le toca algo (recibir); a los demás se les dice que es informativo.
  const mustReceive = userRoles.includes('SITE_WAREHOUSE') && transfers.some((t) => t.status === 'IN_TRANSIT');

  return (
    <section aria-labelledby={titleId} className="bg-white rounded-2xl border border-gray-200/80 shadow-sm p-6">
      <h2 id={titleId} className="text-sm font-extrabold text-gray-800 mb-1 flex items-center gap-2 font-display">
        <Truck size={15} className="text-gray-400" aria-hidden="true" />
        Traslados al almacén de obra
      </h2>
      <p className="text-xs text-gray-600 mb-4">
        {mustReceive
          ? 'Confirme lo que llegó en Traslados → Por recibir.'
          : 'Información del almacén: en esta sección usted no necesita hacer nada.'}
      </p>
      <ul className="space-y-3">
        {transfers.map((t) => (
          <li key={t.id} className="rounded-xl border border-gray-100 p-4 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p className="text-sm font-bold text-gray-900 font-mono">
                  {canOpen
                    ? <Link to={`/almacen/traslados/${t.id}`} className="underline">{t.transfer_number}</Link>
                    : t.transfer_number}
                </p>
                <p className="text-xs text-gray-600">Hacia: {t.destination_name}</p>
              </div>
              <TransferStatusChip transfer={t} />
            </div>
            <dl className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
              <div><dt className="text-gray-500">Guía</dt><dd className="font-mono font-medium text-gray-800">{t.guide_number || '—'}</dd></div>
              <div><dt className="text-gray-500">Enviado</dt><dd className="font-medium text-gray-800">{formatDateTime(t.sent_at) || '—'}</dd></div>
              <div><dt className="text-gray-500">Recibido</dt><dd className="font-medium text-gray-800">{formatDateTime(t.received_at) || 'Aún no'}</dd></div>
            </dl>
            {t.has_difference && (
              <p className="flex items-start gap-1.5 text-xs font-medium text-amber-800 dark:text-amber-300">
                <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />
                {differenceText(t)}
              </p>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
