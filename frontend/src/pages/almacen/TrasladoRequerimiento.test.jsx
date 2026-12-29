import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { apiError, listResponse, makeTransfer } from '../../test/transferFixtures';
import TrasladoDetallePage from './TrasladoDetallePage';
import TransferList from '../../components/almacen/transfers/TransferList';
import TransferHistory from '../../components/almacen/transfers/TransferHistory';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-048 — traslados ligados a un requerimiento.
const REQUEST = { id: 7, request_number: 'RQ-2026-0007' };
const linked = makeTransfer({ request: REQUEST, can_receive: true });

const list = (receive) => renderWithProviders(
  <TransferList params={{}} warehouseId={2} caption="Traslados" emptyTitle="Vacío" receive={receive} />,
);
const detail = () => {
  renderWithProviders(
    <Routes><Route path="/almacen/traslados/:id" element={<TrasladoDetallePage />} /></Routes>,
    { route: '/almacen/traslados/12' },
  );
  return userEvent.setup();
};
const title = () => screen.findByRole('heading', { level: 1 });

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'], currentUser: { id: 1 } });
  api.getTransfers.mockResolvedValue(listResponse([linked]));
  api.getTransfer.mockResolvedValue({ data: linked });
});

describe('listas', () => {
  it('«Por recibir» destaca la entrega del requerimiento con su enlace', async () => {
    list(true);
    const link = await screen.findByRole('link', { name: 'RQ-2026-0007' });
    expect(link).toHaveAttribute('href', '/rq/requests/7');
    expect(link.parentElement).toHaveTextContent('Entrega del requerimiento RQ-2026-0007');
  });

  it('las demás listas muestran «Requerimiento RQ-…» y nada si no está ligado', async () => {
    api.getTransfers.mockResolvedValue(listResponse([linked, makeTransfer({ id: 13, transfer_number: 'TR-2026-000013', request: null })]));
    list(false);
    expect((await screen.findByRole('link', { name: 'RQ-2026-0007' })).parentElement).toHaveTextContent('Requerimiento RQ-2026-0007');
    expect(screen.getAllByText(/Requerimiento/)).toHaveLength(1);
  });

  it('el historial filtra por el requerimiento de la URL y permite quitar el filtro', async () => {
    renderWithProviders(<TransferHistory />, { route: '/almacen/traslados?tab=historial&request=7' });
    expect(screen.getByText('Se muestran solo los traslados de un requerimiento.')).toBeInTheDocument();
    await waitFor(() => expect(api.getTransfers).toHaveBeenCalledWith(expect.objectContaining({ request: '7' }), expect.anything()));
    await userEvent.setup().click(screen.getByRole('button', { name: 'Limpiar filtros' }));
    await waitFor(() => expect(api.getTransfers).toHaveBeenLastCalledWith(expect.not.objectContaining({ request: '7' }), expect.anything()));
    await screen.findByRole('link', { name: 'RQ-2026-0007' });
  });
});

describe('detalle', () => {
  it('muestra el requerimiento, oculta Anular aunque el servidor lo permitiera y lo explica', async () => {
    api.getTransfer.mockResolvedValue({ data: { ...linked, can_cancel: true } });
    detail();
    await title();
    expect(screen.getByRole('link', { name: 'RQ-2026-0007' })).toHaveAttribute('href', '/rq/requests/7');
    expect(screen.queryByRole('button', { name: 'Anular traslado' })).not.toBeInTheDocument();
    expect(screen.getByText(/es la entrega del requerimiento RQ-2026-0007 y no se anula desde Traslados/)).toBeInTheDocument();
  });

  it('recibido: no habla de anular', async () => {
    api.getTransfer.mockResolvedValue({ data: { ...linked, status: 'RECEIVED', status_display: 'Recibido', can_receive: false } });
    detail();
    await title();
    expect(screen.queryByText(/no se anula desde Traslados/)).not.toBeInTheDocument();
  });

  it('TRANSFER_LINKED_TO_REQUEST se explica y recarga el traslado', async () => {
    api.getTransfer.mockResolvedValueOnce({ data: makeTransfer({ can_cancel: true }) });
    api.cancelTransfer.mockRejectedValue(apiError(409, 'TRANSFER_LINKED_TO_REQUEST', 'Este traslado es la entrega de un requerimiento.'));
    const user = detail();
    await user.click(await screen.findByRole('button', { name: 'Anular traslado' }));
    await user.type(screen.getByRole('textbox', { name: /motivo/i }), 'No va');
    await user.click(screen.getAllByRole('button', { name: 'Anular traslado' }).at(-1));
    expect(await screen.findByRole('alert')).toHaveTextContent('Este traslado es la entrega de un requerimiento.');
    await screen.findByRole('link', { name: 'RQ-2026-0007' });
  });
});

describe('conciliar la diferencia de un traslado ligado', () => {
  const withDifference = {
    ...linked, can_receive: false, can_resolve: true,
    status: 'RECEIVED_WITH_DIFFERENCE', status_display: 'Recibido con diferencia',
    difference: { has_difference: true, resolved: false, resolution: null },
    items: linked.items.map((l) => ({ ...l, quantity_received: '0.000' })),
  };
  const resolved = (adjusted, message) => ({
    ...withDifference, can_resolve: false,
    difference: { has_difference: true, resolved: true, resolution: 'RETURN_TO_ORIGIN' },
    request_delivery_adjusted: adjusted, request_delivery_message: message,
  });

  async function resolve(answer) {
    api.getTransfer.mockResolvedValue({ data: withDifference });
    api.resolveTransferDifference.mockResolvedValue({ data: answer });
    const user = detail();
    await user.click(await screen.findByRole('button', { name: 'Conciliar la diferencia' }));
    const dialog = screen.getByRole('dialog');
    await user.click(screen.getByRole('radio', { name: 'Dar de baja' }));
    expect(dialog).toHaveTextContent('RQ-2026-0007 seguirá contando como entregado lo que faltó');
    await user.click(screen.getByRole('radio', { name: 'Devolver al origen' }));
    expect(dialog).toHaveTextContent('podrá volver a entregarse, siempre que el requerimiento todavía admita cambios');
    expect(dialog).toHaveTextContent('No se puede cambiar después');
    await user.type(screen.getByRole('textbox', { name: /nota/i }), 'Volvió');
    await user.click(screen.getByRole('button', { name: 'Conciliar y devolver' }));
  }

  it('avisa si el requerimiento ya no admitió el ajuste', async () => {
    await resolve(resolved(false, 'x'));
    expect(await screen.findByText(/ya no admite cambios en sus entregas y sigue mostrando la cantidad original/)).toBeInTheDocument();
  });

  it('con el ajuste hecho muestra el mensaje del servidor', async () => {
    await resolve(resolved(true, 'Lo faltante puede volver a entregarse.'));
    expect(await screen.findByText('Lo faltante puede volver a entregarse.')).toBeInTheDocument();
    expect(screen.queryByText(/cantidad original/)).not.toBeInTheDocument();
  });
});
