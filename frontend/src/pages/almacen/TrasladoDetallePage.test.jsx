import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { apiError, makeTransfer } from '../../test/transferFixtures';
import TrasladoDetallePage from './TrasladoDetallePage';
import { TransferSummaryContext } from '../../context/transferSummary';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const refresh = vi.fn();
const toReceive = makeTransfer({ can_receive: true });
const received = makeTransfer({
  status: 'RECEIVED',
  status_display: 'Recibido',
  received_by: { id: 9, full_name: 'Luis Paz' },
  received_at: '2026-12-30T09:30:00-05:00',
  items: toReceive.items.map((l) => ({ ...l, quantity_received: l.quantity_sent })),
});
const withDifference = makeTransfer({
  ...received,
  status: 'RECEIVED_WITH_DIFFERENCE',
  status_display: 'Recibido con diferencia',
  difference_note: 'Faltó una caja',
  difference: {
    has_difference: true, resolved: false, resolution: null, resolution_note: '', resolved_by: null, resolved_at: null,
  },
  items: toReceive.items.map((l, i) => ({ ...l, quantity_received: i === 0 ? '8.000' : l.quantity_sent })),
  can_resolve: true,
});

function view(route = '/almacen/traslados/12') {
  renderWithProviders(
    <TransferSummaryContext.Provider value={{ summary: null, refresh }}>
      <Routes>
        <Route path="/almacen/traslados/:id" element={<TrasladoDetallePage />} />
      </Routes>
    </TransferSummaryContext.Provider>,
    { route },
  );
  return userEvent.setup();
}

const title = () => screen.findByRole('heading', { level: 1, name: 'Traslado TR-2026-000012' });
const button = (name) => screen.queryByRole('button', { name });

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'], currentUser: { id: 1 } });
  api.getTransfer.mockResolvedValue({ data: toReceive });
});

describe('detalle del traslado', () => {
  it('muestra cargando, cabecera, ítems y línea de tiempo', async () => {
    view();
    expect(screen.getByText('Cargando el traslado…')).toBeInTheDocument();
    await title();
    expect(screen.getByText('GR-2026-000345')).toBeInTheDocument();
    expect(screen.getByText('En tránsito')).toBeInTheDocument();
    expect(screen.getByRole('table')).toHaveTextContent('Casco blanco');
    expect(screen.queryByRole('columnheader', { name: 'Ubicación en origen' })).not.toBeInTheDocument();
    const timeline = screen.getByRole('list', { name: 'Línea de tiempo del traslado' });
    expect(timeline).toHaveTextContent('Ana Ruiz · 29/12/2026 15:04');
    expect(timeline).toHaveTextContent(/pendiente: .* debe confirmar/i);
  });

  it('muestra la ubicación en origen si viene', async () => {
    api.getTransfer.mockResolvedValue({
      data: makeTransfer({ items: [{ ...toReceive.items[0], origin_location: 'B3-2' }] }),
    });
    view();
    await title();
    expect(screen.getByRole('columnheader', { name: 'Ubicación en origen' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'B3-2' })).toBeInTheDocument();
  });

  it('distingue no encontrado de un error con reintento', async () => {
    api.getTransfer.mockRejectedValueOnce(apiError(404, 'NOT_FOUND', 'x'));
    view();
    expect(await screen.findByText(/no se encontró el traslado/i)).toBeInTheDocument();
    expect(button('Reintentar')).not.toBeInTheDocument();
  });

  it('reintenta tras un error del servidor', async () => {
    api.getTransfer.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    const user = view();
    await screen.findByText('No se pudo cargar el traslado.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    await title();
  });

  it.each([
    [{}, []],
    [{ can_receive: true }, ['Recibir']],
    [{ can_cancel: true }, ['Anular traslado']],
    [{ can_resolve: true }, ['Conciliar la diferencia']],
  ])('ofrece solo las acciones que permite el servidor: %o', async (flags, expected) => {
    api.getTransfer.mockResolvedValue({ data: makeTransfer(flags) });
    view();
    await title();
    ['Recibir', 'Anular traslado', 'Conciliar la diferencia'].forEach((name) => {
      expect(Boolean(button(name)), name).toBe(expected.includes(name));
    });
  });

  it('«Volver a traslados» regresa a la pestaña desde la que se llegó', async () => {
    view({ pathname: '/almacen/traslados/12', state: { from: '?tab=enviados' } });
    await title();
    expect(screen.getByRole('link', { name: 'Volver a traslados' }))
      .toHaveAttribute('href', '/almacen/traslados?tab=enviados');
  });

  it('descarga la guía del traslado, no el vale del origen', async () => {
    api.downloadTransferGuide.mockReturnValue(new Promise(() => {}));
    const user = view();
    await title();
    await user.click(screen.getByRole('button', { name: 'Descargar guía (PDF)' }));
    expect(api.downloadTransferGuide).toHaveBeenCalledWith(12);
    expect(api.downloadGroupPdf).not.toHaveBeenCalled();
  });
});

describe('recibir', () => {
  const count = (code) => screen.getByLabelText(new RegExp(`recibido de ${code}`, 'i'));
  const review = () => screen.getByRole('button', { name: 'Revisar y recibir' });
  const confirm = (user) => user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Confirmar recepción/ }));
  const markAll = async (user) => {
    for (const box of screen.getAllByRole('checkbox')) {
      if (!box.checked) await user.click(box);
    }
  };

  it('precarga lo enviado y recibe todo', async () => {
    api.receiveTransfer.mockResolvedValue({ data: received });
    const user = view('/almacen/traslados/12?recibir=1');
    const heading = await screen.findByRole('heading', { name: 'Recibir el traslado' });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(count('EPP-001')).toHaveValue('10');
    expect(count('MAT-002')).toHaveValue('5');
    expect(screen.getByText(/con una sola recepción se cierra/i)).toBeInTheDocument();
    expect(review()).toHaveAccessibleDescription(/con una sola recepción/i);
    await markAll(user);
    await user.click(review());
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: 'Confirmar recepción de 2 ítems' })).toBeInTheDocument();
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: 'Seguir contando' })).toHaveFocus();
    expect(screen.getByRole('dialog')).toHaveTextContent('No podrá registrar otra recepción.');
    await confirm(user);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveFocus());
    expect(api.receiveTransfer).toHaveBeenCalledWith(12, {
      items: [{ inventory: 31, quantity_received: 10 }, { inventory: 32, quantity_received: 5 }],
    });
    expect(screen.getByText('Recibido', { selector: 'span' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Recibir el traslado' })).not.toBeInTheDocument();
    expect(refresh).toHaveBeenCalled();
  });

  it('no deja recibir más de lo enviado ni dejar la casilla vacía', async () => {
    const user = view();
    await title();
    await user.click(screen.getByRole('button', { name: 'Recibir' }));
    await user.clear(count('EPP-001'));
    await user.type(count('EPP-001'), '11');
    await user.clear(count('MAT-002'));
    await user.click(review());
    expect(count('EPP-001')).toHaveAccessibleDescription('No puede ser más de lo enviado (10).');
    expect(count('MAT-002')).toHaveAccessibleDescription('Escriba lo que llegó (0 si no llegó nada).');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.receiveTransfer).not.toHaveBeenCalled();
  });

  it('con diferencia exige la nota y resume lo que falta', async () => {
    api.receiveTransfer.mockResolvedValue({ data: withDifference });
    const user = view('/almacen/traslados/12?recibir=1');
    await screen.findByRole('heading', { name: 'Recibir el traslado' });
    await user.clear(count('EPP-001'));
    await user.type(count('EPP-001'), '8');
    expect(screen.getByText('Faltan 2 UND')).toBeInTheDocument();
    // La casilla cambiada ya cuenta; la otra hay que marcarla.
    await markAll(user);
    await user.click(review());
    expect(screen.getByText('Explique por qué llegó menos de lo enviado.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText(/nota sobre la diferencia/i), 'Faltó una caja');
    await user.click(review());
    expect(screen.getByRole('dialog')).toHaveTextContent('EPP-001 — Casco blanco: 2 UND (enviado 10, recibido 8)');
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: 'Confirmar recepción con diferencia' })).toBeInTheDocument();
    await confirm(user);
    expect(await screen.findByText('Faltan 2')).toBeInTheDocument();
    expect(api.receiveTransfer).toHaveBeenCalledWith(12, {
      items: [{ inventory: 31, quantity_received: 8 }, { inventory: 32, quantity_received: 5 }],
      note: 'Faltó una caja',
    });
  });

  it('si otro ya lo cerró, avisa y vuelve a cargar', async () => {
    api.receiveTransfer.mockRejectedValue(apiError(409, 'TRANSFER_NOT_IN_TRANSIT', 'El traslado ya fue anulado.'));
    api.getTransfer
      .mockResolvedValueOnce({ data: toReceive })
      .mockResolvedValue({ data: makeTransfer({ status: 'CANCELLED', status_display: 'Anulado', cancel_reason: 'Error' }) });
    const user = view('/almacen/traslados/12?recibir=1');
    await screen.findByRole('heading', { name: 'Recibir el traslado' });
    await markAll(user);
    await user.click(review());
    await confirm(user);
    expect(await screen.findByText('Anulado', { selector: 'span' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('El traslado ya fue anulado.');
    expect(screen.queryByRole('heading', { name: 'Recibir el traslado' })).not.toBeInTheDocument();
  });

  it('un error cualquiera se explica sin perder el conteo', async () => {
    api.receiveTransfer.mockRejectedValue(apiError(400, 'QUANTITY_EXCEEDS_SENT', ''));
    const user = view('/almacen/traslados/12?recibir=1');
    await screen.findByRole('heading', { name: 'Recibir el traslado' });
    await markAll(user);
    await user.click(review());
    await confirm(user);
    expect(await screen.findByText('No se puede recibir más de lo enviado.')).toBeInTheDocument();
    expect(count('EPP-001')).toHaveValue('10');
  });

  it('no confirma nada sin marcar lo contado, ni con Enter', async () => {
    const user = view('/almacen/traslados/12?recibir=1');
    await screen.findByRole('heading', { name: 'Recibir el traslado' });
    await user.type(count('MAT-002'), '{Enter}');
    expect(screen.queryByText('Cuente este ítem y marque la casilla.')).not.toBeInTheDocument();
    await user.click(review());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    const first = screen.getByRole('checkbox', { name: /ya conté epp-001, casco blanco/i });
    await waitFor(() => expect(first).toHaveFocus());
    expect(first).toHaveAccessibleDescription('Cuente este ítem y marque la casilla.');
    expect(screen.getByText('Contados: 0 de 2')).toBeInTheDocument();
    expect(api.receiveTransfer).not.toHaveBeenCalled();
  });

  it('mientras cuenta no ofrece anular', async () => {
    api.getTransfer.mockResolvedValue({ data: makeTransfer({ can_receive: true, can_cancel: true }) });
    const user = view();
    await title();
    await user.click(screen.getByRole('button', { name: 'Recibir' }));
    expect(button('Anular traslado')).not.toBeInTheDocument();
  });

  it('«Salir sin recibir» devuelve el foco al botón Recibir', async () => {
    const user = view();
    await title();
    await user.click(screen.getByRole('button', { name: 'Recibir' }));
    await user.click(screen.getByRole('button', { name: 'Salir sin recibir' }));
    expect(screen.getByRole('button', { name: 'Recibir' })).toHaveFocus();
  });
});

describe('anular', () => {
  const open = async (user) => {
    await title();
    await user.click(screen.getByRole('button', { name: 'Anular traslado' }));
    return screen.getByRole('dialog', { name: 'Anular el traslado' });
  };

  beforeEach(() => api.getTransfer.mockResolvedValue({ data: makeTransfer({ can_cancel: true }) }));

  it('exige el motivo y explica qué pasa con el stock', async () => {
    api.cancelTransfer.mockResolvedValue({
      data: makeTransfer({ status: 'CANCELLED', status_display: 'Anulado', cancel_reason: 'Destino equivocado' }),
    });
    const user = view();
    const dialog = await open(user);
    expect(dialog).toHaveTextContent(/vuelve al stock de Almacén Central/);
    const reason = within(dialog).getByLabelText(/motivo/i);
    expect(reason).toHaveFocus();
    await user.click(within(dialog).getByRole('button', { name: 'Anular traslado' }));
    expect(reason).toHaveAccessibleDescription('Escriba el motivo de la anulación.');
    expect(api.cancelTransfer).not.toHaveBeenCalled();
    await user.type(reason, 'Destino equivocado');
    await user.click(within(dialog).getByRole('button', { name: 'Anular traslado' }));
    expect(await screen.findByText('Motivo: Destino equivocado')).toBeInTheDocument();
    expect(api.cancelTransfer).toHaveBeenCalledWith(12, { reason: 'Destino equivocado' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(refresh).toHaveBeenCalled();
  });

  it('Escape cierra y devuelve el foco', async () => {
    const user = view();
    await open(user);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Anular traslado' })).toHaveFocus();
  });

  it('muestra el error dentro del diálogo', async () => {
    api.cancelTransfer.mockRejectedValue(apiError(403, 'WAREHOUSE_FORBIDDEN', 'Solo el origen puede anular.'));
    const user = view();
    const dialog = await open(user);
    await user.type(within(dialog).getByLabelText(/motivo/i), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Anular traslado' }));
    expect(await within(dialog).findByText('Solo el origen puede anular.')).toBeInTheDocument();
  });
});

describe('conciliar', () => {
  const open = async (user) => {
    await title();
    await user.click(screen.getByRole('button', { name: 'Conciliar la diferencia' }));
    return screen.getByRole('dialog', { name: 'Conciliar la diferencia' });
  };

  beforeEach(() => api.getTransfer.mockResolvedValue({ data: withDifference }));

  it.each([
    ['Devolver al origen', 'RETURN_TO_ORIGIN'],
    ['Dar de baja', 'WRITE_OFF'],
  ])('«%s» pide nota y la registra', async (label, action) => {
    api.resolveTransferDifference.mockResolvedValue({
      data: {
        ...withDifference,
        can_resolve: false,
        difference: {
          has_difference: true, resolved: true, resolution: action, resolution_note: 'Revisado',
          resolved_by: { id: 3, full_name: 'Eva Sol' }, resolved_at: '2026-12-30T11:00:00-05:00',
        },
      },
    });
    const user = view();
    const dialog = await open(user);
    expect(dialog).toHaveTextContent('no vuelve a Almacén Central ni entra al destino.');
    expect(within(dialog).getByRole('list', { name: 'Lo que no llegó' })).toHaveTextContent('EPP-001 — Casco blanco: 2 UND');
    await user.click(within(dialog).getByRole('button', { name: 'Conciliar' }));
    expect(within(dialog).getByText('Elija qué hacer con lo que faltó.')).toBeInTheDocument();
    expect(within(dialog).getByText('Escriba la nota de la conciliación.')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('radio', { name: label }));
    await user.type(within(dialog).getByLabelText(/^nota/i), 'Revisado');
    await user.click(within(dialog).getByRole('button', { name: /^Conciliar y/ }));
    expect(await screen.findByText(`Diferencia conciliada: ${label}`)).toBeInTheDocument();
    expect(api.resolveTransferDifference).toHaveBeenCalledWith(12, { action, note: 'Revisado' });
    expect(button('Conciliar la diferencia')).not.toBeInTheDocument();
  });

  it.each(['DIFFERENCE_ALREADY_RESOLVED', 'TRANSFER_HAS_NO_DIFFERENCE'])('ante %s recarga el traslado', async (code) => {
    api.resolveTransferDifference.mockRejectedValue(apiError(409, code, ''));
    const user = view();
    const dialog = await open(user);
    await user.click(within(dialog).getByRole('radio', { name: 'Dar de baja' }));
    await user.type(within(dialog).getByLabelText(/^nota/i), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Conciliar y dar de baja' }));
    await waitFor(() => expect(api.getTransfer).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
  });
});

describe('salir del conteo', () => {
  const open = async () => {
    renderWithProviders(
      <TransferSummaryContext.Provider value={{ summary: null, refresh }}>
        <Link to="/almacen/movimientos">Movimientos</Link>
        <Routes>
          <Route path="/almacen/traslados/:id" element={<TrasladoDetallePage />} />
          <Route path="/almacen/movimientos" element={<p>Otra pantalla</p>} />
        </Routes>
      </TransferSummaryContext.Provider>,
      { route: '/almacen/traslados/12?recibir=1' },
    );
    await screen.findByRole('heading', { name: 'Recibir el traslado' });
    return userEvent.setup();
  };
  const menu = () => screen.getByRole('link', { name: 'Movimientos' });
  const countOne = (user) => user.click(screen.getByRole('checkbox', { name: /ya conté epp-001/i }));

  it('sin haber contado nada sale sin preguntar', async () => {
    const user = await open();
    await user.click(menu());
    expect(screen.getByText('Otra pantalla')).toBeInTheDocument();
  });

  it('con conteo a medias pregunta: se puede seguir o salir', async () => {
    const user = await open();
    await countOne(user);
    await user.click(menu());
    const dialog = screen.getByRole('dialog', { name: '¿Salir sin registrar la recepción?' });
    await user.click(within(dialog).getByRole('button', { name: 'Seguir contando' }));
    expect(screen.getByRole('checkbox', { name: /ya conté epp-001/i })).toBeChecked();
    await user.click(menu());
    await user.click(screen.getByRole('button', { name: 'Salir sin guardar' }));
    expect(screen.getByText('Otra pantalla')).toBeInTheDocument();
    expect(screen.queryByText(/no se registró la recepción/i)).not.toBeInTheDocument();
  });

  it('avisa al recargar la pestaña con conteo a medias', async () => {
    const user = await open();
    const unload = () => {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(unload()).toBe(false);
    await countOne(user);
    expect(unload()).toBe(true);
  });
});

describe('separación de funciones', () => {
  const notice = 'Debe conciliarla otra persona de Logística: usted envió o recibió este traslado.';
  const blocked = { ...withDifference, can_resolve: false };
  const as = (role, id) => useAuth.mockReturnValue({ userRoles: [role], currentUser: { id } });

  it.each([['quien lo envió', 7], ['quien registró la recepción', 9]])('explica a %s por qué no puede conciliar', async (_who, id) => {
    as('LOGISTICS_CHIEF', id);
    api.getTransfer.mockResolvedValue({ data: blocked });
    view();
    await title();
    expect(screen.getByText(notice)).toBeInTheDocument();
    expect(button('Conciliar la diferencia')).not.toBeInTheDocument();
  });

  it.each([
    ['otra persona con el rol', 'LOGISTICS_SUPERVISOR', 3],
    ['quien lo envió sin el rol', 'CENTRAL_WAREHOUSE', 7],
  ])('no muestra el aviso a %s', async (_who, role, id) => {
    as(role, id);
    api.getTransfer.mockResolvedValue({ data: blocked });
    view();
    await title();
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
  });

  it('si el error llega igual, muestra el detalle del servidor', async () => {
    api.getTransfer.mockResolvedValue({ data: withDifference });
    api.resolveTransferDifference.mockRejectedValue(apiError(403, 'RESOLUTION_REQUIRES_OTHER_PERSON', 'La concilia otra persona.'));
    const user = view();
    await title();
    await user.click(screen.getByRole('button', { name: 'Conciliar la diferencia' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('radio', { name: 'Dar de baja' }));
    await user.type(within(dialog).getByLabelText(/^nota/i), 'x');
    await user.click(within(dialog).getByRole('button', { name: /conciliar y dar de baja/i }));
    expect(await within(dialog).findByText('La concilia otra persona.')).toBeInTheDocument();
  });
});
