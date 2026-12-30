import { Link } from 'react-router-dom';
import ConfirmModal from '../../ui/ConfirmModal';
import { Banner } from '../ui';
import { deliveryTransferName, dispatchByTransferText } from '../../../utils/transfers';

// SYSPCC-048 — lo que ve el almacenero del Central cuando la entrega de un requerimiento viaja como
// traslado al almacén de la obra. El servidor decide el modo (`delivery_destination`); en modo
// consumo directo ninguna de estas piezas pinta nada.

/** Aviso antes de entregar. `name`: almacén de destino, o '' si no viaja como traslado. */
export function TransferNotice({ name, id }) {
  if (!name) return null;
  return (
    <Banner tone="blue" live>
      <span id={id}>
        Esta entrega viajará como traslado hacia el almacén <strong>«{name}»</strong>. El almacenero de obra
        deberá confirmar la recepción.
      </span>
    </Banner>
  );
}

/**
 * Aviso antes del despacho automático del flujo (módulo de requerimientos). Puede no salir nada del
 * Central, por eso no afirma que habrá un traslado.
 */
export function DispatchTransferNotice({ name }) {
  if (!name) return null;
  return (
    <Banner tone="blue" live>
      {dispatchByTransferText(name)}
    </Banner>
  );
}

/**
 * Para quien registra la recepción del requerimiento en obra: ese paso no ingresa el material al
 * stock; el traslado se recibe aparte. Sin traslados en tránsito no pinta nada.
 */
export function PendingSiteReception({ transfers }) {
  const pending = (transfers ?? []).filter((t) => t.status === 'IN_TRANSIT');
  if (!pending.length) return null;
  return (
    <Banner tone="amber" live>
      Registrar este paso no ingresa el material al stock de la obra. Para eso, confirme lo que llegó en
      {' '}Traslados → Por recibir:{' '}
      {pending.map((t, index) => (
        <span key={t.id}>
          {index > 0 && ', '}
          <Link to={`/almacen/traslados/${t.id}`} className="font-semibold font-mono underline">
            {t.transfer_number}
          </Link>
        </span>
      ))}
      .
    </Banner>
  );
}

/** Confirmación antes de registrar una entrega que viaja como traslado. */
export function TransferConfirm({ open, name, lines, onConfirm, onCancel }) {
  return (
    <ConfirmModal
      isOpen={open}
      title="¿Registrar la entrega?"
      message={`Se entregará${lines === 1 ? ' 1 línea' : `n ${lines} líneas`}. Esta entrega viajará como traslado hacia el almacén «${name}».`}
      confirmText="Registrar entrega"
      confirmColor="bg-emerald-700 hover:bg-emerald-800"
      onConfirm={onConfirm}
      onCancel={onCancel}
    >
      <p className="text-sm text-gray-600">
        El almacenero de obra deberá confirmar la recepción. Cuando la confirme, esta entrega ya no se
        podrá anular.
      </p>
    </ConfirmModal>
  );
}

/** Después de entregar: número del traslado creado, con enlace a su detalle. */
export function TransferResult({ transfer, className = '', id }) {
  if (!transfer?.id) return null;
  return (
    <p id={id} className={className}>
      Traslado{' '}
      <Link to={`/almacen/traslados/${transfer.id}`} className="font-semibold font-mono underline">
        {transfer.transfer_number}
      </Link>
      {' '}en tránsito hacia {deliveryTransferName(transfer)}. El almacenero de obra debe confirmar la recepción.
    </p>
  );
}
