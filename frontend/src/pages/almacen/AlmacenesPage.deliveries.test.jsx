import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import AlmacenesPage from './AlmacenesPage';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';
import { CENTRAL, OBRA_A, OBRA_B } from '../../test/warehouseFixtures';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-048 — interruptor «Recibir aquí los despachos de requerimientos».
const rows = (on = false) => [
  { ...CENTRAL, items_with_stock: 1, receives_request_deliveries: false },
  { ...OBRA_A, items_with_stock: 0, receives_request_deliveries: on },
  { ...OBRA_B, items_with_stock: 0, is_active: false, receives_request_deliveries: false },
];
const list = (on) => ({ data: { count: 3, results: rows(on) } });
const NAME = `Recibir aquí los despachos de requerimientos: ${OBRA_A.name}`;
const toggle = () => screen.findByRole('switch', { name: NAME });

function view() {
  renderWithProviders(<AlmacenesPage />, { warehouse: { canManage: true } });
  return userEvent.setup();
}

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ isSuperUser: false });
  api.getWarehouses.mockResolvedValue(list(false));
  api.updateWarehouse.mockResolvedValue({ data: {} });
});

describe('interruptor de despachos de requerimientos', () => {
  it('solo está en los almacenes de obra, con el estado en texto', async () => {
    view();
    expect(await toggle()).toHaveAttribute('aria-checked', 'false');
    expect(await toggle()).toHaveTextContent('Apagado');
    expect(screen.getAllByRole('switch')).toHaveLength(2);
    expect(within(screen.getByRole('row', { name: /almacén central/i })).getByText('No aplica')).toBeInTheDocument();
    const inactive = screen.getByRole('switch', { name: new RegExp(OBRA_B.name) });
    expect(inactive).toHaveAccessibleDescription('No se aplica mientras el almacén esté desactivado.');
  });

  it('al encender pide confirmación, explica el cambio y guarda', async () => {
    const user = view();
    await user.click(await toggle());
    const dialog = screen.getByRole('dialog', { name: `¿Recibir en «${OBRA_A.name}» los despachos de requerimientos?` });
    expect(dialog).toHaveTextContent('viajarán como traslado');
    expect(dialog).toHaveTextContent('Traslados → Por recibir');
    expect(dialog).toHaveTextContent('stock del almacén de obra');
    expect(dialog).toHaveTextContent('registrará un egreso');
    expect(dialog).toHaveTextContent('requerimientos de Operaciones');
    expect(dialog).toHaveTextContent('el stock del Central baja como hoy');
    expect(dialog).toHaveTextContent('no se podrá anular');
    expect(dialog).toHaveTextContent('Lo ya entregado no cambia');
    expect(within(dialog).getByRole('button', { name: 'Cancelar' })).toHaveFocus();
    expect(api.updateWarehouse).not.toHaveBeenCalled();

    api.getWarehouses.mockResolvedValue(list(true));
    await user.click(within(dialog).getByRole('button', { name: 'Encender' }));
    await waitFor(() => expect(api.updateWarehouse).toHaveBeenCalledWith(OBRA_A.id, { receives_request_deliveries: true }));
    expect(await screen.findByText(`«${OBRA_A.name}» recibirá los despachos de requerimientos.`)).toBeInTheDocument();
    expect(await toggle()).toHaveAttribute('aria-checked', 'true');
    expect(await toggle()).toHaveFocus();
    await waitFor(() => expect(api.getWarehouses).toHaveBeenCalledTimes(2));
  });

  it('cancelar no guarda nada y devuelve el foco', async () => {
    const user = view();
    await user.click(await toggle());
    await user.click(screen.getByRole('button', { name: 'Cancelar' }));
    expect(api.updateWarehouse).not.toHaveBeenCalled();
    expect(await toggle()).toHaveFocus();
  });

  it('Escape cancela y devuelve el foco', async () => {
    const user = view();
    await user.click(await toggle());
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.updateWarehouse).not.toHaveBeenCalled();
    expect(await toggle()).toHaveFocus();
  });

  it('al apagar explica que vuelve el consumo directo', async () => {
    api.getWarehouses.mockResolvedValue(list(true));
    const user = view();
    await user.click(await toggle());
    const dialog = screen.getByRole('dialog', { name: `¿Dejar de recibir en «${OBRA_A.name}» los despachos de requerimientos?` });
    expect(dialog).toHaveTextContent('consumo directo');
    expect(dialog).toHaveTextContent('Los traslados ya creados no cambian');
    api.getWarehouses.mockResolvedValue(list(false));
    await user.click(within(dialog).getByRole('button', { name: 'Apagar' }));
    await waitFor(() => expect(api.updateWarehouse).toHaveBeenCalledWith(OBRA_A.id, { receives_request_deliveries: false }));
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'false'));
    await waitFor(() => expect(api.getWarehouses).toHaveBeenCalledTimes(2));
  });

  it('explica REQUEST_DELIVERIES_PROJECT_ONLY y deja el interruptor como estaba', async () => {
    api.updateWarehouse.mockRejectedValue({ response: { status: 400, data: { code: 'REQUEST_DELIVERIES_PROJECT_ONLY', detail: 'Solo un almacén de obra puede recibir los despachos.' } } });
    const user = view();
    await user.click(await toggle());
    await user.click(screen.getByRole('button', { name: 'Encender' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Solo un almacén de obra puede recibir los despachos.');
    expect(await toggle()).toHaveAttribute('aria-checked', 'false');
  });
});
