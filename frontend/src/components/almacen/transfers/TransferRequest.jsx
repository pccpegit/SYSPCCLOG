import { Link } from 'react-router-dom';
import { ClipboardList } from 'lucide-react';
import { Chip } from '../ui';

// SYSPCC-048 — requerimiento al que pertenece un traslado. Quien llega a los traslados puede verlo:
// Logística y el Central ven todos; el almacenero de obra, los de su proyecto (que es el destino).

const requestPath = (request) => `/rq/requests/${request.id}`;

/** `highlight`: en «Por recibir» se destaca como entrega de un requerimiento. */
export default function TransferRequest({ request, highlight = false }) {
  if (!request) return null;
  const link = (
    <Link to={requestPath(request)} className="font-mono underline">{request.request_number}</Link>
  );
  if (highlight) {
    return (
      <Chip tone="blue" icon={ClipboardList} className="mt-1">
        <span>Entrega del requerimiento {link}</span>
      </Chip>
    );
  }
  return <span className="block text-xs text-gray-600">Requerimiento {link}</span>;
}
