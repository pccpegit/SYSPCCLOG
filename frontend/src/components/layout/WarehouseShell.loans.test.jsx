import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import WarehouseShell from './WarehouseShell';
import PrestamosPage from '../../pages/almacen/PrestamosPage';
import { ToastProvider } from '../../context/ToastContext';
import { ThemeProvider } from '../../context/ThemeContext';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';
import { CENTRAL, OBRA_A, scopeResponse } from '../../test/warehouseFixtures';
import { listResponse, makeLoan } from '../../test/loanFixtures';
import { deferred, filledForm, mockApi, openLend, quantityInput } from '../../test/prestamosView';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-051 (QA) — cambiar de almacén con cosas preparadas, con el shell de verdad.
function view() {
  render(
    <ThemeProvider>
      <ToastProvider>
        <MemoryRouter initialEntries={['/almacen/prestamos']}>
          <Routes>
            <Route path="/almacen" element={<WarehouseShell />}>
              <Route path="prestamos" element={<PrestamosPage />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

const switcher = () => screen.getByRole('combobox', { name: 'Almacén' });
const toSite = async (user) => {
  await user.click(switcher());
  await user.click(screen.getByRole('option', { name: OBRA_A.name }));
};
const ready = () => screen.findByRole('rowheader', { name: 'TL-001' });

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  useAuth.mockReturnValue({
    isAuthenticated: true,
    isLoading: false,
    userRoles: ['CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE'],
    currentUser: { id: 5, full_name: 'Apellido Prueba', roles: [{ role: 'SITE_WAREHOUSE', project: 10 }] },
    primaryRole: 'CENTRAL_WAREHOUSE',
    logout: vi.fn(),
  });
  mockApi(api);
  api.getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [CENTRAL, OBRA_A] }));
});

describe('cambiar de almacén en «Préstamos»', () => {
  it.each([['abierto', false], ['cerrado, con lo escrito guardado', true]])(
    'formulario %s: pide confirmación y nada preparado pasa al otro almacén', async (_, close) => {
      const user = view();
      await ready();
      const form = await filledForm(user);
      if (close) await user.click(form.getByRole('button', { name: 'Cerrar' }));

      await toSite(user);
      const dialog = within(screen.getByRole('dialog', { name: '¿Cambiar de almacén?' }));
      await user.click(dialog.getByRole('button', { name: 'Seguir aquí' }));
      expect(quantityInput(await openLendIfClosed(user, close))).toHaveValue('2');

      await toSite(user);
      await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cambiar y borrar' }));
      await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(expect.anything(), OBRA_A.id));
      await ready();
      expect(screen.queryByRole('region', { name: 'Prestar' })).not.toBeInTheDocument();
      const fresh = await openLend(user);
      await waitFor(() => expect(api.getInventory).toHaveBeenLastCalledWith({ no_page: true }, OBRA_A.id));
      expect(quantityInput(fresh)).toHaveValue('');
      expect(fresh.getByRole('combobox', { name: /Trabajador/ })).toHaveValue('');
      expect(api.createToolLoans).not.toHaveBeenCalled();
    },
  );

  async function openLendIfClosed(user, closed) {
    if (closed) return openLend(user);
    return within(screen.getByRole('region', { name: 'Prestar' }));
  }

  it('una selección se descarta (sin confirmar) y no se devuelve en el otro almacén', async () => {
    const user = view();
    await ready();
    await user.click(screen.getByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await toSite(user);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await ready();
    expect(screen.getByRole('checkbox', { name: /Seleccionar TL-001/ })).not.toBeChecked();
    expect(screen.getByRole('button', { name: 'Devolver' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('la respuesta atrasada del almacén anterior no se pinta en el nuevo', async () => {
    const slow = deferred();
    api.getToolLoans.mockImplementation((_params, warehouse) => (warehouse === CENTRAL.id
      ? slow.promise
      : Promise.resolve(listResponse([makeLoan({ id: 200, inventory: { product_code: 'OB-001' } })]))));
    const user = view();
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalled());
    await toSite(user);
    await screen.findByRole('rowheader', { name: 'OB-001' });
    await act(async () => slow.resolve(listResponse([makeLoan()])));
    expect(screen.queryByRole('rowheader', { name: 'TL-001' })).not.toBeInTheDocument();
  });

  it('los contadores e insignia son del almacén elegido', async () => {
    api.getToolLoanSummary.mockImplementation(async (warehouse) => ({
      data: { open: 1, overdue: warehouse === OBRA_A.id ? 2 : 0, lent_today: 0 },
    }));
    const user = view();
    await ready();
    expect(screen.getByRole('link', { name: 'Préstamos' })).toBeInTheDocument();
    await toSite(user);
    await waitFor(() => expect(screen.getByRole('link', { name: /2 préstamos vencidos/ })).toBeInTheDocument());
  });

  it('un almacenero sin almacén ve «Sin almacén asignado» y no se pide nada de préstamos', async () => {
    api.getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null }));
    view();
    expect(await screen.findByText('Sin almacén asignado')).toBeInTheDocument();
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(api.getToolLoans).not.toHaveBeenCalled();
    expect(api.getToolLoanSummary).not.toHaveBeenCalled();
  });
});
