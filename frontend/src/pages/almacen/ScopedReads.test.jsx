import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { makeItem, page, SUMMARY } from '../../test/almacenFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import AlmacenDashboardPage from './AlmacenDashboardPage';
import InventarioPage from './InventarioPage';
import KardexPage from './KardexPage';
import MovimientosPage from './MovimientosPage';
import * as api from '../../api/almacen';
import { useAuth } from '../../context/useAuth';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-045 — las pantallas de consulta trabajan y rotulan sobre el almacén activo.

const ITEM = makeItem({
  id: 1, description: 'Casco blanco', total_stock: 40, scope_stock: '3', min_stock: 10,
  stocks: [{ id: 1, quantity: '3', warehouse: { id: OBRA_A.id, name: OBRA_A.name } }],
});
const MOVEMENT = {
  id: 9, movement_number: 'MOV-1', movement_type: 'ENTRY', inventory_code: 'X', inventory_description: 'Casco blanco',
  inventory_unit: 'EA', quantity: 2, movement_date: '2026-10-05', warehouse_code: 'OBRA-AA',
  warehouse: { id: OBRA_A.id, code: 'OBRA-AA', name: OBRA_A.name, kind: 'PROJECT' },
};
const OBRA = { active: OBRA_A };
const ALL = { active: null, isAll: true, warehouses: [CENTRAL, OBRA_A] };

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['LOGISTICS_CHIEF'] });
  api.getSummary.mockResolvedValue({ data: SUMMARY });
  api.getAlerts.mockResolvedValue({ data: [] });
  api.getMovementSummary.mockResolvedValue(page([], { meta: { totals: { closing: 3 } } }));
  api.getMovements.mockResolvedValue(page([MOVEMENT]));
  api.getCategories.mockResolvedValue({ data: [] });
  api.getInventory.mockResolvedValue(page([ITEM]));
  api.getKardex.mockResolvedValue({ data: { item: ITEM, movements: [], opening_stock: 0, closing_stock: 3 } });
});

describe('Dashboard', () => {
  it('en obra: datos de esa obra, sin alertas de mínimo ni accesos del Central', async () => {
    renderWithProviders(<AlmacenDashboardPage />, { warehouse: OBRA });
    await waitFor(() => expect(api.getSummary).toHaveBeenCalledWith(OBRA_A.id));
    expect(await screen.findByText(/las alertas de stock mínimo son solo del almacén central/i)).toBeInTheDocument();
    expect(screen.getByText(OBRA_A.name)).toBeInTheDocument();
    expect(api.getAlerts).not.toHaveBeenCalled();
    expect(screen.queryByRole('link', { name: /importar excel/i })).not.toBeInTheDocument();
    expect(screen.queryByText('Pendientes de ubicar')).not.toBeInTheDocument();
  });

  it('con «Todos» consulta sin almacén', async () => {
    renderWithProviders(<AlmacenDashboardPage />, { warehouse: ALL });
    await waitFor(() => expect(api.getSummary).toHaveBeenCalledWith(null));
    expect(screen.getByText('Todos los almacenes')).toBeInTheDocument();
  });
});

describe('Inventario en obra', () => {
  it('muestra el stock de la obra (no el total) y ni la asignación ni el mínimo del Central', async () => {
    renderWithProviders(<InventarioPage />, { warehouse: OBRA });
    const row = await screen.findByRole('row', { name: /casco blanco/i });
    expect(api.getInventory).toHaveBeenCalledWith(expect.any(Object), OBRA_A.id);
    expect(row).toHaveTextContent('3');
    expect(row).not.toHaveTextContent('40');
    expect(row).toHaveTextContent('Con stock');
    expect(screen.queryByRole('button', { name: /asignar ubicación/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Piso')).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /seleccionar/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /bajo mínimo/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /importar excel/i })).not.toBeInTheDocument();
  });

  it('ignora filtros de la URL que solo valen en el Central', async () => {
    renderWithProviders(<InventarioPage />, { warehouse: OBRA, route: '/almacen/inventario?estado=low&pendientes=1&piso=2' });
    await screen.findByRole('row', { name: /casco blanco/i });
    expect(api.getInventory.mock.calls[0][0]).toEqual({ page: 1, page_size: expect.any(Number) });
  });
});

describe('Kardex y Movimientos', () => {
  it('el kardex nombra el almacén de cada stock', async () => {
    renderWithProviders(
      <Routes><Route path="/i/:id" element={<KardexPage />} /></Routes>,
      { warehouse: OBRA, route: '/i/1' },
    );
    expect(await screen.findByText('Stock por almacén')).toBeInTheDocument();
    expect(api.getKardex).toHaveBeenCalledWith('1', {}, OBRA_A.id);
    expect(screen.getByRole('listitem')).toHaveTextContent(`${OBRA_A.name}: 3`);
  });

  it('con «Todos», Movimientos dice de qué almacén es cada uno', async () => {
    renderWithProviders(<MovimientosPage />, { warehouse: ALL });
    expect(await screen.findByRole('cell', { name: OBRA_A.name })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Almacén' })).toBeInTheDocument();
  });

  it('con un almacén activo no repite la columna y filtra por él', async () => {
    renderWithProviders(<MovimientosPage />, { warehouse: OBRA });
    await screen.findByRole('cell', { name: 'MOV-1' });
    expect(api.getMovements).toHaveBeenCalledWith(expect.any(Object), OBRA_A.id);
    expect(screen.queryByRole('columnheader', { name: 'Almacén' })).not.toBeInTheDocument();
  });
});

describe('Kardex — edición del catálogo', () => {
  const view = (canManageCatalog) => renderWithProviders(
    <Routes><Route path="/i/:id" element={<KardexPage />} /></Routes>,
    { warehouse: { active: OBRA_A, canManageCatalog }, route: '/i/1' },
  );

  it.each([[true, 1], [false, 0]])('can_manage_catalog=%s', async (allowed, buttons) => {
    view(allowed);
    await screen.findByText('Stock por almacén');
    expect(screen.queryAllByRole('button', { name: /editar ítem/i })).toHaveLength(buttons);
  });
});
