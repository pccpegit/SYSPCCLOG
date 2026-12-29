import { AlertTriangle, Ban, CheckCircle, Truck } from 'lucide-react';
import { Chip } from '../ui';
import { TRANSFER_STATUS } from '../../../utils/transfers';

const ICONS = { IN_TRANSIT: Truck, RECEIVED: CheckCircle, RECEIVED_WITH_DIFFERENCE: AlertTriangle, CANCELLED: Ban };

/** Estado del traslado con icono y texto (nunca solo color). */
export default function TransferStatusChip({ transfer }) {
  const status = TRANSFER_STATUS[transfer.status];
  const { has_difference: hasDifference, resolved } = transfer.difference ?? {};
  return (
    <span className="inline-flex flex-col items-start gap-1">
      <Chip tone={status?.tone} icon={ICONS[transfer.status]} className="whitespace-nowrap">
        {transfer.status_display || status?.label || transfer.status}
      </Chip>
      {hasDifference && <span className="text-xs text-gray-600">{resolved ? 'Diferencia conciliada' : 'Por conciliar'}</span>}
    </span>
  );
}
