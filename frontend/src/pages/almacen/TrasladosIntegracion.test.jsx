// SYSPCC-047 — los traslados en las pantallas que ya existían.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes, Link } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { SUMMARY, page } from '../../test/almacenFixtures';
import { OBRA_A } from '../../test/warehouseFixtures';
import { apiError } from '../../test/transferFixtures';
import AlmacenDashboardPage from './AlmacenDashboardPage';
import MovimientosPage from './MovimientosPage';
import KardexPage from './KardexPage';
import ResumenPage from './ResumenPage';
import VoucherPrint from './VoucherPrint';
import AlmacenesPage from './AlmacenesPage';
import EntradaPage from './EntradaPage';
import Header from '../../components/layout/Header';
import { ThemeProvider } from '../../context/ThemeContext';
import WarehouseSidebar from '../../components/layout/WarehouseSidebar';
import TransferSummaryProvider from '../../context/TransferSummaryProvider';
import { TransferSummaryContext, useTransferSummary } from '../../context/transferSummary';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';
import * as core from '../../api/core';
import { describeWarehouseError } from '../../utils/warehouseErrors';

vi.mock('../../api/almacen');
vi.mock('../../api/core');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const movement = (id, type, kind, label) => ({
  id,
  movement_number: `MOV-${id}`,
  movement_type: type,
  quantity: '3.000',
  delta: type === 'EXIT' ? -3 : 3,
  balance_after: 7,
  inventory_code: 'EPP-001',
  inventory_description: 'Casco blanco',
  movement_date: '2026-12-29',
  transfer: {
    id: 12, transfer_number: 'TR-2026-000012', kind, label, warehouse: { id: 2, name: 'Almacén de Obra – Alfa' },
  },
});
const MOVEMENTS = [
  movement(1, 'EXIT', 'SENT', 'Traslado enviado'),
  movement(2, 'ENTRY', 'RECEIVED', 'Traslado recibido'),
  movement(3, 'ENTRY', 'RETURNED', 'Devolución de traslado'),
];

const expectTransferLabels = async () => {
  expect(await screen.findByText('Traslado enviado')).toBeInTheDocument();
  expect(screen.getByText('Traslado recibido')).toBeInTheDocument();
  expect(screen.getByText('Devolución de traslado')).toBeInTheDocument();
  expect(screen.getByText('Hacia: Almacén de Obra – Alfa')).toBeInTheDocument();
  expect(screen.getByText('Vuelve al origen. No llegó a: Almacén de Obra – Alfa')).toBeInTheDocument();
  expect(screen.getByText('Desde: Almacén de Obra – Alfa')).toBeInTheDocument();
  screen.getAllByRole('link', { name: 'TR-2026-000012' })
    .forEach((link) => expect(link).toHaveAttribute('href', '/almacen/traslados/12'));
};

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'], currentUser: { id: 1, roles: [] } });
  api.getSummary.mockResolvedValue({ data: SUMMARY });
  api.getAlerts.mockResolvedValue({ data: [] });
  api.getMovementSummary.mockResolvedValue(page([], { meta: { totals: { closing: 0 } } }));
  api.getMovements.mockResolvedValue({ data: { count: 0, results: [] } });
  api.getCategories.mockResolvedValue({ data: [] });
  core.getProjects.mockResolvedValue({ data: { results: [] } });
});

describe('rótulos de traslado', () => {
  it('en Movimientos', async () => {
    api.getMovements.mockResolvedValue({ data: { count: 3, results: MOVEMENTS } });
    renderWithProviders(<MovimientosPage />);
    await expectTransferLabels();
  });

  it('en el Kardex', async () => {
    api.getKardex.mockResolvedValue({
      data: {
        item: { id: 31, product_code: 'EPP-001', description: 'Casco blanco', unit: 'UND', stocks: [] },
        movements: MOVEMENTS, opening_stock: 4, closing_stock: 7,
      },
    });
    renderWithProviders(
      <Routes><Route path="/almacen/inventario/:id" element={<KardexPage />} /></Routes>,
      { route: '/almacen/inventario/31' },
    );
    await expectTransferLabels();
  });

  it('el Resumen decide las columnas de traslado con los totales, no con la página', async () => {
    api.getMovementSummary.mockResolvedValue(page([{
      inventory_id: 31, product_code: 'EPP-001', description: 'Casco', unit: 'UND',
      initial_stock: 10, entries: 0, exits: 3, closing_stock: 7,
      transfers_sent: 0, transfers_received: 0, transfers_returned: 0,
    }], { meta: { totals: { initial: 10, entries: 0, exits: 3, closing: 7, transfers_sent: 3 } } }));
    renderWithProviders(<ResumenPage />);
    expect(await screen.findByRole('columnheader', { name: 'Traslado enviado' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Traslado recibido' })).not.toBeInTheDocument();
    expect(screen.getByText(/no es compra ni consumo/i)).toBeInTheDocument();
  });

  it('el vale de un egreso hacia un almacén se titula «Guía de traslado»', async () => {
    api.getVoucher.mockResolvedValue({ data: { id: 1, destination_type: 'WAREHOUSE', destination_detail: 'Obra Alfa', items: [] } });
    renderWithProviders(
      <Routes><Route path="/v/:id" element={<VoucherPrint />} /></Routes>,
      { route: '/v/1' },
    );
    expect(await screen.findByText('Guía de traslado')).toBeInTheDocument();
    expect(screen.queryByText('Vale de Egreso')).not.toBeInTheDocument();
  });
});

describe('contadores', () => {
  it('el Dashboard enlaza los traslados por recibir y en tránsito del almacén activo', async () => {
    api.getSummary.mockResolvedValue({ data: { ...SUMMARY, incoming_in_transit_units: 12, outgoing_in_transit_units: 4 } });
    api.getTransferSummary.mockResolvedValue({ data: { incoming_in_transit: 2, outgoing_in_transit: 1, pending_resolution: 0 } });
    renderWithProviders(<AlmacenDashboardPage />, { warehouse: { active: OBRA_A } });
    const incoming = await screen.findByRole('link', { name: /2.*traslados por recibir.*12 unidades en tránsito/i });
    expect(incoming).toHaveAttribute('href', '/almacen/traslados?tab=por-recibir');
    expect(screen.getByRole('link', { name: /1.*traslados enviados en tránsito.*4 unidades/i }))
      .toHaveAttribute('href', '/almacen/traslados?tab=enviados');
    expect(api.getTransferSummary).toHaveBeenCalledWith(OBRA_A.id);
  });

  it('si el conteo falla, el Dashboard sigue y muestra un guion', async () => {
    api.getTransferSummary.mockRejectedValue(apiError(500, 'X', 'x'));
    renderWithProviders(<AlmacenDashboardPage />);
    expect(await screen.findByRole('link', { name: /—\s*traslados por recibir/i })).toBeInTheDocument();
  });

  const sidebar = (summary) => renderWithProviders(
    <TransferSummaryContext.Provider value={{ summary, refresh: vi.fn() }}>
      <WarehouseSidebar isOpen onClose={vi.fn()} />
    </TransferSummaryContext.Provider>,
  );

  it.each(['CENTRAL_WAREHOUSE', 'SITE_WAREHOUSE', 'LOGISTICS_COORDINATOR', 'LOGISTICS_SUPERVISOR', 'LOGISTICS_CHIEF'])(
    '%s tiene «Traslados» en el menú',
    (role) => {
      useAuth.mockReturnValue({ userRoles: [role] });
      sidebar(null);
      expect(screen.getByRole('link', { name: 'Traslados' })).toHaveAttribute('href', '/almacen/traslados');
    },
  );

  it('la insignia cuenta los por recibir y lleva a esa pestaña', () => {
    sidebar({ incoming_in_transit: 3 });
    expect(screen.getByRole('link', { name: /traslados.*3 por recibir/i }))
      .toHaveAttribute('href', '/almacen/traslados?tab=por-recibir');
  });

  it('el proveedor cuenta el almacén activo y vuelve a contar al navegar y al pedirlo', async () => {
    api.getTransferSummary.mockResolvedValue({ data: { incoming_in_transit: 1 } });
    function Probe() {
      const { summary, refresh } = useTransferSummary();
      return (
        <>
          <p>Por recibir: {summary?.incoming_in_transit ?? '-'}</p>
          <button type="button" onClick={refresh}>Recontar</button>
          <Link to="/otra">Otra</Link>
        </>
      );
    }
    renderWithProviders(<TransferSummaryProvider><Probe /></TransferSummaryProvider>);
    expect(await screen.findByText('Por recibir: 1')).toBeInTheDocument();
    expect(api.getTransferSummary).toHaveBeenLastCalledWith(1);
    const user = userEvent.setup();
    await user.click(screen.getByRole('link', { name: 'Otra' }));
    await waitFor(() => expect(api.getTransferSummary).toHaveBeenCalledTimes(2));
    await user.click(screen.getByRole('button', { name: 'Recontar' }));
    await waitFor(() => expect(api.getTransferSummary).toHaveBeenCalledTimes(3));
  });
});

describe('Almacenes', () => {
  it('explica que no se desactiva con traslados en tránsito', async () => {
    useAuth.mockReturnValue({ userRoles: ['LOGISTICS_CHIEF'] });
    api.getWarehouses.mockResolvedValue({
      data: { count: 1, results: [{ ...OBRA_A, items_with_stock: 0 }] },
    });
    api.updateWarehouse.mockRejectedValue(apiError(409, 'WAREHOUSE_HAS_OPEN_TRANSFERS', ''));
    renderWithProviders(<AlmacenesPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: `Desactivar ${OBRA_A.name}` }));
    await user.click(screen.getByRole('button', { name: 'Desactivar' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/traslados en tránsito/);
  });
});

describe('Movimientos: píldora «Traslados»', () => {
  it('pide transfers=true, también al exportar, y no un tipo de movimiento', async () => {
    api.exportMovements.mockReturnValue(new Promise(() => {}));
    renderWithProviders(<MovimientosPage />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Traslados' }));
    await waitFor(() => expect(api.getMovements.mock.lastCall[0].transfers).toBe('true'));
    expect(api.getMovements.mock.lastCall[0]).not.toHaveProperty('movement_type');
    await screen.findByText('Sin resultados para los filtros aplicados.');
    await user.click(screen.getByRole('button', { name: 'Exportar' }));
    expect(api.exportMovements).toHaveBeenCalledWith({ transfers: 'true' }, 1);
  });
});

describe('Ingreso y los traslados', () => {
  const entry = (warehouse, incoming = 0) => {
    api.getInventory.mockResolvedValue({ data: [] });
    renderWithProviders(
      <TransferSummaryContext.Provider value={{ summary: { incoming_in_transit: incoming }, refresh: vi.fn() }}>
        <EntradaPage />
      </TransferSummaryContext.Provider>,
      { warehouse },
    );
  };
  const origins = () => Array.from(screen.getByLabelText(/^origen/i).options).map((o) => o.textContent);

  it('en el Central ofrece la transferencia entre pisos y explica dónde se recibe lo de otro almacén', () => {
    entry();
    expect(origins()).toContain('Transferencia interna (entre pisos)');
    expect(screen.getByLabelText(/^origen/i)).toHaveAccessibleDescription(/traslados → por recibir/i);
    expect(screen.queryByText(/por recibir en este almacén/i)).not.toBeInTheDocument();
  });

  it('en un almacén de obra no la ofrece', () => {
    entry({ active: OBRA_A });
    expect(origins()).not.toContain('Transferencia interna (entre pisos)');
  });

  it('con traslados por recibir avisa cuántos y enlaza', () => {
    entry({ active: OBRA_A }, 2);
    expect(screen.getByText(/hay 2 traslados por recibir/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Ver por recibir' })).toHaveAttribute('href', '/almacen/traslados?tab=por-recibir');
  });
});

describe('botón del menú', () => {
  it('avisa en su nombre y con una cifra cuando hay algo por recibir', () => {
    useAuth.mockReturnValue({ currentUser: { full_name: 'Ana Ruiz' }, userRoles: [], logout: vi.fn() });
    renderWithProviders(<ThemeProvider><Header onMenuClick={vi.fn()} menuCount={2} menuNotice="2 traslados por recibir" /></ThemeProvider>);
    expect(screen.getByRole('button', { name: 'Abrir menú: 2 traslados por recibir' })).toHaveTextContent('2');
  });

  it('sin nada pendiente solo abre el menú', () => {
    useAuth.mockReturnValue({ currentUser: { full_name: 'Ana Ruiz' }, userRoles: [], logout: vi.fn() });
    renderWithProviders(<ThemeProvider><Header onMenuClick={vi.fn()} /></ThemeProvider>);
    expect(screen.getByRole('button', { name: 'Abrir menú' })).toHaveTextContent('');
  });
});

describe('vale de un traslado', () => {
  it('pide las tres firmas de la guía', async () => {
    api.getVoucher.mockResolvedValue({ data: { id: 1, destination_type: 'WAREHOUSE', items: [] } });
    renderWithProviders(<Routes><Route path="/v/:id" element={<VoucherPrint />} /></Routes>, { route: '/v/1' });
    expect(await screen.findByText('Entregado por')).toBeInTheDocument();
    expect(screen.getByText('Transportado por')).toBeInTheDocument();
    expect(screen.getByText('Recibido por')).toBeInTheDocument();
    expect(screen.queryByText('Autorizó')).not.toBeInTheDocument();
  });
});

describe('unidades por conciliar y procedencia rechazada', () => {
  const dashboard = async (role, units) => {
    useAuth.mockReturnValue({ userRoles: [role], currentUser: { id: 1, roles: [] } });
    api.getSummary.mockResolvedValue({ data: { ...SUMMARY, pending_resolution_units: units } });
    renderWithProviders(<AlmacenDashboardPage />);
    // Los indicadores pintan su etiqueta solo cuando los datos ya llegaron.
    await screen.findByText('Traslados por recibir');
  };

  it('enlaza las diferencias a quien puede conciliar', async () => {
    await dashboard('LOGISTICS_CHIEF', 4);
    expect(screen.getByText(/4 unidades con diferencia por conciliar/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Ver diferencias por conciliar' }))
      .toHaveAttribute('href', '/almacen/traslados?tab=diferencias');
  });

  it('a los demás solo les informa, y con cero no muestra nada', async () => {
    await dashboard('CENTRAL_WAREHOUSE', 1);
    expect(screen.getByText(/1 unidad con diferencia por conciliar/i)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Ver diferencias por conciliar' })).not.toBeInTheDocument();
  });

  it('con cero unidades no muestra el aviso', async () => {
    await dashboard('LOGISTICS_CHIEF', 0);
    expect(screen.queryByText(/con diferencia por conciliar/i)).not.toBeInTheDocument();
  });

  it('USE_TRANSFER_ENDPOINT se explica', () => {
    expect(describeWarehouseError({ response: { data: { code: 'USE_TRANSFER_ENDPOINT' } } }, 'x')).toMatch(/«Traslados»/);
    expect(describeWarehouseError({ response: { data: { code: 'USE_TRANSFER_ENDPOINT', detail: 'Recíbalo en Traslados.' } } }, 'x'))
      .toBe('Recíbalo en Traslados.');
  });
});

describe('traslados de hoy en el Dashboard', () => {
  const dashboard = async (extra) => {
    api.getSummary.mockResolvedValue({ data: { ...SUMMARY, ...extra } });
    renderWithProviders(<AlmacenDashboardPage />);
    await screen.findByText('Traslados por recibir');
  };

  it('van aparte de los ingresos y egresos de hoy', async () => {
    await dashboard({ today_transfer_entries: 1, today_transfer_exits: 3 });
    expect(screen.getByText('Movimientos de traslado hoy: 1 recibido, 3 enviados')).toBeInTheDocument();
    expect(screen.getByText('Ingresos hoy').previousElementSibling).toHaveTextContent('2');
    expect(screen.getByText('Egresos hoy').previousElementSibling).toHaveTextContent('5');
  });

  it('sin traslados hoy no muestra la línea', async () => {
    await dashboard({ today_transfer_entries: 0, today_transfer_exits: 0 });
    expect(screen.queryByText(/traslados hoy/i)).not.toBeInTheDocument();
  });
});
