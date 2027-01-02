import { NavLink, useNavigate } from 'react-router-dom';
import {
  LayoutDashboard,
  Package,
  ArrowDownToLine,
  ArrowUpFromLine,
  ArrowLeftRight,
  ArrowRightLeft,
  ClipboardList,
  ChevronLeft,
  FileUp,
  Scale,
  X,
  Warehouse,
  Settings,
  Building2,
  Truck,
  Wrench,
  PackageX,
} from 'lucide-react';
import { useAuth } from '../../context/useAuth';
import { useActiveWarehouse, useSiteConsult } from '../../context/useActiveWarehouse';
import { useTransferSummary } from '../../context/transferSummary';
import { useLoanSummary } from '../../context/loanSummary';
import { FLOOR_TRANSFER_ROLES, IMPORT_ROLES, MANAGE_WAREHOUSE_ROLES } from '../../data/almacenRoles';

// `roles` (opcional) oculta el enlace a quien no tiene ninguno de esos roles.
// `centralOnly` lo oculta cuando el almacén activo no es el Central (SYSPCC-045).
// Es solo UX: cada pantalla y cada endpoint validan el permiso por su cuenta.
const NAV_ITEMS = [
  {
    label: 'Dashboard',
    to: '/almacen',
    icon: LayoutDashboard,
    end: true,
  },
  {
    label: 'Inventario',
    to: '/almacen/inventario',
    icon: Package,
    end: false,
  },
  {
    label: 'Resumen de movimiento',
    to: '/almacen/resumen',
    icon: Scale,
    end: false,
  },
  { section: 'Operaciones' },
  {
    label: 'RQ Pendientes',
    centralOnly: true,
    siteConsult: true,
    to: '/almacen/pendientes',
    icon: ClipboardList,
    end: false,
  },
  {
    label: 'Ingreso de Material',
    to: '/almacen/entrada',
    icon: ArrowDownToLine,
    end: false,
  },
  {
    label: 'Entrega / Egreso',
    to: '/almacen/salida',
    icon: ArrowUpFromLine,
    end: false,
  },
  {
    label: 'Transferencia interna',
    centralOnly: true,
    to: '/almacen/transferencia',
    icon: ArrowRightLeft,
    end: false,
    roles: FLOOR_TRANSFER_ROLES,
  },
  {
    label: 'Préstamos',
    to: '/almacen/prestamos',
    icon: Wrench,
    end: false,
    badge: 'overdue',
  },
  {
    label: 'Traslados',
    to: '/almacen/traslados',
    icon: Truck,
    end: false,
    badge: 'incoming',
  },
  { section: 'Consultas' },
  {
    label: 'Movimientos',
    to: '/almacen/movimientos',
    icon: ArrowLeftRight,
    end: false,
  },
  {
    label: 'Inoperativos',
    to: '/almacen/inoperativos',
    icon: PackageX,
    end: false,
  },
  { section: 'Administración' },
  {
    label: 'Importar Excel',
    centralOnly: true,
    to: '/almacen/importar',
    icon: FileUp,
    end: false,
    roles: IMPORT_ROLES,
  },
  {
    label: 'Almacenes',
    to: '/almacen/almacenes',
    icon: Building2,
    end: false,
    roles: MANAGE_WAREHOUSE_ROLES,
  },
];

/** Enlaces visibles para los roles dados; una sección sin enlaces visibles se omite. */
function visibleNavItems(userRoles, { isCentral, hasWarehouse, siteConsult }) {
  const allowed = NAV_ITEMS.filter((item) => item.section || (
    (!item.roles || item.roles.some((r) => userRoles.includes(r)))
    && (!item.centralOnly || isCentral || (item.siteConsult && siteConsult))
    // Sin almacén solo quedan la administración y los RQ pendientes del almacenero de obra.
    && (hasWarehouse || item.to === '/almacen/almacenes' || (item.siteConsult && siteConsult))
  ));
  return allowed.filter((item, idx) => !item.section || (allowed[idx + 1] && !allowed[idx + 1].section));
}

const ACCENT = {
  activeBg: 'bg-emerald-500/12',
  activeText: 'text-emerald-400',
  activeIcon: 'text-emerald-400',
  activeBar: 'bg-emerald-400',
  activeIconBg: 'bg-emerald-500/20',
  dot: 'bg-emerald-400',
  dotGlow: 'shadow-[0_0_8px_2px_rgba(52,211,153,0.35)]',
  brandGradient: 'from-emerald-500 to-teal-600',
};

export default function WarehouseSidebar({ isOpen, onClose }) {
  const navigate = useNavigate();
  const { userRoles } = useAuth();
  const { isCentral, warehouses, canViewAll } = useActiveWarehouse();
  const siteConsult = useSiteConsult();
  const incoming = Number(useTransferSummary().summary?.incoming_in_transit) || 0;
  const overdue = Number(useLoanSummary().summary?.overdue) || 0;
  const badges = {
    incoming: { count: incoming, text: `${incoming} por recibir`, cls: 'bg-amber-400 text-gray-950' },
    overdue: {
      count: overdue,
      text: `${overdue} ${overdue === 1 ? 'préstamo vencido' : 'préstamos vencidos'}`,
      cls: 'bg-red-600 text-white',
    },
  };
  const navItems = visibleNavItems(userRoles ?? [], { siteConsult, isCentral, hasWarehouse: warehouses.length > 0 || canViewAll });

  return (
    <>
      {isOpen && (
        <div
          className="fixed inset-0 bg-black/60 backdrop-blur-[6px] z-20 lg:hidden transition-opacity duration-300"
          onClick={onClose}
          aria-hidden="true"
        />
      )}

      <aside
        className={[
          'fixed left-0 top-0 h-screen w-[260px] flex flex-col z-30',
          'bg-gradient-to-b from-[#0c1220] via-[#0a0f1a] to-[#080c14]',
          'border-r border-white/[0.05]',
          'transform transition-transform duration-300 ease-[cubic-bezier(0.4,0,0.2,1)]',
          isOpen ? 'translate-x-0' : '-translate-x-full',
          'lg:translate-x-0',
        ].join(' ')}
      >
        {/* ── Logo / Brand ── */}
        <div className="shrink-0 border-b border-white/[0.05]">
          {/* Close button — mobile only */}
          <div className="flex justify-end px-3 pt-3 lg:hidden">
            <button
              onClick={onClose}
              className="p-1.5 rounded-lg text-white/60 hover:text-white hover:bg-white/10 transition-colors"
              aria-label="Cerrar menú"
            >
              <X size={18} />
            </button>
          </div>

          {/* Logo — full width clickable, centered */}
          <button
            onClick={() => { onClose(); navigate('/'); }}
            className="group w-full flex justify-center px-5 py-4 lg:pt-5 hover:bg-white/[0.03] active:scale-[0.95] active:brightness-75 transition-all duration-150"
            title="Ir al menú principal"
          >
            <img
              src="/images/logo-blanco.png"
              alt="PCC"
              className="h-11 w-auto object-contain group-hover:brightness-125 transition-all duration-200"
            />
          </button>

          {/* Module badge */}
          <div className="px-5 pb-4 flex items-center gap-2.5">
            <div className={`w-8 h-8 rounded-lg bg-gradient-to-br ${ACCENT.brandGradient} flex items-center justify-center shadow-md`}>
              <Warehouse size={15} className="text-white" strokeWidth={2} />
            </div>
            <div className="leading-tight">
              <p className="text-[13px] font-bold text-white/90 tracking-tight font-display">Almacén</p>
              <p className="text-[11px] text-white/60 font-medium">Control de Inventario</p>
            </div>
          </div>
        </div>

        {/* ── Navigation ── */}
        <nav className="flex-1 overflow-y-auto px-3 pt-3 pb-4">
          <ul className="flex flex-col gap-0.5">
            {navItems.map((item, idx) => {
              if (item.section) {
                return (
                  <li key={`section-${idx}`} className="pt-5 pb-1.5 px-3">
                    <p className="text-[11px] font-bold text-white/60 uppercase tracking-[0.15em] font-display">
                      {item.section}
                    </p>
                  </li>
                );
              }

              const Icon = item.icon;
              const badge = badges[item.badge]?.count > 0 ? badges[item.badge] : null;
              return (
                <li key={item.to}>
                  <NavLink
                    to={item.badge === 'incoming' && badge ? `${item.to}?tab=por-recibir` : item.to}
                    end={item.end}
                    onClick={onClose}
                    className={({ isActive }) =>
                      [
                        'group relative flex items-center gap-3 px-3 py-2.5 rounded-xl text-[13px] font-medium',
                        'transition-all duration-150 active:scale-[0.97] active:brightness-90',
                        isActive
                          ? `${ACCENT.activeBg} ${ACCENT.activeText}`
                          : 'text-white/60 hover:bg-white/[0.04] hover:text-white',
                      ].join(' ')
                    }
                  >
                    {({ isActive }) => (
                      <>
                        {isActive && (
                          <div className={`absolute left-0 top-1/2 -translate-y-1/2 w-[3px] h-5 rounded-r-full ${ACCENT.activeBar}`} />
                        )}

                        <div className={[
                          'w-8 h-8 rounded-lg flex items-center justify-center shrink-0 transition-all duration-200',
                          isActive
                            ? ACCENT.activeIconBg
                            : 'bg-white/[0.03] group-hover:bg-white/[0.06]',
                        ].join(' ')}>
                          <Icon
                            size={16}
                            className={isActive ? ACCENT.activeIcon : 'text-white/50 group-hover:text-white/75'}
                            strokeWidth={isActive ? 2.2 : 1.6}
                          />
                        </div>

                        <span className="font-display truncate">{item.label}</span>

                        {badge && (
                          <span className={`ml-auto min-w-6 rounded-full px-1.5 py-0.5 text-center text-[11px] font-bold tabular-nums ${badge.cls}`}>
                            <span aria-hidden="true">{badge.count}</span>
                            <span className="sr-only">: {badge.text}</span>
                          </span>
                        )}

                        {isActive && !badge && (
                          <div className={`ml-auto w-1.5 h-1.5 rounded-full ${ACCENT.dot} ${ACCENT.dotGlow}`} />
                        )}
                      </>
                    )}
                  </NavLink>
                </li>
              );
            })}
          </ul>
        </nav>

        {/* ── Footer ── */}
        <div className="shrink-0 px-3 pb-3 space-y-1">
          <div className="mx-2 mb-1">
            <div className="h-px bg-gradient-to-r from-transparent via-white/[0.06] to-transparent" />
          </div>

          <button
            onClick={() => { onClose(); navigate('/settings'); }}
            className="group w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-[13px] font-medium text-white/60 hover:bg-white/[0.04] hover:text-white active:scale-[0.97] active:brightness-90 transition-all duration-150"
          >
            <div className="w-8 h-8 rounded-lg bg-white/[0.03] group-hover:bg-white/[0.06] flex items-center justify-center transition-all duration-200">
              <Settings size={16} className="text-white/50 group-hover:text-white/75" strokeWidth={1.6} />
            </div>
            <span className="font-display">Configuración</span>
          </button>

          <button
            onClick={() => { onClose(); navigate('/'); }}
            className="group w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-[13px] font-medium text-white/60 hover:bg-white/[0.04] hover:text-white active:scale-[0.97] active:brightness-90 transition-all duration-150"
          >
            <div className="w-8 h-8 rounded-lg bg-white/[0.03] group-hover:bg-white/[0.06] flex items-center justify-center transition-all duration-200">
              <ChevronLeft size={16} className="text-white/50 group-hover:text-white/75" strokeWidth={1.6} />
            </div>
            <span className="font-display">Menú principal</span>
          </button>

          <div className="mx-2 mt-1">
            <div className="h-px bg-gradient-to-r from-transparent via-white/[0.04] to-transparent" />
          </div>
          <div className="px-3 py-2.5 flex items-center gap-2">
            <div className={`w-1.5 h-1.5 rounded-full ${ACCENT.dot} ${ACCENT.dotGlow}`} />
            <p className="text-[11px] text-white/45 font-medium font-display">
              Módulo Almacén &middot; v1.0
            </p>
          </div>
        </div>
      </aside>
    </>
  );
}
