import { Download, Loader2 } from 'lucide-react';
import { exportTransfers } from '../../../api/almacen';
import { useWarehouseErrors } from '../../../context/useActiveWarehouse';
import useFileDownload from '../../../hooks/useFileDownload';
import { localISODate } from '../../../utils/almacen';
import { btnSecondary } from '../uiStyles';

/** Excel de los traslados con los mismos filtros y alcance que la lista en pantalla. */
export default function ExportTransfersButton({ params, warehouseId, disabled = false }) {
  const { describeDownload } = useWarehouseErrors();
  const download = useFileDownload();
  const run = () => {
    if (disabled) return;
    download.run(
      () => exportTransfers(params, warehouseId),
      `traslados_${localISODate()}.xlsx`,
      (err) => describeDownload(err, 'No se pudo exportar los traslados. Intente nuevamente.'),
    );
  };
  return (
    <button type="button" onClick={run} aria-disabled={download.busy || disabled} className={btnSecondary}>
      {download.busy ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Download size={16} aria-hidden="true" />}
      Exportar a Excel
    </button>
  );
}
