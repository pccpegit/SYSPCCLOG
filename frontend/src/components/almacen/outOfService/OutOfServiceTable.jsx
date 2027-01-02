import { CheckCircle, PackageCheck, Trash2, Wrench } from 'lucide-react';
import { ScrollRegion } from '../loans/LoanBits';
import { Chip } from '../ui';
import { btnSecondary, thCls } from '../uiStyles';
import { formatISODate, formatQty } from '../../../utils/almacen';
import { isLost, originLabel, reasonLabel } from '../../../utils/outOfService';

function ResolutionChip({ record }) {
  const writtenOff = record.status === 'written_off';
  // The label is the server's: «Reparado», «Recuperado» or «Dado de baja».
  return (
    <Chip tone={writtenOff ? 'red' : 'emerald'} icon={writtenOff ? Trash2 : CheckCircle} className="whitespace-nowrap">
      {record.resolution_display}
    </Chip>
  );
}

/** Names the record for screen readers: the same item may have several. */
const recordName = (record) =>
  `${record.inventory.product_code} ${record.inventory.description}, ${formatQty(record.quantity)} ${record.inventory.unit} del ${formatISODate(record.reported_on)}, ${reasonLabel(record)}`;

// The actions stay in sight while the table scrolls sideways (counter tablet); the shadow says there
// is more behind. Opaque background: the other columns pass under it.
const pinnedCls = 'sticky right-0 border-l border-gray-100 shadow-[-10px_0_10px_-10px_rgba(0,0,0,0.3)]';

function Actions({ record, onRepair, onWriteOff, explainOtherPerson }) {
  const own = !record.can_write_off && explainOtherPerson(record);
  const ownId = `oos-own-${record.id}`;
  return (
    <div className="flex flex-col items-end gap-2">
      <div className="flex flex-col items-stretch gap-2">
        {record.can_repair && (
          <button type="button" onClick={() => onRepair(record)} aria-label={`Marcar como ${isLost(record) ? 'recuperado' : 'reparado'} ${recordName(record)}`} aria-describedby={own ? ownId : undefined} className={btnSecondary}>
            {isLost(record)
              ? <><PackageCheck size={15} aria-hidden="true" /> Recuperado</>
              : <><Wrench size={15} aria-hidden="true" /> Reparado</>}
          </button>
        )}
        {record.can_write_off && (
          <button type="button" onClick={() => onWriteOff(record)} aria-label={`Dar de baja ${recordName(record)}`} className={`${btnSecondary} !text-rose-700 dark:!text-rose-300`}>
            <Trash2 size={15} aria-hidden="true" /> Dar de baja
          </button>
        )}
      </div>
      {own && (
        <p id={ownId} className="max-w-[11rem] whitespace-normal text-right text-xs text-gray-600">
          Usted reportó este registro: la baja debe aprobarla otro Jefe o Supervisor Logístico.
        </p>
      )}
    </div>
  );
}

/**
 * Unserviceable records as a table: pending ones with their actions, resolved ones with how they
 * ended. `explainOtherPerson(record)` says whether to explain why the user cannot write it off.
 */
export default function OutOfServiceTable({
  rows, resolved = false, caption, showWarehouse = false, onRepair, onWriteOff, explainOtherPerson,
}) {
  return (
    <ScrollRegion label={caption}>
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="bg-gray-50 border-b border-gray-100 text-left">
            <th scope="col" className={thCls}>Fecha</th>
            {showWarehouse && <th scope="col" className={thCls}>Almacén</th>}
            <th scope="col" className={thCls}>Ítem</th>
            <th scope="col" className={`${thCls} text-right`}>Cantidad</th>
            <th scope="col" className={thCls}>Motivo</th>
            <th scope="col" className={thCls}>Origen</th>
            <th scope="col" className={thCls}>Nota</th>
            <th scope="col" className={thCls}>Reportó</th>
            {resolved ? (
              <>
                <th scope="col" className={thCls}>Resolución</th>
                <th scope="col" className={thCls}>Nota de la resolución</th>
              </>
            ) : (
              <th scope="col" className={`${thCls} ${pinnedCls} bg-gray-50`}><span className="sr-only">Acciones</span></th>
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {rows.map((record) => (
            <tr key={record.id} className="align-top hover:bg-gray-50">
              <td className="px-4 py-3 whitespace-nowrap text-xs text-gray-700">{formatISODate(record.reported_on)}</td>
              {showWarehouse && <td className="px-4 py-3 text-xs text-gray-700">{record.warehouse?.name}</td>}
              <th scope="row" className="px-4 py-3 min-w-[12rem] text-left font-normal">
                <span className="block font-mono text-xs font-semibold text-gray-900">{record.inventory.product_code}</span>
                <span className="block text-gray-800">{record.inventory.description}</span>
                {record.inventory.serial_number && (
                  <span className="block text-xs text-gray-600 break-all">Serie {record.inventory.serial_number}</span>
                )}
              </th>
              <td className="px-4 py-3 text-right tabular-nums whitespace-nowrap font-semibold text-gray-900">
                {formatQty(record.quantity)} {record.inventory.unit}
              </td>
              <td className="px-4 py-3">
                <Chip tone={record.reason === 'LOST' ? 'violet' : 'amber'} className="whitespace-nowrap">{reasonLabel(record)}</Chip>
              </td>
              <td className="px-4 py-3 min-w-[10rem] text-xs text-gray-700">{originLabel(record)}</td>
              <td className="px-4 py-3 min-w-[12rem] text-xs text-gray-700 break-words">{record.note}</td>
              <td className="px-4 py-3 min-w-[8rem] text-xs text-gray-700">{record.reported_by?.full_name}</td>
              {resolved ? (
                <>
                  <td className="px-4 py-3 min-w-[9rem] text-xs text-gray-700">
                    <ResolutionChip record={record} />
                    <span className="block mt-1">{formatISODate(record.resolved_on)}</span>
                    <span className="block">{record.resolved_by?.full_name}</span>
                  </td>
                  <td className="px-4 py-3 min-w-[12rem] text-xs text-gray-700 break-words">
                    <span className="block">{record.resolution_note}</span>
                    {record.adjustment && (
                      <span className="block mt-1 font-medium">Ajuste N° {record.adjustment.movement_number}</span>
                    )}
                  </td>
                </>
              ) : (
                <td className={`px-3 py-3 text-right whitespace-nowrap bg-white ${pinnedCls}`}>
                  <Actions record={record} onRepair={onRepair} onWriteOff={onWriteOff} explainOtherPerson={explainOtherPerson} />
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}
