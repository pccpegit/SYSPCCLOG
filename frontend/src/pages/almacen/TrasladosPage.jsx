import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AlertTriangle, History, Inbox, Send, Truck } from 'lucide-react';
import { useActiveWarehouse } from '../../context/useActiveWarehouse';
import { useTransferSummary } from '../../context/transferSummary';
import { useAuth } from '../../context/useAuth';
import MasterTabs from '../../components/requestMaster/MasterTabs';
import ExportTransfersButton from '../../components/almacen/transfers/ExportTransfersButton';
import TransferHistory from '../../components/almacen/transfers/TransferHistory';
import TransferList from '../../components/almacen/transfers/TransferList';
import TransferSendForm from '../../components/almacen/transfers/TransferSendForm';
import { RequireOperableWarehouse, ScopeNote } from '../../components/almacen/scope';
import { PageHeader } from '../../components/almacen/ui';
import { TRANSFER_LOGISTICS_ROLES } from '../../data/almacenRoles';
import { hasAnyRole } from '../../utils/almacen';
import { panelDomId, tabDomId } from '../../utils/requestMaster';

const withCount = (label, count) => (count > 0 ? `${label} (${count})` : label);

/** Traslados entre almacenes (SYSPCC-047). La pestaña queda en la URL (`?tab=`). */
export default function TrasladosPage() {
  const { userRoles = [] } = useAuth();
  const { activeId } = useActiveWarehouse();
  const { summary } = useTransferSummary();
  const [searchParams, setSearchParams] = useSearchParams();
  const logistics = hasAnyRole(userRoles, TRANSFER_LOGISTICS_ROLES);

  const tabs = [
    { id: 'enviar', label: 'Enviar', icon: Send },
    { id: 'por-recibir', label: withCount('Por recibir', summary?.incoming_in_transit), icon: Inbox },
    { id: 'enviados', label: 'Enviados', icon: Truck },
    { id: 'historial', label: 'Historial', icon: History },
    ...(logistics ? [{ id: 'diferencias', label: withCount('Diferencias por conciliar', summary?.pending_resolution), icon: AlertTriangle }] : []),
  ];
  const requested = searchParams.get('tab');
  const active = tabs.some((t) => t.id === requested) ? requested : 'enviar';
  // El formulario de envío se conserva al mirar otra pestaña: no se pierde lo escrito.
  const [sendVisited, setSendVisited] = useState(active === 'enviar');
  if (active === 'enviar' && !sendVisited) setSendVisited(true);

  const panel = (id) => {
    if (id === 'por-recibir') {
      return (
        <TransferList
          key={id}
          receive
          warehouseId={activeId}
          params={{ direction: 'incoming', status: 'IN_TRANSIT', ordering: 'created_at' }}
          caption="Traslados por recibir, del más antiguo al más reciente"
          emptyTitle="No hay traslados por recibir."
          emptyHint="Cuando otro almacén le envíe material, aparecerá aquí."
        />
      );
    }
    if (id === 'enviados') {
      return (
        <TransferList
          key={id}
          warehouseId={activeId}
          params={{ direction: 'outgoing' }}
          caption="Traslados enviados"
          emptyTitle="Todavía no se ha enviado ningún traslado."
        />
      );
    }
    if (id === 'historial') return <TransferHistory />;
    const pendingParams = { pending_resolution: 'true', ordering: 'created_at' };
    return (
      <div className="space-y-4">
        <div className="flex justify-end">
          <ExportTransfersButton params={pendingParams} warehouseId={activeId} />
        </div>
        <TransferList
          key={id}
          warehouseId={activeId}
          params={pendingParams}
          caption="Traslados con diferencia por conciliar"
          emptyTitle="No hay diferencias por conciliar."
        />
      </div>
    );
  };

  return (
    <div className="space-y-5 max-w-6xl mx-auto">
      <div className="space-y-2">
        <PageHeader title="Traslados" subtitle="Envíe material a otro almacén y confirme lo que llega al suyo." icon={Truck} />
        <ScopeNote />
      </div>

      <MasterTabs
        accent="emerald"
        label="Secciones de traslados"
        tabs={tabs}
        active={active}
        onChange={(id) => setSearchParams({ tab: id }, { replace: true })}
      />

      {sendVisited && (
        <div role="tabpanel" id={panelDomId('enviar')} aria-labelledby={tabDomId('enviar')} hidden={active !== 'enviar'}>
          <RequireOperableWarehouse action="un traslado" heading="h2" why="saber desde qué almacén sale el material">
            <TransferSendForm />
          </RequireOperableWarehouse>
        </div>
      )}
      {active !== 'enviar' && (
        <div role="tabpanel" id={panelDomId(active)} aria-labelledby={tabDomId(active)} tabIndex={0} className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-700">
          {panel(active)}
        </div>
      )}
    </div>
  );
}
