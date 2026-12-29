import { Link } from 'react-router-dom';

/** Bajo «Traslado enviado/recibido»: el otro almacén y el enlace al traslado. */
export default function MovementTransferNote({ transfer }) {
  return (
    <span className="mt-1 block text-xs text-gray-600">
      {transfer.detail && <span className="block">{transfer.detail}</span>}
      <Link to={`/almacen/traslados/${transfer.id}`} className="inline-block py-1 font-mono font-semibold text-emerald-700 dark:text-emerald-400 underline">
        {transfer.number || 'Ver traslado'}
      </Link>
    </span>
  );
}
