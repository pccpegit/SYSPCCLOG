import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import App from './App';
import { useAuth } from './context/useAuth';

// SYSPCC-025 · QA ronda 1 — protección de rutas de /almacen a nivel de App.
// El servidor valida cada permiso igual; aquí se prueba que la UI no deje entrar ni muestre la
// pantalla equivocada. Las pantallas se sustituyen por marcadores: solo importa la redirección.

vi.mock('./context/useAuth', () => ({ useAuth: vi.fn() }));
vi.mock('./context/AuthContext', () => ({
  AuthProvider: ({ children }) => children,
}));

// Almacén activo del shell simulado (por defecto, el Central).
const shellWarehouse = vi.hoisted(() => ({ value: undefined }));
vi.mock('./components/layout/WarehouseShell', async () => {
  const { Outlet } = await import('react-router-dom');
  const { ActiveWarehouseContext } = await import('./context/contexts');
  const { makeWarehouseContext } = await import('./test/warehouseFixtures');
  return {
    default: () => (
      <ActiveWarehouseContext.Provider value={makeWarehouseContext(shellWarehouse.value)}>
        <div data-testid="shell"><Outlet /></div>
      </ActiveWarehouseContext.Provider>
    ),
  };
});

// Declaración de función (no const): vi.mock se eleva sobre el resto del módulo.
function stub(name) {
  return { default: () => <p>{name}</p> };
}
vi.mock('./pages/almacen/AlmacenDashboardPage', () => stub('PANTALLA Tablero'));
vi.mock('./pages/almacen/InventarioPage', () => stub('PANTALLA Inventario'));
vi.mock('./pages/almacen/KardexPage', () => stub('PANTALLA Kardex'));
vi.mock('./pages/almacen/EntradaPage', () => stub('PANTALLA Ingreso'));
vi.mock('./pages/almacen/SalidaPage', () => stub('PANTALLA Egreso'));
vi.mock('./pages/almacen/VoucherPrint', () => stub('PANTALLA Vale'));
vi.mock('./pages/almacen/MovimientosPage', () => stub('PANTALLA Movimientos'));
vi.mock('./pages/almacen/PendientesPage', () => stub('PANTALLA Pendientes'));
vi.mock('./pages/almacen/ResumenPage', () => stub('PANTALLA Resumen'));
vi.mock('./pages/almacen/TransferenciaPage', () => stub('PANTALLA Transferencia'));
vi.mock('./pages/almacen/ImportarPage', () => stub('PANTALLA Importar'));
vi.mock('./pages/auth/LoginPage', () => stub('PANTALLA Login'));
vi.mock('./pages/auth/SystemSelectPage', () => stub('PANTALLA Selector de sistema'));

const WAREHOUSE_ROLES = ['CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE', 'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'];
const OTHER_ROLES = ['REQUESTER', 'PROJECT_RESIDENT', 'PROJECT_CONTROL', 'GENERAL_MANAGER', 'DIRECT_SUPERVISOR',
  'ADMIN_MANAGER', 'PASAJES_MANAGER', 'HR_MANAGER'];

function visit(path, roles, { authenticated = true, loading = false } = {}) {
  useAuth.mockReturnValue({
    isLoading: loading,
    isAuthenticated: authenticated,
    userRoles: roles,
    currentUser: authenticated ? { must_change_password: false } : null,
  });
  window.history.pushState({}, '', path);
  return render(<App />);
}

vi.mock('./pages/almacen/PickingPage', () => stub('PANTALLA Picking'));
vi.mock('./pages/almacen/AlmacenesPage', () => stub('PANTALLA Almacenes'));

beforeEach(() => {
  vi.clearAllMocks();
  shellWarehouse.value = undefined;
});

describe('/almacen — acceso al módulo', () => {
  it.each(WAREHOUSE_ROLES)('%s entra al tablero', async (role) => {
    visit('/almacen', [role]);
    expect(await screen.findByText('PANTALLA Tablero')).toBeInTheDocument();
  });

  it.each(OTHER_ROLES)('%s no entra: vuelve al selector de sistema', (role) => {
    visit('/almacen/inventario', [role]);
    expect(screen.queryByText('PANTALLA Inventario')).not.toBeInTheDocument();
    expect(screen.getByText('PANTALLA Selector de sistema')).toBeInTheDocument();
  });

  it('sin sesión va al login', () => {
    visit('/almacen/resumen', [], { authenticated: false });
    expect(screen.getByText('PANTALLA Login')).toBeInTheDocument();
  });

  it('mientras se restaura la sesión no muestra nada (ni parpadea otra pantalla)', () => {
    visit('/almacen/importar', [], { loading: true });
    expect(screen.queryByText(/PANTALLA/)).not.toBeInTheDocument();
  });
});

describe('/almacen/importar — solo Almacén Central y Jefatura de Logística', () => {
  it.each(['CENTRAL_WAREHOUSE', 'LOGISTICS_CHIEF'])('%s ve la pantalla', async (role) => {
    visit('/almacen/importar', [role]);
    expect(await screen.findByText('PANTALLA Importar')).toBeInTheDocument();
  });

  it.each(['SITE_WAREHOUSE', 'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR'])('%s vuelve al tablero', async (role) => {
    visit('/almacen/importar', [role]);
    expect(await screen.findByText('PANTALLA Tablero')).toBeInTheDocument();
    expect(screen.queryByText('PANTALLA Importar')).not.toBeInTheDocument();
  });

  it('un usuario con varios roles entra si alguno lo permite', async () => {
    visit('/almacen/importar', ['SITE_WAREHOUSE', 'LOGISTICS_CHIEF']);
    expect(await screen.findByText('PANTALLA Importar')).toBeInTheDocument();
  });
});

describe('/almacen/transferencia — solo el almacenero del Central', () => {
  it.each(['CENTRAL_WAREHOUSE'])('%s ve la pantalla', async (role) => {
    visit('/almacen/transferencia', [role]);
    expect(await screen.findByText('PANTALLA Transferencia')).toBeInTheDocument();
  });

  it.each(['SITE_WAREHOUSE', 'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'])('%s vuelve al tablero', async (role) => {
    visit('/almacen/transferencia', [role]);
    expect(await screen.findByText('PANTALLA Tablero')).toBeInTheDocument();
    expect(screen.queryByText('PANTALLA Transferencia')).not.toBeInTheDocument();
  });
});

describe('/almacen — pantallas abiertas a los cinco roles', () => {
  const OPEN = [
    ['/almacen/inventario', 'Inventario'], ['/almacen/inventario/7', 'Kardex'], ['/almacen/entrada', 'Ingreso'],
    ['/almacen/salida', 'Egreso'], ['/almacen/salida/7/voucher', 'Vale'], ['/almacen/movimientos', 'Movimientos'],
    ['/almacen/pendientes', 'Pendientes'], ['/almacen/resumen', 'Resumen'],
  ];

  it.each(OPEN.flatMap(([path, name]) => WAREHOUSE_ROLES.map((role) => [path, name, role])))(
    '%s lo ve %s',
    async (path, name, role) => {
      visit(path, [role]);
      expect(await screen.findByText(`PANTALLA ${name}`)).toBeInTheDocument();
    },
  );
});

describe('/almacen — usuario que debe cambiar la contraseña', () => {
  it('no llega al módulo hasta cambiarla', () => {
    useAuth.mockReturnValue({
      isLoading: false, isAuthenticated: true, userRoles: ['CENTRAL_WAREHOUSE'],
      currentUser: { must_change_password: true },
    });
    window.history.pushState({}, '', '/almacen/resumen');
    render(<App />);
    expect(screen.queryByText('PANTALLA Resumen')).not.toBeInTheDocument();
  });
});

describe('/almacen — funciones del Almacén Central (SYSPCC-045)', () => {
  it.each([
    ['/almacen/importar', 'Importar', 'Importar Excel'],
    ['/almacen/pendientes', 'Pendientes', 'RQ Pendientes'],
    ['/almacen/pendientes/4/picking', 'Picking', 'Picking'],
    ['/almacen/transferencia', 'Transferencia', 'Transferencia interna'],
  ])('%s con un almacén de obra activo explica que es del Central', async (path, screenName, feature) => {
    const { OBRA_A } = await import('./test/warehouseFixtures');
    shellWarehouse.value = { active: OBRA_A };
    visit(path, ['CENTRAL_WAREHOUSE']);
    expect(await screen.findByRole('heading', { name: 'Función del Almacén Central' })).toBeInTheDocument();
    expect(screen.getByText(`«${feature}» solo se usa en el Almacén Central.`)).toBeInTheDocument();
    expect(screen.queryByText(`PANTALLA ${screenName}`)).not.toBeInTheDocument();
  });
});

describe('/almacen/almacenes — solo Jefatura de Logística', () => {
  it('LOGISTICS_CHIEF ve la pantalla', async () => {
    visit('/almacen/almacenes', ['LOGISTICS_CHIEF']);
    expect(await screen.findByText('PANTALLA Almacenes')).toBeInTheDocument();
  });

  it.each(WAREHOUSE_ROLES.filter((r) => r !== 'LOGISTICS_CHIEF'))('%s vuelve al tablero', async (role) => {
    visit('/almacen/almacenes', [role]);
    expect(await screen.findByText('PANTALLA Tablero')).toBeInTheDocument();
    expect(screen.queryByText('PANTALLA Almacenes')).not.toBeInTheDocument();
  });
});

describe('/almacen/pendientes — almacenero de obra', () => {
  it('con su obra activa ve la lista, pero no el picking', async () => {
    const { OBRA_A } = await import('./test/warehouseFixtures');
    shellWarehouse.value = { active: OBRA_A };
    visit('/almacen/pendientes', ['SITE_WAREHOUSE']);
    expect(await screen.findByText('PANTALLA Pendientes')).toBeInTheDocument();
    window.history.pushState({}, '', '/almacen/pendientes/4/picking');
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'Función del Almacén Central' })).toBeInTheDocument();
    expect(screen.queryByText('PANTALLA Picking')).not.toBeInTheDocument();
  });
});

describe('/almacen/pendientes — almacenero de obra sin almacén (R-1)', () => {
  it('la ruta lo deja entrar', async () => {
    shellWarehouse.value = { active: null, warehouses: [] };
    visit('/almacen/pendientes', ['SITE_WAREHOUSE']);
    expect(await screen.findByText('PANTALLA Pendientes')).toBeInTheDocument();
  });
});

