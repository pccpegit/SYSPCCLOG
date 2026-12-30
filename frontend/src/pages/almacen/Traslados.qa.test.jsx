// SYSPCC-047 · QA — lo que las pruebas de los implementadores no cubrían.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes, useNavigate } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import {
  DESTINATIONS, ITEMS, apiError, listResponse, makeTransfer,
} from '../../test/transferFixtures';
import TrasladosPage from './TrasladosPage';
import TrasladoDetallePage from './TrasladoDetallePage';
import { TransferSummaryContext } from '../../context/transferSummary';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const refresh = vi.fn();
const toReceive = makeTransfer({ can_receive: true });
const cancelled = makeTransfer({
  status: 'CANCELLED',
  status_display: 'Anulado',
  cancel_reason: 'No salió',
  cancelled_by: { id: 3, full_name: 'Eva Sol' },
  cancelled_at: '2026-12-30T08:00:00-05:00',
});

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'], currentUser: { id: 1, roles: [] } });
  api.getTransfer.mockResolvedValue({ data: toReceive });
  api.getTransfers.mockResolvedValue(listResponse([]));
  api.getTransferDestinations.mockResolvedValue({ data: DESTINATIONS });
  api.getInventory.mockResolvedValue({ data: ITEMS });
});

const wrap = (ui) => (
  <TransferSummaryContext.Provider value={{ summary: null, refresh }}>{ui}</TransferSummaryContext.Provider>
);

function GoBack() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate('/otra')}>Salir por la cabecera</button>;
}

function detail({ route = '/almacen/traslados/12?recibir=1', warehouse } = {}) {
  renderWithProviders(
    wrap(
      <>
        <GoBack />
        <Routes>
          <Route path="/almacen/traslados/:id" element={<TrasladoDetallePage />} />
          <Route path="/otra" element={<p>Otra pantalla</p>} />
        </Routes>
      </>,
    ),
    { route, warehouse },
  );
  return userEvent.setup();
}

const count = (code) => screen.getByLabelText(new RegExp(`recibido de ${code}`, 'i'));
const box = (code) => screen.getByRole('checkbox', { name: new RegExp(`ya conté ${code}`, 'i') });
const review = () => screen.getByRole('button', { name: 'Revisar y recibir' });
const receiving = () => screen.findByRole('heading', { name: 'Recibir el traslado' });
const countAll = async (user) => {
  await user.click(box('EPP-001'));
  await user.click(box('MAT-002'));
};
const confirmReception = async (user) => {
  await user.click(review());
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Confirmar recepción/ }));
};

describe('recibir: conteos incoherentes', () => {
  it.each([
    ['EPP-001', '2.5', 'La cantidad de UND debe ser un número entero.'],
    ['MAT-002', '5.001', 'No puede ser más de lo enviado (5).'],
  ])('%s = «%s» no llega a confirmarse', async (code, value, message) => {
    const user = detail();
    await receiving();
    await user.clear(count(code));
    await user.type(count(code), value);
    await countAll(user).catch(() => {});
    await user.click(review());
    expect(count(code)).toHaveAccessibleDescription(message);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.receiveTransfer).not.toHaveBeenCalled();
  });

  it('vaciar una casilla le quita la marca de contada', async () => {
    const user = detail();
    await receiving();
    await countAll(user);
    expect(screen.getByText('Contados: 2 de 2')).toBeInTheDocument();
    await user.clear(count('EPP-001'));
    expect(box('EPP-001')).not.toBeChecked();
    expect(screen.getByText('Contados: 1 de 2')).toBeInTheDocument();
  });

  it('si no llegó nada envía ceros y la nota', async () => {
    api.receiveTransfer.mockResolvedValue({ data: makeTransfer({ status: 'RECEIVED_WITH_DIFFERENCE' }) });
    const user = detail();
    await receiving();
    for (const code of ['EPP-001', 'MAT-002']) {
      await user.clear(count(code));
      await user.type(count(code), '0');
    }
    await user.type(screen.getByLabelText(/nota sobre la diferencia/i), 'Se perdió la carga');
    await confirmReception(user);
    await waitFor(() => expect(api.receiveTransfer).toHaveBeenCalledWith(12, {
      items: [{ inventory: 31, quantity_received: 0 }, { inventory: 32, quantity_received: 0 }],
      note: 'Se perdió la carga',
    }));
  });

  it('una fecha anterior al envío no se manda', async () => {
    const user = detail();
    await receiving();
    await countAll(user);
    await user.type(screen.getByLabelText(/fecha de recepción/i), '2026-12-01');
    await user.click(review());
    expect(screen.getByText('No puede ser anterior a la fecha del envío.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('recibir: cerrado por otra persona y errores', () => {
  it.each(['TRANSFER_NOT_IN_TRANSIT', 'TRANSFER_LINES_MISMATCH'])('%s recarga el traslado y recuenta', async (code) => {
    api.receiveTransfer.mockRejectedValue(apiError(409, code, ''));
    api.getTransfer.mockResolvedValueOnce({ data: toReceive }).mockResolvedValue({ data: cancelled });
    const user = detail();
    await receiving();
    await countAll(user);
    await confirmReception(user);
    expect(await screen.findByText('Motivo: No salió')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Recibir' })).not.toBeInTheDocument();
    expect(refresh).toHaveBeenCalled();
    // Ya no hay conteo que cuidar: salir no pregunta ni avisa.
    await user.click(screen.getByRole('button', { name: 'Salir por la cabecera' }));
    expect(screen.getByText('Otra pantalla')).toBeInTheDocument();
    expect(screen.queryByText(/no se registró la recepción/i)).not.toBeInTheDocument();
  });

  it('un 429 se explica y deja reintentar sin volver a contar', async () => {
    api.receiveTransfer
      .mockRejectedValueOnce({ response: { status: 429, data: { detail: 'Request was throttled.' } } })
      .mockResolvedValue({ data: makeTransfer({ status: 'RECEIVED', status_display: 'Recibido' }) });
    const user = detail();
    await receiving();
    await countAll(user);
    await confirmReception(user);
    expect(await screen.findByText(/demasiadas solicitudes seguidas/i)).toBeInTheDocument();
    expect(box('EPP-001')).toBeChecked();
    await confirmReception(user);
    await waitFor(() => expect(api.receiveTransfer).toHaveBeenCalledTimes(2));
  });

  it('mientras registra no admite una segunda recepción', async () => {
    api.receiveTransfer.mockReturnValue(new Promise(() => {}));
    const user = detail();
    await receiving();
    await countAll(user);
    await confirmReception(user);
    await user.click(screen.getByRole('button', { name: 'Registrando…' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.receiveTransfer).toHaveBeenCalledTimes(1);
  });
});

describe('recibir: guarda del conteo a medias', () => {
  it('avisa al cambiar de almacén y deja de hacerlo al salir sin recibir', async () => {
    const setDirty = vi.fn();
    const user = detail({ warehouse: { setDirty } });
    await receiving();
    expect(setDirty).toHaveBeenLastCalledWith(false);
    await user.click(box('EPP-001'));
    expect(setDirty).toHaveBeenLastCalledWith(true);
    await user.click(screen.getByRole('button', { name: 'Salir sin recibir' }));
    expect(setDirty).toHaveBeenLastCalledWith(false);
  });

  it('si se sale sin pasar por un enlace, avisa que no se registró nada', async () => {
    const user = detail();
    await receiving();
    await user.click(box('EPP-001'));
    await user.click(screen.getByRole('button', { name: 'Salir por la cabecera' }));
    expect(screen.getByText(/no se registró la recepción del traslado TR-2026-000012/i)).toBeInTheDocument();
  });

  it('una nota escrita también cuenta como conteo a medias', async () => {
    const user = detail();
    await receiving();
    await user.type(screen.getByLabelText(/nota/i), 'revisar');
    await user.click(screen.getByRole('link', { name: 'Volver a traslados' }));
    expect(screen.getByRole('dialog', { name: '¿Salir sin registrar la recepción?' })).toBeInTheDocument();
  });
});

describe('anular: cerrado por otra persona', () => {
  it('cierra el diálogo, avisa y muestra el estado real', async () => {
    api.getTransfer
      .mockResolvedValueOnce({ data: makeTransfer({ can_cancel: true }) })
      .mockResolvedValue({ data: makeTransfer({ status: 'RECEIVED', status_display: 'Recibido' }) });
    api.cancelTransfer.mockRejectedValue(apiError(409, 'TRANSFER_NOT_IN_TRANSIT', 'Este traslado ya no está en tránsito.'));
    const user = detail({ route: '/almacen/traslados/12' });
    await user.click(await screen.findByRole('button', { name: 'Anular traslado' }));
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByLabelText(/motivo/i), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Anular traslado' }));
    expect(await screen.findByText('Recibido', { selector: 'span' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('ya no está en tránsito');
  });

  it('no anula dos veces con un doble clic', async () => {
    api.getTransfer.mockResolvedValue({ data: makeTransfer({ can_cancel: true }) });
    api.cancelTransfer.mockReturnValue(new Promise(() => {}));
    const user = detail({ route: '/almacen/traslados/12' });
    await user.click(await screen.findByRole('button', { name: 'Anular traslado' }));
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByLabelText(/motivo/i), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Anular traslado' }));
    await user.click(within(dialog).getByRole('button', { name: 'Anulando…' }));
    expect(api.cancelTransfer).toHaveBeenCalledTimes(1);
  });
});

describe('guía y «Todos los almacenes»', () => {
  it('si la guía no se puede bajar lo dice (el error llega como Blob)', async () => {
    const blob = new Blob([JSON.stringify({ code: 'not_found', detail: 'El traslado no existe.' })], { type: 'application/json' });
    api.downloadTransferGuide.mockRejectedValue({ response: { status: 404, data: blob } });
    const user = detail({ route: '/almacen/traslados/12', warehouse: { active: OBRA_A } });
    await user.click(await screen.findByRole('button', { name: 'Descargar guía (PDF)' }));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(api.downloadTransferGuide).toHaveBeenCalledWith(12);
  });

  it.each(['por-recibir', 'enviados', 'historial', 'diferencias'])('la lista «%s» no manda almacén', async (tab) => {
    useAuth.mockReturnValue({ userRoles: ['LOGISTICS_CHIEF'], currentUser: { id: 1 } });
    api.getTransfers.mockResolvedValue(listResponse([makeTransfer({ can_receive: true })]));
    renderWithProviders(wrap(<TrasladosPage />), {
      route: `/almacen/traslados?tab=${tab}`,
      warehouse: { active: null, isAll: true, warehouses: [CENTRAL, OBRA_A] },
    });
    expect(await screen.findByText('TR-2026-000012')).toBeInTheDocument();
    expect(api.getTransfers.mock.lastCall[1]).toBeNull();
    const action = tab === 'por-recibir' ? /recibir el traslado/i : /ver el traslado/i;
    expect(screen.getByRole('link', { name: action })).toBeInTheDocument();
  });

  it('pagina de 25 en 25 y vuelve a la primera página al cambiar un filtro', async () => {
    api.getTransfers.mockResolvedValue(listResponse([makeTransfer()], 60));
    const user = userEvent.setup();
    renderWithProviders(wrap(<TrasladosPage />), { route: '/almacen/traslados?tab=historial' });
    await screen.findByText('TR-2026-000012');
    await user.click(screen.getByRole('button', { name: /siguiente/i }));
    await waitFor(() => expect(api.getTransfers.mock.lastCall[0].page).toBe(2));
    await screen.findByText('TR-2026-000012');
    await user.selectOptions(screen.getByLabelText('Estado'), 'RECEIVED');
    await waitFor(() => expect(api.getTransfers.mock.lastCall[0]).toMatchObject({ status: 'RECEIVED', page: 1 }));
    await screen.findByText('TR-2026-000012');
  });
});

describe('enviar: guarda y límites', () => {
  const open = async (warehouse) => {
    renderWithProviders(wrap(<TrasladosPage />), { route: '/almacen/traslados', warehouse });
    await screen.findByRole('button', { name: 'Revisar y enviar' });
    return userEvent.setup();
  };
  const fill = async (user) => {
    await user.selectOptions(screen.getByLabelText(/almacén de destino/i), String(OBRA_A.id));
    await user.click(screen.getByRole('combobox', { name: /^ítem/i }));
    await user.click(screen.getByRole('option', { name: /casco blanco/i }));
    await user.type(screen.getByLabelText(/cantidad/i), '3');
  };
  const sendIt = async (user) => {
    await user.click(screen.getByRole('button', { name: 'Revisar y enviar' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Enviar traslado' }));
  };

  it('pide confirmación de almacén solo mientras hay un envío a medias', async () => {
    api.createTransfer.mockResolvedValue({ data: makeTransfer() });
    const setDirty = vi.fn();
    const user = await open({ setDirty });
    expect(setDirty).toHaveBeenLastCalledWith(false);
    await fill(user);
    expect(setDirty).toHaveBeenLastCalledWith(true);
    await sendIt(user);
    await screen.findByRole('heading', { name: 'Traslado enviado' });
    expect(setDirty).toHaveBeenLastCalledWith(false);
  });

  it('manda la nota recortada y la fecha solo si se llenaron', async () => {
    api.createTransfer.mockResolvedValue({ data: makeTransfer() });
    const user = await open();
    await fill(user);
    await user.type(screen.getByLabelText(/^nota/i), '  Para obra  ');
    await user.type(screen.getByLabelText(/^fecha/i), '2026-12-28');
    await sendIt(user);
    await screen.findByRole('heading', { name: 'Traslado enviado' });
    expect(api.createTransfer).toHaveBeenCalledWith({
      origin: CENTRAL.id, destination: OBRA_A.id, items: [{ inventory: 31, quantity: 3 }],
      notes: 'Para obra', movement_date: '2026-12-28',
    });
  });

  it('escribir, mirar otra pestaña y volver no borra el envío', async () => {
    const user = await open();
    await fill(user);
    await user.click(screen.getByRole('tab', { name: 'Historial' }));
    await screen.findByText('Todavía no hay traslados.');
    await user.click(screen.getByRole('tab', { name: 'Enviar' }));
    expect(screen.getByLabelText(/cantidad/i)).toHaveValue('3');
    expect(screen.getByLabelText(/almacén de destino/i)).toHaveValue(String(OBRA_A.id));
  });

  it('un 429 se explica y no borra lo escrito', async () => {
    api.createTransfer.mockRejectedValue({ response: { status: 429, data: {} } });
    const user = await open();
    await fill(user);
    await sendIt(user);
    expect((await screen.findAllByText(/demasiadas solicitudes seguidas/i)).length).toBeGreaterThan(0);
    expect(screen.getByLabelText(/cantidad/i)).toHaveValue('3');
  });
});
