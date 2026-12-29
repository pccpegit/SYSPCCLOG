import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { apiError, makePicking } from '../../test/pickingFixtures';
import { listResponse, makeTransfer } from '../../test/transferFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import { MANAGE_WAREHOUSE_ROLES } from '../../data/almacenRoles';
import AlmacenesPage from './AlmacenesPage';
import PickingPage from './PickingPage';
import TrasladoDetallePage from './TrasladoDetallePage';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-048 (QA) — doble envío, errores genéricos y el camino de consumo sin cambios.
const never = () => new Promise(() => {});
const DESTINATION = { id: OBRA_A.id, code: OBRA_A.code, name: OBRA_A.name, kind: 'PROJECT' };
const NAME = `Recibir aquí los despachos de requerimientos: ${OBRA_A.name}`;

beforeEach(() => {
  vi.resetAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'], currentUser: { id: 1 }, isSuperUser: false });
});

describe('interruptor', () => {
  const view = () => {
    api.getWarehouses.mockResolvedValue({ data: { count: 2, results: [
      { ...CENTRAL, items_with_stock: 1, receives_request_deliveries: false },
      { ...OBRA_A, items_with_stock: 0, receives_request_deliveries: false },
    ] } });
    renderWithProviders(<AlmacenesPage />, { warehouse: { canManage: true } });
    return userEvent.setup();
  };
  const confirm = async (user) => {
    await user.click(await screen.findByRole('switch', { name: NAME }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Encender' }));
  };

  it('la ruta es solo del Jefe de Logística', () => {
    expect(MANAGE_WAREHOUSE_ROLES).toEqual(['LOGISTICS_CHIEF']);
  });

  it('mientras guarda no envía un segundo cambio', async () => {
    api.updateWarehouse.mockImplementation(never);
    const user = view();
    await confirm(user);
    const toggle = screen.getByRole('switch', { name: NAME });
    expect(toggle).toHaveTextContent('Guardando…');
    expect(toggle).toHaveAttribute('aria-disabled', 'true');

    await user.click(toggle);
    const dialog = screen.queryByRole('dialog');
    if (dialog) await user.click(within(dialog).getByRole('button', { name: /encender|apagar/i }));

    expect(api.updateWarehouse).toHaveBeenCalledTimes(1);
  });

  it('ante un error del servidor lo dice y deja el interruptor apagado', async () => {
    api.updateWarehouse.mockRejectedValue(apiError(500, {}));
    const user = view();
    await confirm(user);
    expect(await screen.findByRole('alert')).toHaveTextContent(OBRA_A.name);
    const toggle = screen.getByRole('switch', { name: NAME });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).not.toHaveAttribute('aria-disabled');
  });
});

describe('entrega desde Picking', () => {
  const open = (data) => {
    api.getRqPicking.mockResolvedValue({ data });
    renderWithProviders(
      <Routes><Route path="/almacen/pendientes/:id/picking" element={<PickingPage />} /></Routes>,
      { route: '/almacen/pendientes/7/picking' },
    );
    return userEvent.setup();
  };
  const fill = async (user) => user.click(await screen.findByRole('button', { name: 'Completar con lo disponible' }));

  it('el doble clic en la confirmación registra una sola entrega', async () => {
    api.deliverRqItems.mockImplementation(never);
    const user = open(makePicking({ delivery_destination: { mode: 'TRANSFER', warehouse: DESTINATION } }));
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Registrar entrega' }));
    await user.dblClick(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar entrega' }));
    expect(api.deliverRqItems).toHaveBeenCalledTimes(1);
  });

  it('si el servidor no informa el destino, el cuerpo es el de siempre', async () => {
    api.deliverRqItems.mockImplementation(never);
    const user = open(makePicking());
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Registrar entrega' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.deliverRqItems).toHaveBeenCalledTimes(1);
    expect(api.deliverRqItems.mock.calls[0][1]).not.toHaveProperty('expected_destination_mode');
  });
});

describe('conciliar un traslado ligado dando de baja', () => {
  it('envía la baja y muestra lo que respondió el servidor sobre el requerimiento', async () => {
    useAuth.mockReturnValue({ userRoles: ['LOGISTICS_CHIEF'], currentUser: { id: 1 } });
    const short = makeTransfer({
      request: { id: 7, request_number: 'RQ-2026-0007' }, can_receive: false, can_resolve: true,
      status: 'RECEIVED_WITH_DIFFERENCE', status_display: 'Recibido con diferencia',
      difference: { has_difference: true, resolved: false, resolution: null },
    });
    api.getTransfers.mockResolvedValue(listResponse([short]));
    api.getTransfer.mockResolvedValue({ data: short });
    api.resolveTransferDifference.mockResolvedValue({ data: {
      ...short, can_resolve: false,
      difference: { has_difference: true, resolved: true, resolution: 'WRITE_OFF' },
      request_delivery_adjusted: false,
      request_delivery_message: 'La diferencia se dio de baja: el requerimiento sigue contando lo entregado.',
    } });
    renderWithProviders(
      <Routes><Route path="/almacen/traslados/:id" element={<TrasladoDetallePage />} /></Routes>,
      { route: '/almacen/traslados/12' },
    );
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Conciliar la diferencia' }));
    await user.click(screen.getByRole('radio', { name: 'Dar de baja' }));
    await user.type(screen.getByRole('textbox', { name: /nota/i }), 'Acta');
    await user.click(screen.getByRole('button', { name: /conciliar y dar de baja/i }));

    await waitFor(() => expect(api.resolveTransferDifference).toHaveBeenCalledWith(
      expect.anything(), { action: 'WRITE_OFF', note: 'Acta' },
    ));
    expect(await screen.findByText(/el requerimiento sigue contando lo entregado/)).toBeInTheDocument();
    expect(screen.queryByText(/ya no admite cambios/)).not.toBeInTheDocument();
  });
});
