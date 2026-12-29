import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import WarehouseShell from './WarehouseShell';
import { storageKey } from '../../utils/activeWarehouse';
import PendientesPage from '../../pages/almacen/PendientesPage';
import { ToastProvider } from '../../context/ToastContext';
import { getPendingCount, getPendingRequests } from '../../api/almacen';
import { getAvailableActions, getRequest, performAction } from '../../api/requests';
import { pendingRow } from '../../test/pickingFixtures';
import { useActiveWarehouse, useWarehouseDirtyGuard } from '../../context/useActiveWarehouse';
import { CentralOnly } from '../almacen/scope';
import { useAuth } from '../../context/useAuth';
import { ThemeProvider } from '../../context/ThemeContext';
import { getWarehouseScope } from '../../api/almacen';
import { CENTRAL, OBRA_A, OBRA_B, scopeResponse } from '../../test/warehouseFixtures';

vi.mock('../../api/almacen');
vi.mock('../../api/requests');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

/** Pantalla de prueba: muestra el almacén y permite simular un formulario con datos. */
function Screen({ dirty = false }) {
  const { scopeName } = useActiveWarehouse();
  useWarehouseDirtyGuard(dirty);
  return <p>Pantalla de {scopeName}</p>;
}

function view({ route = '/almacen', dirty = false } = {}) {
  render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/almacen" element={<WarehouseShell />}>
            <Route index element={<Screen dirty={dirty} />} />
            <Route path="almacenes" element={<p>Administración de almacenes</p>} />
            <Route path="picking" element={<CentralOnly feature="Picking"><h1>Picking del Central</h1></CentralOnly>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

const selector = () => screen.getByRole('combobox', { name: 'Almacén' });
const choose = async (user, name) => {
  await user.click(selector());
  await user.click(screen.getByRole('option', { name }));
};
const link = (name) => screen.queryByRole('link', { name });

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  useAuth.mockReturnValue({
    isAuthenticated: true,
    isLoading: false,
    userRoles: ['CENTRAL_WAREHOUSE'],
    currentUser: { id: 5, full_name: 'Apellido Prueba', roles: [] },
    primaryRole: 'CENTRAL_WAREHOUSE',
    logout: vi.fn(),
  });
  getWarehouseScope.mockResolvedValue(scopeResponse());
});

describe('WarehouseShell — estados del alcance', () => {
  it('muestra la carga mientras averigua el almacén', () => {
    getWarehouseScope.mockReturnValue(new Promise(() => {}));
    view();
    expect(screen.getByText('Cargando su almacén…')).toBeInTheDocument();
  });

  it('error con reintento', async () => {
    getWarehouseScope.mockRejectedValueOnce(new Error('red'));
    const user = view();
    expect(await screen.findByRole('alert')).toHaveTextContent('No se pudo saber qué almacenes tiene asignados.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('Pantalla de Almacén Central')).toBeInTheDocument();
  });

  it('un solo almacén: rótulo fijo, sin selector', async () => {
    view();
    await screen.findByText('Pantalla de Almacén Central');
    expect(screen.getByRole('banner')).toHaveTextContent('Almacén: Almacén Central');
    expect(screen.queryByRole('combobox', { name: 'Almacén' })).not.toBeInTheDocument();
  });

  it('sin almacén: explica qué hacer, sin pantalla ni menú de operación', async () => {
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null }));
    view();
    expect(await screen.findByRole('heading', { name: 'Sin almacén asignado' })).toBeInTheDocument();
    expect(screen.getByText(/que le asigne su proyecto y al Jefe de Logística que cree el almacén/i)).toBeInTheDocument();
    expect(screen.queryByText(/pantalla de/i)).not.toBeInTheDocument();
    expect(link('Inventario')).not.toBeInTheDocument();
  });

  it('quien administra almacenes llega a la administración aunque no tenga ninguno', async () => {
    useAuth.mockReturnValue({ ...useAuth(), userRoles: ['LOGISTICS_CHIEF'] });
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null, can_manage_warehouses: true }));
    view({ route: '/almacen/almacenes' });
    expect(await screen.findByText('Administración de almacenes')).toBeInTheDocument();
    expect(link('Almacenes')).toBeInTheDocument();
  });
});

describe('WarehouseShell — varios almacenes', () => {
  beforeEach(() => getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [CENTRAL, OBRA_A] })));

  it('cambia con el selector, lo anuncia y oculta lo que es solo del Central', async () => {
    const user = view();
    await screen.findByText('Pantalla de Almacén Central');
    expect(link('Importar Excel')).toBeInTheDocument();
    await user.click(selector());
    expect(screen.queryByRole('option', { name: 'Todos los almacenes' })).not.toBeInTheDocument();
    await user.keyboard('{Escape}');

    await choose(user, OBRA_A.name);
    expect(screen.getByText(`Pantalla de ${OBRA_A.name}`)).toBeInTheDocument();
    expect(screen.getByText(`Ahora está en ${OBRA_A.name}.`)).toHaveAttribute('aria-live', 'polite');
    ['RQ Pendientes', 'Transferencia interna', 'Importar Excel'].forEach((name) => expect(link(name)).not.toBeInTheDocument());
    expect(link('Inventario')).toBeInTheDocument();
  });

  it('Logística tiene «Todos los almacenes»', async () => {
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [CENTRAL, OBRA_A], can_view_all: true }));
    const user = view();
    await screen.findByText('Pantalla de Almacén Central');
    await choose(user, 'Todos los almacenes');
    expect(screen.getByText('Pantalla de Todos los almacenes')).toBeInTheDocument();
  });

  it('con datos escritos pide confirmación: «Seguir aquí» no cambia', async () => {
    const user = view({ dirty: true });
    await screen.findByText('Pantalla de Almacén Central');
    await choose(user, OBRA_A.name);
    const dialog = screen.getByRole('dialog', { name: '¿Cambiar de almacén?' });
    await user.click(within(dialog).getByRole('button', { name: 'Seguir aquí' }));
    expect(screen.getByText('Pantalla de Almacén Central')).toBeInTheDocument();
    expect(selector()).toHaveTextContent(CENTRAL.name);
    expect(selector()).toHaveFocus();
  });

  it('confirmar cambia de almacén', async () => {
    const user = view({ dirty: true });
    await screen.findByText('Pantalla de Almacén Central');
    await choose(user, OBRA_A.name);
    await user.click(screen.getByRole('button', { name: 'Cambiar y borrar' }));
    expect(screen.getByText(`Pantalla de ${OBRA_A.name}`)).toBeInTheDocument();
  });
});

describe('WarehouseShell — teclado y foco (accesibilidad)', () => {
  beforeEach(() => getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [CENTRAL, OBRA_A, OBRA_B] })));
  const activeOption = () => document.getElementById(selector().getAttribute('aria-activedescendant'));
  const ready = async () => {
    await screen.findByText('Pantalla de Almacén Central');
    selector().focus();
  };

  it('las flechas, Inicio y Fin solo recorren; Enter elige y el foco se queda en el selector', async () => {
    const user = view();
    await ready();
    expect(selector()).toHaveAttribute('aria-expanded', 'false');

    await user.keyboard('{ArrowDown}');
    expect(selector()).toHaveAttribute('aria-expanded', 'true');
    expect(activeOption()).toHaveTextContent(CENTRAL.name);
    await user.keyboard('{End}');
    expect(activeOption()).toHaveTextContent(OBRA_B.name);
    await user.keyboard('{ArrowDown}{Home}{ArrowUp}{ArrowDown}');
    expect(activeOption()).toHaveTextContent(OBRA_A.name);
    expect(screen.getByText('Pantalla de Almacén Central')).toBeInTheDocument();

    await user.keyboard('{Enter}');
    expect(screen.getByText(`Pantalla de ${OBRA_A.name}`)).toBeInTheDocument();
    expect(selector()).toHaveAttribute('aria-expanded', 'false');
    expect(selector()).toHaveTextContent(OBRA_A.name);
    expect(selector()).toHaveFocus();
    expect(screen.getByText(`Ahora está en ${OBRA_A.name}.`)).toHaveAttribute('role', 'status');
  });

  it.each([['{Escape}'], ['{Tab}']])('%s cierra sin cambiar de almacén', async (key) => {
    const user = view();
    await ready();
    await user.keyboard('{Enter}{ArrowDown}');
    await user.keyboard(key);
    expect(selector()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(screen.getByText('Pantalla de Almacén Central')).toBeInTheDocument();
  });

  it('Espacio abre y elige; la opción actual está marcada', async () => {
    const user = view();
    await ready();
    await user.keyboard(' ');
    expect(screen.getByRole('option', { name: CENTRAL.name })).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowDown} ');
    expect(screen.getByText(`Pantalla de ${OBRA_A.name}`)).toBeInTheDocument();
  });

  it('con datos escritos: foco en «Seguir aquí», Escape cancela y vuelve al selector', async () => {
    const user = view({ dirty: true });
    await ready();
    await user.keyboard('{ArrowDown}{ArrowDown}{Enter}');
    expect(screen.getByRole('button', { name: 'Seguir aquí' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(selector()).toHaveFocus();
    expect(screen.getByText('Pantalla de Almacén Central')).toBeInTheDocument();
  });

  it('«Cambiar a Almacén Central» lleva el foco al título de la pantalla nueva', async () => {
    localStorage.setItem(storageKey(5), String(OBRA_A.id));
    const user = view({ route: '/almacen/picking' });
    await user.click(await screen.findByRole('button', { name: `Cambiar a ${CENTRAL.name}` }));
    expect(screen.getByRole('heading', { name: 'Picking del Central' })).toHaveFocus();
  });

  it('sin almacén: «Volver a revisar» avisa si sigue igual', async () => {
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null }));
    const user = view();
    await user.click(await screen.findByRole('button', { name: 'Volver a revisar' }));
    expect(await screen.findByText('Todavía no tiene un almacén asignado.')).toBeInTheDocument();
    expect(getWarehouseScope).toHaveBeenCalledTimes(2);
  });
});

describe('WarehouseShell — almacenero de obra cuyo proyecto aún no tiene almacén (R-1)', () => {
  beforeEach(() => {
    useAuth.mockReturnValue({ ...useAuth(), userRoles: ['SITE_WAREHOUSE'], primaryRole: 'SITE_WAREHOUSE' });
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null }));
    getPendingRequests.mockResolvedValue({ data: { count: 1, results: [pendingRow({
      status: 'DISPATCHED_TO_SITE', can_act: true, can_deliver: false, act_roles: ['SITE_WAREHOUSE'],
    })] } });
    getPendingCount.mockResolvedValue({ data: { total: 1, by_status: [] } });
    getRequest.mockResolvedValue({ data: { id: 7, status: 'DISPATCHED_TO_SITE', flow: 'OPERATIONS', items: [] } });
    getAvailableActions.mockResolvedValue({ data: { available_actions: [{ action: 'WAREHOUSE_RECORDS_UPDATED' }] } });
    performAction.mockResolvedValue({ data: {} });
  });

  const viewPending = (route) => {
    render(
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter initialEntries={[route]}>
            <Routes>
              <Route path="/almacen" element={<WarehouseShell />}>
                <Route index element={<p>Tablero</p>} />
                <Route path="pendientes" element={<PendientesPage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>,
    );
    return userEvent.setup();
  };

  it('llega a RQ Pendientes y confirma la recepción en obra', async () => {
    const user = viewPending('/almacen/pendientes');
    await user.click(await screen.findByRole('button', { name: 'Gestionar RQ-2026-0007' }));
    expect(link('RQ Pendientes')).toBeInTheDocument();
    expect(link('Inventario')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /picking/i })).not.toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: /actualizar registros/i }));
    expect(performAction).toHaveBeenCalledWith(7, expect.objectContaining({
      action: 'WAREHOUSE_RECORDS_UPDATED', acting_role: 'SITE_WAREHOUSE',
    }));
  });

  it('el resto del módulo sigue diciendo «Sin almacén asignado»', async () => {
    viewPending('/almacen');
    expect(await screen.findByRole('heading', { name: 'Sin almacén asignado' })).toBeInTheDocument();
    expect(link('RQ Pendientes')).toBeInTheDocument();
  });
});
