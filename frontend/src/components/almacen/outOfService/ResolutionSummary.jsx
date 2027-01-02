import { Banner } from '../ui';
import { formatQty } from '../../../utils/almacen';
import { describeRecord } from '../../../utils/outOfService';

/** What was just resolved and what is still pending. `result`: `{ resolved, remaining }` or `{ gone }`. */
export default function ResolutionSummary({ result, titleId, onDismiss }) {
  const { resolved, remaining, gone } = result;
  const writtenOff = resolved?.status === 'written_off';
  return (
    <Banner tone={gone ? 'amber' : 'emerald'} live>
      {gone ? (
        <p id={titleId} className="font-semibold">{gone.replace(/\s*Actualice la pantalla\.\s*$/, '')} La lista se actualizó.</p>
      ) : (
        <>
          <p id={titleId} className="font-semibold">{resolved.resolution_display}: {describeRecord(resolved)}.</p>
          <div id={`${titleId}-detail`}>
          <p className="mt-1">
            {writtenOff
              ? `Las existencias se redujeron${resolved.adjustment ? `; quedó en el kardex como ajuste N° ${resolved.adjustment.movement_number}` : ''}.`
              : 'Vuelve a estar disponible.'}
          </p>
          {remaining && <p className="mt-1">Sigue pendiente: {formatQty(remaining.quantity)} {remaining.inventory.unit}.</p>}
          </div>
        </>
      )}
      <button type="button" onClick={onDismiss} className="mt-1 inline-flex min-h-11 items-center font-semibold underline">Cerrar aviso</button>
    </Banner>
  );
}
