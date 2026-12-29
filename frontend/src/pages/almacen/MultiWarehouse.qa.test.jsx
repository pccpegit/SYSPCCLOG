// SYSPCC-045 · QA — huecos de las pantallas de /almacen: «Todos los almacenes» en pantallas de
// registro, Resumen en obra, errores de descargas (Blob), códigos del contrato y catálogo sin permiso.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import { page, summaryRow } from '../../test/almacenFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import ResumenPage from './ResumenPage';
import SalidaPage from './SalidaPage';
import TransferenciaPage from './TransferenciaPage';
import ItemFormModal from '../../components/almacen/ItemFormModal';
import * as api from '../../api/almacen';
import * as core from '../../api/core';
import { useAuth } from '../../context/useAuth';
import { describeWarehouseError } from '../../utils/warehouseErrors';

vi.mock('../../api/almacen');
vi.mock('../../api/core');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'], currentUser: { id: 1, roles: [] } });
  api.getInventory.mockResolvedValue({ data: [] });
  api.getMovementSummary.mockResolvedValue(page([summaryRow()], {
    meta: { totals: { initial: 0, entries: 0, exits: 0, closing: 0 }, undated_movements: 0 },
  }));
  api.getCategories.mockResolvedValue({ data: [] });
  api.getLocationLayout.mockResolvedValue({ data: { pavilions: [] } });
  core.getProjects.mockResolvedValue({ data: { results: [] } });
});

describe('«Todos los almacenes» no permite registrar', () => {
  const ALL = { active: null, isAll: true, warehouses: [CENTRAL, OBRA_A] };

  it.each([['Salida', SalidaPage], ['Cambio de piso', TransferenciaPage]])('%s pide elegir un almacén', async (_name, Page) => {
    const setActive = vi.fn();
    renderWithProviders(<Page />, { warehouse: { ...ALL, setActive } });
    expect(screen.getByRole('heading', { name: 'Elija un almacén' })).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: OBRA_A.name }));
    expect(setActive).toHaveBeenCalledWith(OBRA_A.id);
    expect(api.getInventory).not.toHaveBeenCalled();
  });
});

describe('Resumen en un almacén de obra', () => {
  const view = (extra) => renderWithProviders(<ResumenPage />, { warehouse: { active: OBRA_A, ...extra } });

  it('consulta y exporta esa obra, sin la ubicación del Central', async () => {
    api.exportMovementSummary.mockReturnValue(new Promise(() => {}));
    view();
    await screen.findByRole('table');
    expect(api.getMovementSummary.mock.lastCall[1]).toBe(OBRA_A.id);
    // SYSPCC-046: la columna es la de la obra (`scope_location`), nunca `location` del Central.
    expect(screen.getByRole('columnheader', { name: 'Ubicación' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Sin ubicación' })).toBeInTheDocument();
    expect(screen.queryByText('PISO 2')).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: /exportar a excel/i }));
    expect(api.exportMovementSummary.mock.lastCall[1]).toBe(OBRA_A.id);
  });

  it('el error de la descarga llega como Blob: se explica en español y recarga el alcance', async () => {
    const reload = vi.fn();
    const data = new Blob([JSON.stringify({ code: 'WAREHOUSE_NOT_FOUND', detail: 'El almacén indicado no existe.' })], { type: 'application/json' });
    api.exportMovementSummary.mockRejectedValue({ response: { status: 404, data } });
    view({ reload });
    await screen.findByRole('table');
    await userEvent.setup().click(screen.getByRole('button', { name: /exportar a excel/i }));
    expect(await screen.findByText('El almacén indicado no existe.')).toBeInTheDocument();
    expect(reload).toHaveBeenCalled();
  });
});

describe('códigos de error del contrato', () => {
  // Los `code` que puede responder el backend (access.py, warehouses.py, permissions.py).
  it.each([
    'WAREHOUSE_FORBIDDEN', 'WAREHOUSE_NOT_FOUND', 'WAREHOUSE_REQUIRED', 'WAREHOUSE_INACTIVE',
    'FLOOR_TRANSFER_CENTRAL_ONLY', 'CENTRAL_ONLY', 'CATALOG_FORBIDDEN', 'WAREHOUSE_PROJECT_EXISTS',
    'WAREHOUSE_HAS_STOCK', 'WAREHOUSE_PROTECTED',
  ])('%s tiene un mensaje propio en español, nunca el código', (code) => {
    const message = describeWarehouseError({ response: { data: { code } } }, 'genérico');
    expect(message).not.toBe('genérico');
    expect(message).not.toContain(code);
    expect(message).toMatch(/almac|Central|catálogo/i);
  });
});

describe('Alta de ítem sin permiso sobre el catálogo', () => {
  // El servidor rechaza `min_stock` > 0 de quien no opera el Central (403 CATALOG_FORBIDDEN):
  // la pantalla no debe ofrecer el campo ni enviarlo.
  it('no ofrece «Stock mínimo»', () => {
    renderWithProviders(
      <ItemFormModal canAssignLocation={false} onClose={vi.fn()} onSaved={vi.fn()} />,
      { warehouse: { active: OBRA_A, canManageCatalog: false } },
    );
    expect(screen.queryByLabelText(/stock mínimo/i)).not.toBeInTheDocument();
  });
});
