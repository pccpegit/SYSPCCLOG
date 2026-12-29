import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { makeItem } from '../../test/almacenFixtures';
import { apiError, deliverablePage, deliverableRow, makePicking } from '../../test/pickingFixtures';
import { OBRA_A } from '../../test/warehouseFixtures';
import PickingPage from './PickingPage';
import SalidaPage from './SalidaPage';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-048 — la entrega de un RQ cuando la obra recibe por traslado.
const DESTINATION = { id: OBRA_A.id, code: OBRA_A.code, name: OBRA_A.name, kind: 'PROJECT' };
const NOTICE = `Esta entrega viajará como traslado hacia el almacén «${OBRA_A.name}». El almacenero de obra deberá confirmar la recepción.`;
const byTransfer = () => makePicking({ delivery_destination: { mode: 'TRANSFER', warehouse: DESTINATION } });
const consumption = () => makePicking({ delivery_destination: { mode: 'CONSUMPTION' } });
const DELIVERY = {
  id: 3, dispatch_number: 'DSP-0003', dispatch_guide_number: 'GR-2026-000042', movement_group_id: 43, first_movement_id: 430,
};
const TRANSFER = {
  id: 55, transfer_number: 'TR-2026-000055', status: 'IN_TRANSIT', status_display: 'En tránsito', destination: DESTINATION,
};
const notice = () => screen.queryByText((_, el) => el.getAttribute('role') === 'status' && el.textContent === NOTICE);

const picking = () => {
  renderWithProviders(
    <Routes><Route path="/almacen/pendientes/:id/picking" element={<PickingPage />} /></Routes>,
    { route: '/almacen/pendientes/7/picking' },
  );
  return userEvent.setup();
};

async function fillAndSubmit(user) {
  await user.click(await screen.findByRole('button', { name: 'Completar con lo disponible' }));
  await user.click(screen.getByRole('button', { name: 'Registrar entrega' }));
}

beforeEach(() => {
  vi.resetAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'] });
  api.getRqPicking.mockResolvedValue({ data: byTransfer() });
  api.deliverRqItems.mockResolvedValue({ data: { delivery: DELIVERY, picking: byTransfer(), transfer: TRANSFER } });
});

describe('Picking — entrega por traslado', () => {
  it('avisa antes, confirma con el mismo dato y muestra el traslado creado', async () => {
    const user = picking();
    await screen.findByRole('button', { name: 'Registrar entrega' });
    expect(notice()).toBeInTheDocument();

    await fillAndSubmit(user);
    const dialog = screen.getByRole('dialog', { name: '¿Registrar la entrega?' });
    expect(dialog).toHaveTextContent(`viajará como traslado hacia el almacén «${OBRA_A.name}»`);
    expect(dialog).toHaveTextContent('deberá confirmar la recepción');
    expect(api.deliverRqItems).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: 'Registrar entrega' }));
    expect(api.deliverRqItems).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    // El foco queda en el resultado, que contiene el número y el enlace.
    expect(document.activeElement).toContainElement(screen.getByRole('link', { name: 'TR-2026-000055' }));
  });

  it('la confirmación advierte que lo recibido en obra ya no se anula y el botón lleva el aviso', async () => {
    const user = picking();
    const submit = await screen.findByRole('button', { name: 'Registrar entrega' });
    expect(submit).toHaveAccessibleDescription(/viajará como traslado.*deberá confirmar la recepción/);
    await fillAndSubmit(user);
    expect(screen.getByRole('dialog')).toHaveTextContent('ya no se podrá anular');
  });

  it('cancelar la confirmación no entrega y conserva las cantidades', async () => {
    const user = picking();
    await fillAndSubmit(user);
    await user.click(screen.getByRole('button', { name: 'Cancelar' }));
    expect(api.deliverRqItems).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: 'Cantidad a entregar de la línea 1' })).not.toHaveValue('');
  });

  it('en consumo directo no hay avisos ni confirmación', async () => {
    api.getRqPicking.mockResolvedValue({ data: consumption() });
    api.deliverRqItems.mockResolvedValue({ data: { delivery: DELIVERY, picking: consumption(), transfer: null } });
    const user = picking();
    await fillAndSubmit(user);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.deliverRqItems).toHaveBeenCalledTimes(1);
    expect(await screen.findAllByText(/Entrega DSP-0003 registrada/)).not.toHaveLength(0);
    expect(screen.queryByText(/traslado/i)).not.toBeInTheDocument();
  });

  it('explica DELIVERY_ALREADY_RECEIVED y deja el diálogo abierto', async () => {
    api.reverseRqDelivery.mockRejectedValue(apiError(409, { code: 'DELIVERY_ALREADY_RECEIVED' }));
    const user = picking();
    await user.click(await screen.findByRole('button', { name: 'Anular entrega DSP-0001' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('Se devolverá al stock del Almacén Central lo entregado');
    await user.type(within(dialog).getByRole('textbox', { name: /motivo/i }), 'Error de cantidad');
    await user.click(within(dialog).getByRole('button', { name: 'Anular entrega' }));
    await waitFor(() => expect(dialog).toHaveTextContent('el traslado no está en tránsito'));
  });
});

const changedTo = (destination) => apiError(409, {
  code: 'DELIVERY_DESTINATION_CHANGED', detail: 'x', delivery_destination: destination,
});

describe('Picking — el modo cambió entre ver y registrar', () => {
  it('a traslado: no registra, muestra el aviso nuevo y pide confirmar', async () => {
    api.getRqPicking.mockResolvedValue({ data: consumption() });
    api.deliverRqItems.mockRejectedValueOnce(changedTo({ mode: 'TRANSFER', warehouse: DESTINATION }));
    const user = picking();
    await fillAndSubmit(user);
    expect(api.deliverRqItems).toHaveBeenLastCalledWith('7', expect.objectContaining({ expected_destination_mode: 'CONSUMPTION' }));
    expect(await screen.findAllByText(/No se registró nada. Ahora esta entrega viajará como traslado/)).not.toHaveLength(0);
    expect(notice()).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Registrar entrega' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar entrega' }));
    expect(api.deliverRqItems).toHaveBeenLastCalledWith('7', expect.objectContaining({ expected_destination_mode: 'TRANSFER' }));
  });

  it('a consumo: quita el aviso y dice qué cambió', async () => {
    api.deliverRqItems.mockRejectedValueOnce(changedTo({ mode: 'CONSUMPTION' }));
    const user = picking();
    await fillAndSubmit(user);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar entrega' }));
    expect(await screen.findAllByText(/Ahora esta entrega se registrará como consumo del Almacén Central/)).not.toHaveLength(0);
    expect(notice()).not.toBeInTheDocument();
  });
});

describe('Picking — cómo viajó cada entrega', () => {
  const travelled = (status, statusDisplay, over = {}) => ({
    ...makePicking().deliveries[0],
    transfer: { id: 55, transfer_number: 'TR-2026-000055', status, status_display: statusDisplay },
    can_reverse: false,
    ...over,
  });
  const show = (deliveries) => {
    api.getRqPicking.mockResolvedValue({ data: makePicking({ deliveries }) });
    return picking();
  };

  it.each([
    ['RECEIVED', 'Recibido', /Ya se recibió en obra: esta entrega no se puede anular/],
    ['RECEIVED_WITH_DIFFERENCE', 'Recibido con diferencia', /lo faltante podrá volver a entregarse/],
    ['IN_TRANSIT', 'En tránsito', /en la etapa actual del requerimiento o con su rol/],
  ])('traslado %s sin can_reverse: sin botón y con el motivo', async (status, display, reason) => {
    show([travelled(status, display)]);
    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Anular entrega DSP-0001' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
  });

  it('en tránsito: el diálogo anuncia que se anula el traslado aunque hoy la obra esté en consumo', async () => {
    api.getRqPicking.mockResolvedValue({ data: makePicking({
      delivery_destination: { mode: 'CONSUMPTION' },
      deliveries: [travelled('IN_TRANSIT', 'En tránsito', { can_reverse: true })],
    }) });
    const user = picking();
    await user.click(await screen.findByRole('button', { name: 'Anular entrega DSP-0001' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Se anulará el traslado TR-2026-000055 y lo enviado volverá al stock del Almacén Central');
  });

  it('si la obra lo recibió mientras tanto, muestra el detail tal cual y recarga sin cerrar', async () => {
    api.getRqPicking.mockResolvedValue({ data: makePicking({ deliveries: [travelled('IN_TRANSIT', 'En tránsito', { can_reverse: true })] }) });
    api.reverseRqDelivery.mockRejectedValue(apiError(409, {
      code: 'DELIVERY_ALREADY_RECEIVED', detail: 'El material ya fue recibido (traslado TR-2026-000055).',
      transfer: { id: 55 },
    }));
    const user = picking();
    await user.click(await screen.findByRole('button', { name: 'Anular entrega DSP-0001' }));
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByRole('textbox', { name: /motivo/i }), 'Error de cantidad');
    await user.click(within(dialog).getByRole('button', { name: 'Anular entrega' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('El material ya fue recibido (traslado TR-2026-000055).');
    await waitFor(() => expect(api.getRqPicking).toHaveBeenCalledTimes(2));
  });

  it('rotula la devolución parcial y la anulación completa de forma distinta', async () => {
    const original = travelled('RECEIVED_WITH_DIFFERENCE', 'Recibido con diferencia');
    const reversal = { ...original, id: 2, dispatch_number: 'DSP-0002', is_reversal: true, reverses: 1, transfer: null };
    show([original, reversal]);
    expect(await screen.findByText('Devolución parcial de DSP-0001 (diferencia conciliada)')).toBeInTheDocument();
  });
});

describe('Salida vinculada a un RQ — entrega por traslado', () => {
  async function choose() {
    const user = userEvent.setup();
    renderWithProviders(<SalidaPage />);
    await screen.findByRole('combobox', { name: /ítem 1/i });
    await user.click(screen.getByRole('combobox', { name: /rq pendiente por entregar/i }));
    await user.click(await screen.findByRole('option', { name: /RQ-2026-0007/ }));
    await screen.findByTestId('rq-line-11');
    return user;
  }

  beforeEach(() => {
    api.getInventory.mockResolvedValue({ data: [makeItem({ id: 1, product_code: 'EPP000001', unit: 'EA', total_stock: 3 })] });
    api.getMovements.mockResolvedValue({ data: { results: [] } });
    api.getDeliverableRequests.mockResolvedValue(deliverablePage([deliverableRow()]));
  });

  it('avisa, confirma y muestra el traslado en el resultado', async () => {
    const user = await choose();
    expect(notice()).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Registrar entrega del requerimiento' }));
    expect(api.deliverRqItems).not.toHaveBeenCalled();
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar entrega' }));
    expect(await screen.findByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
    expect(screen.getByRole('heading', { name: 'Entrega registrada' })).toHaveAccessibleDescription(/TR-2026-000055/);
  });

  it('si el modo cambió, no registra, actualiza el aviso y lo explica', async () => {
    api.getRqPicking.mockResolvedValue({ data: consumption() });
    api.deliverRqItems.mockRejectedValueOnce(changedTo({ mode: 'TRANSFER', warehouse: DESTINATION }));
    const user = await choose();
    await user.click(screen.getByRole('button', { name: 'Registrar entrega del requerimiento' }));
    expect(api.deliverRqItems).toHaveBeenLastCalledWith(7, expect.objectContaining({ expected_destination_mode: 'CONSUMPTION' }));
    expect(await screen.findAllByText(/No se registró nada. Ahora esta entrega viajará/)).not.toHaveLength(0);
    expect(notice()).toBeInTheDocument();
  });

  it('en consumo directo registra sin confirmar y sin textos de traslado', async () => {
    api.getRqPicking.mockResolvedValue({ data: consumption() });
    api.deliverRqItems.mockResolvedValue({ data: { delivery: DELIVERY, picking: consumption(), transfer: null } });
    const user = await choose();
    await user.click(screen.getByRole('button', { name: 'Registrar entrega del requerimiento' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Entrega registrada' })).toBeInTheDocument();
    expect(screen.queryByText(/traslado/i)).not.toBeInTheDocument();
  });
});
