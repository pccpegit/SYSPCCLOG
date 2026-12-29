import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, within, waitFor, configure } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import LogisticsActionPage from './LogisticsActionPage';
import WarehouseActionPage from './WarehouseActionPage';
import { useAuth } from '../../context/useAuth';
import * as requestsApi from '../../api/requests';
import * as suppliersApi from '../../api/suppliers';

configure({ asyncUtilTimeout: 4000 });
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));
vi.mock('../../api/requests');
vi.mock('../../api/suppliers');

// SYSPCC-048 — despacho y recepción desde el módulo de requerimientos.
const STORE = 'Almacén de Obra – Alfa';
const TRANSFER = { mode: 'TRANSFER', warehouse: { name: STORE } };
const changed = { response: { status: 409, data: { code: 'DELIVERY_DESTINATION_CHANGED', detail: 'x', delivery_destination: TRANSFER } } };
const request = (status, extra = {}) => ({
  id: 42, rq_number: 'RQ-2026-0042', status, flow: 'OPERATIONS', description: 'Material',
  priority: 'NORMAL', project_code: 'AA', project_name: 'Alfa', requested_by_name: 'Op Erator',
  items: [{ id: 1, line_number: 1, description: 'Casco', quantity: '2.000', unit: 'UND' }],
  delivery_destination: { mode: 'CONSUMPTION' }, site_transfers: [], ...extra,
});

function open(Page, detail) {
  requestsApi.getRequest.mockResolvedValue({ data: detail });
  renderWithProviders(
    <Routes><Route path="/rq/x/:id" element={<Page />} /></Routes>,
    { route: '/rq/x/42' },
  );
  return userEvent.setup();
}

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ primaryRole: 'LOGISTICS_COORDINATOR' });
  requestsApi.getApprovals.mockResolvedValue({ data: { results: [] } });
  requestsApi.getStockAvailability.mockResolvedValue({ data: { items: [] } });
  suppliersApi.getQuotations.mockResolvedValue({ data: { results: [] } });
});

describe('LogisticsActionPage', () => {
  const dispatch = async (user) => {
    await user.click(await screen.findByRole('button', { name: 'Despachar al almacén de obra' }));
    return screen.getByRole('dialog');
  };

  it('avisa en la pantalla y en la confirmación, y envía el modo visto', async () => {
    requestsApi.performAction.mockReturnValue(new Promise(() => {}));
    const user = open(LogisticsActionPage, request('QUALITY_APPROVED', { delivery_destination: TRANSFER }));
    expect(await screen.findByRole('status')).toHaveTextContent(`hacia el almacén «${STORE}»`);
    const dialog = await dispatch(user);
    expect(dialog).toHaveTextContent(`hacia el almacén «${STORE}»`);
    await user.click(within(dialog).getByRole('button', { name: 'Sí, Despachar a Obra' }));
    expect(requestsApi.performAction).toHaveBeenCalledWith(42, expect.objectContaining({ expected_destination_mode: 'TRANSFER' }));
  });

  it('si el modo cambió, lo explica, muestra el aviso nuevo y pide confirmar otra vez', async () => {
    requestsApi.performAction.mockRejectedValue(changed);
    const user = open(LogisticsActionPage, request('QUALITY_APPROVED'));
    const dialog = await dispatch(user);
    expect(dialog).not.toHaveTextContent(/traslado/i);
    await user.click(within(dialog).getByRole('button', { name: 'Sí, Despachar a Obra' }));
    expect(await screen.findAllByText(/No se registró nada. Ahora esta entrega viajará como traslado/)).not.toHaveLength(0);
    expect(await dispatch(user)).toHaveTextContent(`hacia el almacén «${STORE}»`);
  });

  it('en la revisión de stock de Administración la columna del stock de obra dice «No aplica»', async () => {
    requestsApi.getStockAvailability.mockResolvedValue({ data: { items: [{
      item_id: 1, line_number: 1, unit: 'UND', requested: '2.000', link_status: 'UNLINKED', coverage: null, project_warehouse_stock: null,
    }] } });
    open(LogisticsActionPage, request('VALIDATED', { flow: 'ADMINISTRATIVE' }));
    expect(await screen.findByRole('cell', { name: 'No aplica' })).toBeInTheDocument();
  });
});

describe('WarehouseActionPage', () => {
  async function dispatch(user) {
    await user.type(await screen.findByPlaceholderText('Ej. GD-2024-00456'), 'GD-1');
    await user.click(screen.getByRole('button', { name: 'Despachar al almacén de obra' }));
    return screen.getByRole('dialog');
  }

  it('avisa antes de despachar y, si el modo cambió, lo explica y actualiza el aviso', async () => {
    requestsApi.performAction.mockRejectedValue(changed);
    const user = open(WarehouseActionPage, request('QUALITY_APPROVED'));
    expect(await screen.findByRole('heading', { name: /Gestión de Almacén/ })).toBeInTheDocument();
    const dialog = await dispatch(user);
    expect(dialog).toHaveTextContent('Se registrará la guía de despacho');
    await user.click(within(dialog).getByRole('button', { name: 'Sí, Despachar' }));
    expect(requestsApi.performAction).toHaveBeenCalledWith(42, expect.objectContaining({ expected_destination_mode: 'CONSUMPTION' }));
    expect(await screen.findByRole('status')).toHaveTextContent(`hacia el almacén «${STORE}»`);
    expect(screen.getAllByText(/No se registró nada/)).not.toHaveLength(0);
  });

  it('en obra avisa que confirmar no ingresa stock y enlaza el traslado pendiente', async () => {
    open(WarehouseActionPage, request('DISPATCHED_TO_SITE', {
      site_transfers: [{ id: 55, transfer_number: 'TR-2026-000055', status: 'IN_TRANSIT' }],
    }));
    const warning = await screen.findByRole('status');
    await waitFor(() => expect(warning).toHaveTextContent('no ingresa el material al stock'));
    expect(screen.getByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
  });
});
