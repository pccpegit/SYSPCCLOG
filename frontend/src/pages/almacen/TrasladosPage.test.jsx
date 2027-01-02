import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import {
  DESTINATIONS, ITEMS, apiError, listResponse, makeTransfer,
} from '../../test/transferFixtures';
import TrasladosPage from './TrasladosPage';
import { TransferSummaryContext } from '../../context/transferSummary';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const refresh = vi.fn();

function view({ tab, warehouse, summary = null, roles = ['CENTRAL_WAREHOUSE'] } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: 1, roles: [] } });
  renderWithProviders(
    <TransferSummaryContext.Provider value={{ summary, refresh }}>
      <TrasladosPage />
    </TransferSummaryContext.Provider>,
    { route: `/almacen/traslados${tab ? `?tab=${tab}` : ''}`, warehouse },
  );
  return userEvent.setup();
}

beforeEach(() => {
  vi.clearAllMocks();
  api.getTransferDestinations.mockResolvedValue({ data: DESTINATIONS });
  api.getInventory.mockResolvedValue({ data: ITEMS });
  api.getTransfers.mockResolvedValue(listResponse([]));
});

describe('pestañas', () => {
  it('siguen el patrón ARIA y se recorren con el teclado', async () => {
    const user = view();
    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((t) => t.textContent)).toEqual(['Enviar', 'Por recibir', 'Enviados', 'Historial']);
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    expect(tabs[1]).toHaveAttribute('tabindex', '-1');
    tabs[0].focus();
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Por recibir' })).toHaveFocus();
    expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Por recibir');
    await user.keyboard('{End}');
    expect(screen.getByRole('tab', { name: 'Historial' })).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('Todavía no hay traslados.')).toBeInTheDocument();
  });

  it('muestra los conteos y la vista de diferencias solo a Logística', async () => {
    view({
      tab: 'diferencias',
      roles: ['LOGISTICS_CHIEF'],
      summary: { incoming_in_transit: 2, outgoing_in_transit: 0, pending_resolution: 1 },
    });
    expect(screen.getByRole('tab', { name: 'Por recibir (2)' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Diferencias por conciliar (1)' })).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('No hay diferencias por conciliar.')).toBeInTheDocument();
    expect(api.getTransfers).toHaveBeenCalledWith(
      { pending_resolution: 'true', ordering: 'created_at', page: 1, page_size: 25 }, CENTRAL.id,
    );
  });

  it('un almacenero que pide la vista de diferencias cae en Enviar', async () => {
    view({ tab: 'diferencias' });
    expect(screen.queryByRole('tab', { name: /diferencias/i })).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Revisar y enviar' })).toBeInTheDocument();
  });
});

describe.each([
  ['por-recibir', 'No hay traslados por recibir.', { direction: 'incoming', status: 'IN_TRANSIT', ordering: 'created_at' }],
  ['enviados', 'Todavía no se ha enviado ningún traslado.', { direction: 'outgoing' }],
  ['historial', 'Todavía no hay traslados.', {}],
  ['diferencias', 'No hay diferencias por conciliar.', { pending_resolution: 'true', ordering: 'created_at' }],
])('lista «%s»', (tab, empty, params) => {
  const options = { tab, roles: ['LOGISTICS_SUPERVISOR'] };

  it('carga y luego avisa que está vacía', async () => {
    view(options);
    expect(screen.getByText('Cargando traslados…')).toBeInTheDocument();
    expect(await screen.findByText(empty)).toBeInTheDocument();
    expect(api.getTransfers).toHaveBeenCalledWith({ ...params, page: 1, page_size: 25 }, CENTRAL.id);
  });

  it('ante un error permite reintentar', async () => {
    api.getTransfers.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    const user = view(options);
    expect(await screen.findByText('No se pudieron cargar los traslados.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText(empty)).toBeInTheDocument();
  });
});

describe('listas', () => {
  it('«Por recibir» ofrece recibir solo donde el servidor lo permite', async () => {
    api.getTransfers.mockResolvedValue(listResponse([
      makeTransfer({ can_receive: true }),
      makeTransfer({ id: 13, transfer_number: 'TR-2026-000013' }),
    ]));
    view({ tab: 'por-recibir' });
    expect(await screen.findByRole('link', { name: 'Recibir el traslado TR-2026-000012' }))
      .toHaveAttribute('href', '/almacen/traslados/12?recibir=1');
    expect(screen.getByRole('link', { name: 'Ver el traslado TR-2026-000013' }))
      .toHaveAttribute('href', '/almacen/traslados/13');
    expect(screen.getAllByText('En tránsito')).toHaveLength(2);
  });

  it('el historial filtra por estado, sentido y fechas, y avisa un rango al revés', async () => {
    const user = view({ tab: 'historial' });
    await screen.findByText('Todavía no hay traslados.');
    await user.selectOptions(screen.getByLabelText('Estado'), 'CANCELLED');
    await user.selectOptions(screen.getByLabelText('Mostrar'), 'incoming');
    expect(await screen.findByText('Ningún traslado coincide con los filtros.')).toBeInTheDocument();
    expect(api.getTransfers).toHaveBeenLastCalledWith(
      { status: 'CANCELLED', direction: 'incoming', page: 1, page_size: 25 }, CENTRAL.id,
    );
    await user.type(screen.getByLabelText('Buscar'), 'casco');
    await waitFor(() => expect(api.getTransfers.mock.lastCall[0].search).toBe('casco'));
    await screen.findByText('Ningún traslado coincide con los filtros.');
    await user.type(screen.getByLabelText('Desde'), '2026-12-20');
    await user.type(screen.getByLabelText('Hasta'), '2026-12-01');
    expect(screen.getByRole('alert')).toHaveTextContent('La fecha inicial no puede ser posterior a la final.');
  });

  it('los filtros del historial viajan en el enlace al detalle y se recuperan de la URL', async () => {
    api.getTransfers.mockResolvedValue(listResponse([makeTransfer()]));
    view({ tab: 'historial&status=CANCELLED&search=casco' });
    expect(await screen.findByRole('link', { name: /ver el traslado/i })).toBeInTheDocument();
    expect(screen.getByLabelText('Estado')).toHaveValue('CANCELLED');
    expect(screen.getByLabelText('Buscar')).toHaveValue('casco');
    expect(api.getTransfers.mock.lastCall[0]).toMatchObject({ status: 'CANCELLED', search: 'casco' });
  });

  it('indica si la diferencia está por conciliar', async () => {
    api.getTransfers.mockResolvedValue(listResponse([makeTransfer({
      status: 'RECEIVED_WITH_DIFFERENCE', status_display: 'Recibido con diferencia',
      difference: { has_difference: true, resolved: false },
    })]));
    view({ tab: 'enviados' });
    expect(await screen.findByText('Por conciliar')).toBeInTheDocument();
  });

  it('con «Todos» no manda almacén ni ofrece sentido', async () => {
    view({ tab: 'historial', warehouse: { active: null, isAll: true }, roles: ['LOGISTICS_CHIEF'] });
    await screen.findByText('Todavía no hay traslados.');
    expect(api.getTransfers.mock.lastCall[1]).toBeNull();
    expect(screen.queryByLabelText('Mostrar')).not.toBeInTheDocument();
  });
});

describe('enviar', () => {
  const submit = () => screen.getByRole('button', { name: 'Revisar y enviar' });

  async function fill(user, { quantity = '3', destination = String(OBRA_A.id) } = {}) {
    await screen.findByRole('button', { name: 'Revisar y enviar' });
    if (destination) await user.selectOptions(screen.getByLabelText(/almacén de destino/i), destination);
    await user.click(screen.getByRole('combobox', { name: /^ítem/i }));
    await user.click(screen.getByRole('option', { name: /casco blanco/i }));
    await user.type(screen.getByLabelText(/cantidad/i), quantity);
  }
  const confirm = async (user) => {
    await user.click(submit());
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Enviar traslado' }));
  };

  it('rotula el origen, no lo ofrece como destino y carga su stock', async () => {
    view();
    expect(screen.getByText('Cargando almacenes e ítems…')).toBeInTheDocument();
    await screen.findByRole('button', { name: 'Revisar y enviar' });
    expect(screen.getByText(/enviando desde:/i)).toHaveTextContent('Enviando desde: Almacén Central');
    const options = within(screen.getByLabelText(/almacén de destino/i)).getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual(['Seleccione…', DESTINATIONS[1].name, DESTINATIONS[2].name]);
    expect(api.getInventory).toHaveBeenCalledWith({ no_page: true }, CENTRAL.id);
  });

  it('si falla la carga permite reintentar', async () => {
    api.getTransferDestinations.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    const user = view();
    await screen.findByText('No se pudieron cargar los almacenes y los ítems.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByRole('button', { name: 'Revisar y enviar' })).toBeInTheDocument();
  });

  it('avisa si no hay a quién enviar', async () => {
    api.getTransferDestinations.mockResolvedValue({ data: [DESTINATIONS[0]] });
    view();
    expect(await screen.findByText(/no hay ningún otro almacén/i)).toBeInTheDocument();
  });

  it('con «Todos los almacenes» pide elegir uno', async () => {
    const setActive = vi.fn();
    const user = view({
      roles: ['LOGISTICS_CHIEF'],
      warehouse: { active: null, isAll: true, warehouses: [CENTRAL, OBRA_A], setActive },
    });
    expect(screen.getByRole('heading', { level: 2, name: 'Elija un almacén' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: OBRA_A.name }));
    expect(setActive).toHaveBeenCalledWith(OBRA_A.id);
    expect(api.getTransferDestinations).not.toHaveBeenCalled();
  });

  it('valida destino, ítem, cantidad y stock antes de confirmar', async () => {
    const user = view();
    await screen.findByRole('button', { name: 'Revisar y enviar' });
    await user.click(submit());
    expect(screen.getByText('Elija a qué almacén va el material.')).toBeInTheDocument();
    expect(screen.getByText('Seleccione un ítem.')).toBeInTheDocument();
    expect(screen.getByText('La cantidad debe ser mayor que 0.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText(/almacén de destino/i)).toHaveFocus());
    await fill(user, { quantity: '21' });
    await user.click(submit());
    expect(screen.getByText('Stock insuficiente para EPP-001. Disponible: 20, solicitado: 21.')).toBeInTheDocument();
    await user.clear(screen.getByLabelText(/cantidad/i));
    await user.type(screen.getByLabelText(/cantidad/i), '2.5');
    await user.click(submit());
    expect(screen.getByText('La cantidad de UND debe ser un número entero.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.createTransfer).not.toHaveBeenCalled();
  });

  it('un ítem sin disponible no se puede elegir para enviar (SYSPCC-051)', async () => {
    api.getInventory.mockResolvedValue({ data: [{ ...ITEMS[0], available_stock: '0.000' }] });
    const user = view();
    await screen.findByRole('button', { name: 'Revisar y enviar' });
    await user.click(screen.getByRole('combobox', { name: /^ítem/i }));
    expect(screen.getByRole('option', { name: /casco blanco/i })).toHaveAttribute('aria-disabled', 'true');
  });

  it('limita por available_stock aunque las existencias alcancen (SYSPCC-051)', async () => {
    api.getInventory.mockResolvedValue({ data: [{ ...ITEMS[0], available_stock: '2.000' }] });
    const user = view();
    await fill(user, { quantity: '3' });
    expect(screen.getByLabelText(/cantidad/i)).toHaveAccessibleDescription(/Disponible: 2 UND/);
    await user.click(submit());
    expect(screen.getByText('Stock insuficiente para EPP-001. Disponible: 2, solicitado: 3.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.createTransfer).not.toHaveBeenCalled();
  });

  it('no acepta el mismo ítem en dos líneas', async () => {
    const user = view();
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Agregar ítem' }));
    const second = screen.getByRole('group', { name: 'Ítem 2' });
    await user.click(within(second).getByRole('combobox'));
    await user.click(within(second).getByRole('option', { name: /casco/i }));
    await user.type(within(second).getByLabelText(/cantidad/i), '1');
    await user.click(submit());
    expect(screen.getByText('Este ítem ya está en otra línea.')).toBeInTheDocument();
  });

  it('resume, confirma, envía y muestra los números con la guía en PDF', async () => {
    api.createTransfer.mockResolvedValue({ data: makeTransfer() });
    api.downloadTransferGuide.mockReturnValue(new Promise(() => {}));
    const user = view();
    await fill(user);
    await user.click(submit());
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('EPP-001 — Casco blanco: 3 UND');
    expect(within(dialog).getByRole('button', { name: 'Seguir editando' })).toHaveFocus();
    await user.click(within(dialog).getByRole('button', { name: 'Enviar traslado' }));
    const done = await screen.findByRole('heading', { name: 'Traslado enviado' });
    await waitFor(() => expect(done).toHaveFocus());
    expect(done).toHaveAccessibleDescription(/TR-2026-000012.*GR-2026-000345/);
    expect(api.createTransfer).toHaveBeenCalledWith({
      origin: CENTRAL.id, destination: OBRA_A.id, items: [{ inventory: 31, quantity: 3 }],
    });
    expect(screen.getByText('TR-2026-000012')).toBeInTheDocument();
    expect(screen.getByText('GR-2026-000345')).toBeInTheDocument();
    expect(refresh).toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Descargar guía (PDF)' }));
    expect(api.downloadTransferGuide).toHaveBeenCalledWith(12);
    await user.click(screen.getByRole('button', { name: 'Enviar otro traslado' }));
    const destination = await screen.findByLabelText(/almacén de destino/i);
    expect(destination).toHaveValue('');
    await waitFor(() => expect(destination).toHaveFocus());
  });

  it('no envía dos veces mientras la primera sigue en curso', async () => {
    let resolve;
    api.createTransfer.mockReturnValue(new Promise((r) => { resolve = r; }));
    const user = view();
    await fill(user);
    await confirm(user);
    const busy = screen.getByRole('button', { name: 'Enviando…' });
    await user.click(busy);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.createTransfer).toHaveBeenCalledTimes(1);
    resolve({ data: makeTransfer() });
    await screen.findByRole('heading', { name: 'Traslado enviado' });
  });

  it('pone la falta de stock en su línea, conserva lo escrito y vuelve a pedir el stock', async () => {
    api.createTransfer.mockRejectedValue(apiError(409, 'INSUFFICIENT_STOCK', 'Stock insuficiente para EPP-001.', {
      items: [{ inventory: 31, product_code: 'EPP-001', available: '1.000', requested: '3.000' }],
    }));
    const user = view();
    await fill(user);
    await confirm(user);
    const field = await screen.findByLabelText(/cantidad/i);
    await waitFor(() => expect(field).toHaveAttribute('aria-invalid', 'true'));
    expect(field).toHaveAccessibleDescription(/stock insuficiente para epp-001\. disponible: 1, solicitado: 3/i);
    expect(field).toHaveValue('3');
    await waitFor(() => expect(api.getInventory).toHaveBeenCalledTimes(2));
  });

  it.each([
    ['DUPLICATE_TRANSFER', /hace unos segundos/i],
    ['GUIDE_BUSY', /no se pudo generar la guía/i],
    ['TRANSFER_RETRY', /otro registro al mismo tiempo/i],
    ['TRANSFER_SAME_WAREHOUSE', /distinto del de origen/i],
    ['TRANSFER_DESTINATION_INVALID', /solo se puede enviar/i],
    ['TRANSFER_EMPTY', /al menos un ítem/i],
    ['TRANSFER_DUPLICATE_ITEM', /ítem repetido/i],
    ['WAREHOUSE_INACTIVE', /desactivado/i],
  ])('explica el error %s aunque no traiga detalle', async (code, text) => {
    api.createTransfer.mockRejectedValue(apiError(409, code, ''));
    const user = view();
    await fill(user);
    await confirm(user);
    expect((await screen.findAllByText(text)).length).toBeGreaterThan(0);
  });

  it.each([
    [409, 'TRANSFER_RETRY', 'Hubo otro registro a la vez. Intente nuevamente.'],
    [400, 'STOCK_LIMIT_EXCEEDED', 'La cantidad supera el máximo de stock permitido.'],
  ])('%s %s se explica con el detalle del servidor', async (status, code, detail) => {
    api.createTransfer.mockRejectedValue(apiError(status, code, detail));
    const user = view();
    await fill(user);
    await confirm(user);
    expect((await screen.findAllByText(detail)).length).toBeGreaterThan(0);
  });

  it('con detalle del servidor muestra ese texto', async () => {
    api.createTransfer.mockRejectedValue(apiError(409, 'DUPLICATE_TRANSFER', 'Ya lo envió como TR-2026-000011.'));
    const user = view();
    await fill(user);
    await confirm(user);
    expect((await screen.findAllByText('Ya lo envió como TR-2026-000011.')).length).toBeGreaterThan(0);
  });
});

describe('exportar a Excel', () => {
  const exportButton = () => screen.getByRole('button', { name: 'Exportar a Excel' });

  it('en Historial usa los filtros activos y muestra la descarga en curso', async () => {
    api.exportTransfers.mockReturnValue(new Promise(() => {}));
    const user = view({ tab: 'historial&status=CANCELLED' });
    await screen.findByText('Ningún traslado coincide con los filtros.');
    await user.click(exportButton());
    expect(api.exportTransfers).toHaveBeenCalledWith({ status: 'CANCELLED' }, CENTRAL.id);
    expect(exportButton()).toHaveAttribute('aria-disabled', 'true');
    await user.click(exportButton());
    expect(api.exportTransfers).toHaveBeenCalledTimes(1);
  });

  it('en «Diferencias por conciliar» exporta solo las pendientes y avisa si falla', async () => {
    api.exportTransfers.mockRejectedValue(apiError(500, 'X', 'x'));
    const user = view({ tab: 'diferencias', roles: ['LOGISTICS_CHIEF'] });
    await screen.findByText('No hay diferencias por conciliar.');
    await user.click(exportButton());
    expect(api.exportTransfers).toHaveBeenCalledWith({ pending_resolution: 'true', ordering: 'created_at' }, CENTRAL.id);
    expect(await screen.findByText('No se pudo exportar los traslados. Intente nuevamente.')).toBeInTheDocument();
  });

  it('con un rango de fechas al revés no descarga', async () => {
    const user = view({ tab: 'historial&date_from=2026-12-20&date_to=2026-12-01' });
    await user.click(exportButton());
    expect(api.exportTransfers).not.toHaveBeenCalled();
  });
});
