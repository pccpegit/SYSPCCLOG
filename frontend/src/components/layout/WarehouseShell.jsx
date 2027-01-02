import { useEffect, useRef, useState } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from '../../context/useAuth';
import { ActiveWarehouseProvider } from '../../context/ActiveWarehouseContext';
import { useActiveWarehouse, useSiteConsult } from '../../context/useActiveWarehouse';
import WarehouseSwitcher from '../almacen/WarehouseSwitcher';
import { NoWarehouse } from '../almacen/scope';
import { ErrorBlock, LoadingBlock } from '../almacen/ui';
import WarehouseSidebar from './WarehouseSidebar';
import Header from './Header';
import RouteOutlet from './RouteOutlet';
import { useTransferSummary } from '../../context/transferSummary';
import TransferSummaryProvider from '../../context/TransferSummaryProvider';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';

export default function WarehouseShell() {
  const { isAuthenticated, isLoading } = useAuth();
  const [sidebarOpen, setSidebarOpen] = useState(false);

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-app">
        <div className="flex flex-col items-center gap-3">
          <div className="animate-spin rounded-full h-8 w-8 border-2 border-gray-200 border-t-emerald-600" />
          <p className="text-sm text-gray-400">Cargando módulo...</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) return <Navigate to="/login" replace />;

  return (
    <ActiveWarehouseProvider>
      <TransferSummaryProvider>
        <LoanSummaryProvider>
          <div className="flex min-h-screen bg-app">
            <WarehouseSidebar isOpen={sidebarOpen} onClose={() => setSidebarOpen(false)} />
            <div className="flex-1 lg:ml-[260px] flex flex-col min-h-screen min-w-0">
              <WarehouseHeader onMenuClick={() => setSidebarOpen(true)} />
              <ModuleContent />
            </div>
          </div>
        </LoanSummaryProvider>
      </TransferSummaryProvider>
    </ActiveWarehouseProvider>
  );
}

function WarehouseHeader({ onMenuClick }) {
  const incoming = Number(useTransferSummary().summary?.incoming_in_transit) || 0;
  return (
    <Header
      onMenuClick={onMenuClick}
      leading={<WarehouseSwitcher />}
      menuCount={incoming}
      menuNotice={`${incoming} ${incoming === 1 ? 'traslado' : 'traslados'} por recibir`}
    />
  );
}

/** La pantalla actual, una vez resuelto el almacén. Cambiar de almacén la vuelve a montar. */
function ModuleContent() {
  const { loading, error, reload, warehouses, activeId, isAll, canViewAll, canManage } = useActiveWarehouse();
  const { pathname } = useLocation();
  const siteConsult = useSiteConsult();
  const mainRef = useRef(null);
  const shownRef = useRef(null);
  const key = loading ? null : (isAll ? 'all' : activeId);

  // Al cambiar de almacén la pantalla se vuelve a montar: si el botón que se pulsó ya
  // no existe, el foco va al título de la pantalla nueva (o al contenido, si aún carga).
  useEffect(() => {
    if (key === null) return;
    const changed = shownRef.current !== null && shownRef.current !== key;
    shownRef.current = key;
    if (!changed || document.activeElement !== document.body) return;
    const target = mainRef.current?.querySelector('h1') ?? mainRef.current;
    target?.setAttribute('tabindex', '-1');
    target?.focus();
  }, [key]);

  let content;
  if (loading) content = <LoadingBlock label="Cargando su almacén…" className="h-64" />;
  else if (error) content = <ErrorBlock message="No se pudo saber qué almacenes tiene asignados." onRetry={reload} />;
  // Sin almacén siguen disponibles la administración (quien puede crearlos) y los RQ
  // pendientes del almacenero de obra, que confirma ahí la recepción.
  else if (!warehouses.length && !canViewAll
    && !(canManage && pathname === '/almacen/almacenes')
    && !(siteConsult && /^\/almacen\/pendientes\/?$/.test(pathname))) content = <NoWarehouse />;
  else {
    content = (
      <div key={key} className="page-fade-in">
        <RouteOutlet />
      </div>
    );
  }

  return (
    <main ref={mainRef} className="flex-1 px-4 py-5 sm:px-6 sm:py-6 md:px-8 md:py-7 focus:outline-none">
      {content}
    </main>
  );
}
