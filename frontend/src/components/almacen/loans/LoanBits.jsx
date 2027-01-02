import { AlertTriangle, Ban, CheckCircle, Clock, UserX } from 'lucide-react';
import { Chip } from '../ui';
import { formatISODate } from '../../../utils/almacen';

// Small pieces shared by every loan view. Each state carries icon and text, never colour alone.

/** Wide table: focusable, so it can also be scrolled with the keyboard. */
export function ScrollRegion({ label, children }) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="overflow-x-auto focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-emerald-700">
      {children}
    </div>
  );
}

/** Worker name, position and the «Cesado» mark. `worker` is `loan.worker`. */
export function WorkerName({ worker }) {
  return (
    <>
      <span className="block font-medium text-gray-900">{worker.name}</span>
      {worker.position && <span className="block text-xs text-gray-600">{worker.position}</span>}
      {worker.is_active === false && <Chip tone="amber" icon={UserX} className="mt-1">Cesado</Chip>}
    </>
  );
}

/** «Devolución prevista», with «Vencido» when it applies. */
export function DueDate({ loan }) {
  const date = formatISODate(loan.due_date);
  if (loan.is_overdue) {
    return (
      <span className="inline-flex flex-col items-start gap-1">
        <span className="font-semibold text-red-700 dark:text-red-300">{date}</span>
        <Chip tone="red" icon={AlertTriangle}>Vencido</Chip>
      </span>
    );
  }
  return date ? <span>{date}</span> : <span className="text-gray-500">Sin fecha</span>;
}

const STATUS = {
  open: { label: 'Vigente', tone: 'blue', icon: Clock },
  closed: { label: 'Devuelto', tone: 'emerald', icon: CheckCircle },
  cancelled: { label: 'Anulado', tone: 'gray', icon: Ban },
};

export function LoanStatusChip({ loan }) {
  const status = STATUS[loan.status] ?? STATUS.open;
  return <Chip tone={status.tone} icon={status.icon} className="whitespace-nowrap">{status.label}</Chip>;
}
