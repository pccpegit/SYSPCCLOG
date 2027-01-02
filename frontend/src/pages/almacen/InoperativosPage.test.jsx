import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import { LOAN_ITEMS, SUMMARY, apiError, listResponse } from '../../test/loanFixtures';
import { makeRecord } from '../../test/outOfServiceFixtures';
import InoperativosPage from './InoperativosPage';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';
import WarehouseSidebar from '../../components/layout/WarehouseSidebar';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const Url = () => <output data-testid="url">{useLocation().search}</output>;

function view({ tab, warehouse, roles = ['CENTRAL_WAREHOUSE'], userId = 7, menu = false, query } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: userId, roles: [] } });
  renderWithProviders(
    <LoanSummaryProvider>
      {menu && <WarehouseSidebar isOpen onClose={() => {}} />}
      <InoperativosPage />
      <Url />
    </LoanSummaryProvider>,
    { route: `/almacen/inoperativos${query ?? (tab ? `?tab=${tab}` : '')}`, warehouse },
  );
  return userEvent.setup();
}

const ALL = { active: null, isAll: true };
const DRILL = makeRecord({
  id: 32, quantity: '1.000', source: 'RETURN', loan_id: 9, worker: { name: 'PRUEBA UNO, Trabajador', position: 'Soldador' },
  inventory: { id: 513, product_code: 'EQ-002', description: 'TALADRO', serial_number: 'SN-9' },
  can_repair: true,
  reason: 'LOST', reason_display: 'Perdido',
});
const WRITTEN_OFF = makeRecord({
  id: 40, status: 'written_off', resolution: 'WRITTEN_OFF', resolved_on: '2026-01-08', resolution_display: 'Dado de baja',
  resolved_by: { id: 2, full_name: 'Jefe Prueba' }, resolution_note: 'Sin arreglo',
  adjustment: { id: 900, movement_number: 'AJU-2026-000123' }, can_repair: false,
});

beforeEach(() => {
  vi.resetAllMocks();
  api.getToolLoanSummary.mockResolvedValue({ data: SUMMARY });
  api.getOutOfService.mockResolvedValue(listResponse([makeRecord(), DRILL]));
  api.getOutOfServiceRecord.mockResolvedValue({ data: makeRecord() });
  api.getInventory.mockResolvedValue({ data: LOAN_ITEMS });
});

const ready = () => screen.findByRole('rowheader', { name: /TL-001/ });
const row = (code) => screen.getByRole('rowheader', { name: new RegExp(code) }).closest('tr');
const lastList = () => api.getOutOfService.mock.calls.at(-1);

describe('list', () => {
  it('asks for the pending ones of the warehouse and shows origin and reason', async () => {
    view();
    await ready();
    expect(api.getOutOfService).toHaveBeenCalledWith({ status: 'open', page: 1, page_size: 25 }, CENTRAL.id);
    expect(within(row('TL-001')).getByText('Desde el estante')).toBeInTheDocument();
    const drill = within(row('EQ-002'));
    expect(drill.getByText('Devolución de PRUEBA UNO, Trabajador')).toBeInTheDocument();
    expect(drill.getByText('Perdido')).toBeInTheDocument();
    expect(drill.getByText('Serie SN-9')).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Almacén' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Resolución')).not.toBeInTheDocument();
  });

  it('keeps the view in the URL and shows how each one ended', async () => {
    const user = view();
    await ready();
    api.getOutOfService.mockResolvedValue(listResponse([WRITTEN_OFF]));
    await user.click(screen.getByRole('tab', { name: 'Resueltos' }));
    expect(screen.getByTestId('url')).toHaveTextContent('?tab=resueltos');
    expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Resueltos');
    await screen.findByText('Ajuste N° AJU-2026-000123');
    const cells = within(row('TL-001'));
    expect(cells.getByText('Dado de baja')).toBeInTheDocument();
    expect(cells.getByText('08/01/2026')).toBeInTheDocument();
    expect(cells.getByText('Jefe Prueba')).toBeInTheDocument();
    expect(cells.getByText('Sin arreglo')).toBeInTheDocument();
    expect(cells.queryByRole('button')).not.toBeInTheDocument();
    expect(lastList()[0]).toMatchObject({ status: 'resolved' });
  });

  it('filters by search, reason and resolution', async () => {
    const user = view({ tab: 'resueltos' });
    await ready();
    await user.selectOptions(screen.getByLabelText('Motivo'), 'LOST');
    await user.selectOptions(screen.getByLabelText('Resolución'), 'WRITTEN_OFF');
    await user.type(screen.getByLabelText('Buscar'), 'amol');
    await waitFor(() => expect(lastList()).toEqual([
      { status: 'resolved', search: 'amol', reason: 'LOST', resolution: 'WRITTEN_OFF', page: 1, page_size: 25 }, CENTRAL.id,
    ]));
    await user.click(screen.getByRole('button', { name: 'Limpiar filtros' }));
    await waitFor(() => expect(lastList()[0]).toEqual({ status: 'resolved', page: 1, page_size: 25 }));
  });

  it('has error with retry and empty states', async () => {
    api.getOutOfService.mockRejectedValueOnce(apiError(500, 'X', 'Falló el servidor.'));
    api.getOutOfService.mockResolvedValue(listResponse([]));
    const user = view();
    await screen.findByText('Falló el servidor.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('No hay inoperativos pendientes.')).toBeInTheDocument();
  });

  it('with «Todos» shows the warehouse, and marking asks to choose one', async () => {
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2, warehouse: { ...ALL, warehouses: [CENTRAL, OBRA_A] } });
    await ready();
    expect(screen.getByRole('columnheader', { name: 'Almacén' })).toBeInTheDocument();
    expect(lastList()[1]).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Marcar inoperativo' }));
    expect(screen.getByRole('heading', { name: 'Elija un almacén' })).toBeInTheDocument();
    expect(api.getInventory).not.toHaveBeenCalled();
  });

  it('a warehouse that cannot be operated has no «Marcar inoperativo»', async () => {
    view({ warehouse: { active: { ...CENTRAL, can_operate: false } } });
    await ready();
    expect(screen.queryByRole('button', { name: 'Marcar inoperativo' })).not.toBeInTheDocument();
  });

  it('is in the «Consultas» menu', async () => {
    view({ menu: true });
    await ready();
    expect(screen.getByRole('link', { name: 'Inoperativos' })).toHaveAttribute('href', '/almacen/inoperativos');
  });
});

describe('who sees each button', () => {
  const buttons = () => within(row('TL-001')).queryAllByRole('button').map((b) => b.textContent.trim());
  const one = (over) => api.getOutOfService.mockResolvedValue(listResponse([makeRecord(over)]));

  it.each([
    ['a warehouse keeper', {}, ['CENTRAL_WAREHOUSE'], 7, ['Reparado'], false],
    ['logistics that can write off', { can_write_off: true }, ['LOGISTICS_CHIEF'], 2, ['Reparado', 'Dar de baja'], false],
    ['the logistics user who reported it', {}, ['LOGISTICS_SUPERVISOR'], 7, ['Reparado'], true],
    ['someone with neither flag', { can_repair: false }, ['LOGISTICS_COORDINATOR'], 2, [], false],
  ])('%s', async (_, over, roles, userId, expected, explained) => {
    one(over);
    view({ roles, userId });
    await ready();
    expect(buttons()).toEqual(expected);
    expect(Boolean(screen.queryByText(/la baja debe aprobarla otro Jefe o Supervisor Logístico/))).toBe(explained);
    if (explained) {
      // Also heard when tabbing to the only button of the row.
      expect(within(row('TL-001')).getByRole('button')).toHaveAccessibleDescription(/otro Jefe o Supervisor Logístico/);
    }
  });
});

async function openMark(user) {
  await user.click(screen.getByRole('button', { name: 'Marcar inoperativo' }));
  const region = screen.getByRole('region', { name: 'Marcar inoperativo' });
  await within(region).findByRole('combobox', { name: /^Ítem/ });
  return within(region);
}
async function pick(user, form, code = 'TL-001') {
  await user.click(form.getByRole('combobox', { name: /^Ítem/ }));
  await user.click(form.getByRole('option', { name: new RegExp(code) }));
}
const qty = (form) => form.getByRole('textbox', { name: /^Cantidad/ });
const note = (form) => form.getByRole('textbox', { name: /^Nota/ });
async function fill(user, form, amount = '2') {
  await pick(user, form);
  await user.type(qty(form), amount);
  await user.selectOptions(form.getByLabelText(/^Motivo/), 'DAMAGED');
  await user.type(note(form), ' Disco roto ');
}
const send = (user, form) => user.click(form.getByRole('button', { name: /Registrar inoperativo|Guardando/ }));

describe('marking', () => {
  it('requires item, quantity, reason and note', async () => {
    const user = view();
    await ready();
    const form = await openMark(user);
    await send(user, form);
    for (const text of ['Seleccione un ítem.', 'La cantidad debe ser mayor que 0.', 'Indique el motivo.', 'Explique qué pasó.']) {
      expect(form.getByText(text)).toBeInTheDocument();
    }
    await waitFor(() => expect(form.getByRole('combobox', { name: /^Ítem/ })).toHaveFocus());
    expect(api.createOutOfService).not.toHaveBeenCalled();
  });

  it('caps by what is available and rejects a future date', async () => {
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form, '4');
    fireEvent.change(form.getByLabelText(/^Fecha/), { target: { value: '2999-01-01' } });
    await send(user, form);
    expect(await form.findByText('La fecha no puede ser futura.')).toBeInTheDocument();
    expect(form.getByText(/Stock insuficiente para TL-001. Disponible: 3/)).toBeInTheDocument();
    expect(api.createOutOfService).not.toHaveBeenCalled();
  });

  it('sends the exact body, then reloads list, stock and counters', async () => {
    api.createOutOfService.mockResolvedValue({ data: makeRecord({ quantity: '2.000' }) });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    const before = [api.getOutOfService, api.getInventory, api.getToolLoanSummary].map((f) => f.mock.calls.length);
    await send(user, form);
    expect(await form.findByText(/Marcado como inoperativo: 2 UND de TL-001/)).toBeInTheDocument();
    expect(api.createOutOfService).toHaveBeenCalledWith(
      expect.objectContaining({ inventory_id: 512, quantity: 2, reason: 'DAMAGED', note: 'Disco roto' }), CENTRAL.id,
    );
    expect(qty(form)).toHaveValue('');
    await waitFor(() => [api.getOutOfService, api.getInventory, api.getToolLoanSummary]
      .forEach((f, i) => expect(f.mock.calls.length).toBeGreaterThan(before[i])));
  });

  it('a serialized item goes one at a time', async () => {
    api.createOutOfService.mockResolvedValue({ data: DRILL });
    const user = view();
    await ready();
    const form = await openMark(user);
    await pick(user, form, 'EQ-002');
    expect(qty(form)).toHaveValue('1');
    expect(qty(form)).toHaveAttribute('readonly');
    expect(form.getByText('N° de serie: SN-9')).toBeInTheDocument();
    await user.selectOptions(form.getByLabelText(/^Motivo/), 'LOST');
    await user.type(note(form), 'x');
    await send(user, form);
    await waitFor(() => expect(api.createOutOfService.mock.calls[0][0]).toMatchObject({ inventory_id: 513, quantity: 1 }));
  });

  it('a double click sends once', async () => {
    api.createOutOfService.mockReturnValue(new Promise(() => {}));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await user.dblClick(form.getByRole('button', { name: 'Registrar inoperativo' }));
    expect(form.getByRole('button', { name: 'Guardando…' })).toHaveAttribute('aria-disabled', 'true');
    expect(api.createOutOfService).toHaveBeenCalledTimes(1);
  });

  it.each([
    [apiError(400, 'INSUFFICIENT_AVAILABLE_STOCK', 'No hay disponible suficiente.', { items: [{ inventory: 512, available: '1.000', quantity: '3.000', loaned: '2.000', unserviceable: '0.000' }] }), /Disponible: 1 \(existencias: 3, prestado: 2\)\./],
    [apiError(400, 'QUANTITY_MUST_BE_INTEGER', 'La cantidad debe ser entera.'), 'La cantidad debe ser entera.'],
    [apiError(409, 'SERIALIZED_ITEM_SINGLE_UNIT', 'Un equipo con serie se registra de a uno.'), 'Un equipo con serie se registra de a uno.'],
    [apiError(400, 'OUT_OF_SERVICE_NOTE_REQUIRED', 'Escriba una nota.'), 'Escriba una nota.'],
    [apiError(403, 'WAREHOUSE_FORBIDDEN', 'No tiene acceso a este almacén.'), 'No tiene acceso a este almacén.'],
    [apiError(429, 'throttled', 'x'), /Demasiadas solicitudes seguidas/],
    [apiError(400, 'VALIDATION', { note: ['La nota es muy corta.'] }), 'La nota es muy corta.'],
  ])('shows the server error and keeps what was typed (%#)', async (error, text) => {
    api.createOutOfService.mockRejectedValue(error);
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await send(user, form);
    expect(await form.findByText(text)).toBeInTheDocument();
    expect(qty(form)).toHaveValue('2');
    expect(note(form)).toHaveValue(' Disco roto ');
  });

  it.each([
    ['QUANTITY_MUST_BE_INTEGER', qty],
    ['SERIALIZED_ITEM_SINGLE_UNIT', qty],
    ['OUT_OF_SERVICE_NOTE_REQUIRED', note],
    ['ITEM_NOT_FOUND', (form) => form.getByRole('combobox', { name: /^Ítem/ })],
  ])('%s goes by its field, once', async (code, field) => {
    api.createOutOfService.mockRejectedValue(apiError(400, code, 'Mensaje del servidor.'));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await send(user, form);
    await waitFor(() => expect(field(form)).toHaveAccessibleDescription(expect.stringContaining('Mensaje del servidor.')));
    expect(field(form)).toHaveAttribute('aria-invalid', 'true');
    expect(form.getAllByText('Mensaje del servidor.')).toHaveLength(1);
  });

  it('an item with stock but nothing available says «Sin disponible»', async () => {
    api.getInventory.mockResolvedValue({
      data: [
        { ...LOAN_ITEMS[0], available_stock: '0.000' },
        { ...LOAN_ITEMS[1], scope_stock: '0.000', available_stock: '0.000' },
      ],
    });
    const user = view();
    await ready();
    const form = await openMark(user);
    await user.click(form.getByRole('combobox', { name: /^Ítem/ }));
    expect(form.getByRole('option', { name: /TL-001/ })).toHaveTextContent('Sin disponible');
    expect(form.getByRole('option', { name: /EQ-002/ })).toHaveTextContent('Sin stock');
  });

  it('a duplicate warns, closes the panel and reloads', async () => {
    api.createOutOfService.mockRejectedValue(apiError(409, 'DUPLICATE_OUT_OF_SERVICE', 'Ya se registró hace unos segundos. Revise «Pendientes».'));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    const calls = api.getOutOfService.mock.calls.length;
    await send(user, form);
    expect(await screen.findByText('Ya se registró hace unos segundos. Revise «Pendientes». La lista se actualizó.')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Marcar inoperativo' })).not.toBeInTheDocument();
    await waitFor(() => expect(api.getOutOfService.mock.calls.length).toBeGreaterThan(calls));
    const again = await openMark(user);
    expect(qty(again)).toHaveValue('');
  });

  it('with no answer it checks, and does not resend what is already there', async () => {
    api.createOutOfService.mockRejectedValue(new Error('Network Error'));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    api.getOutOfService.mockImplementation(async (params) => {
      const sent = api.createOutOfService.mock.calls[0][0];
      return listResponse(params.inventory ? [makeRecord({ quantity: '2.000', note: sent.note, reported_on: sent.reported_on })] : []);
    });
    await send(user, form);
    expect(await form.findByText(/Puede que sí se haya guardado/)).toBeInTheDocument();
    await send(user, form);
    expect(api.createOutOfService).toHaveBeenCalledTimes(1);
    await user.click(form.getByRole('button', { name: 'Ya quedó registrado: limpiar' }));
    expect(qty(form)).toHaveValue('');
  });

  it('with no answer and nothing saved it allows a retry', async () => {
    api.createOutOfService.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValue({ data: makeRecord() });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    api.getOutOfService.mockResolvedValue(listResponse([]));
    await send(user, form);
    expect(await form.findByText(/no se guardó/)).toBeInTheDocument();
    await send(user, form);
    await waitFor(() => expect(api.createOutOfService).toHaveBeenCalledTimes(2));
  });

  it('does not resend while it cannot check', async () => {
    api.createOutOfService.mockRejectedValue(new Error('Network Error'));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    api.getOutOfService.mockRejectedValue(new Error('Network Error'));
    await send(user, form);
    await form.findByText(/No se pudo comprobar/);
    await send(user, form);
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(api.createOutOfService).toHaveBeenCalledTimes(1);
  });

  describe('past midnight', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['Date'] });
      vi.setSystemTime(new Date(2027, 0, 2, 23, 59));
    });
    afterEach(() => vi.useRealTimers());

    it('uses the date of the day it is sent', async () => {
      api.createOutOfService.mockResolvedValue({ data: makeRecord() });
      const user = view();
      await ready();
      const form = await openMark(user);
      await fill(user, form);
      vi.setSystemTime(new Date(2027, 0, 3, 0, 5));
      await send(user, form);
      await waitFor(() => expect(api.createOutOfService.mock.calls[0]?.[0].reported_on).toBe('2027-01-03'));
    });
  });
});

const openRepair = async (user) => {
  await user.click(screen.getByRole('button', { name: /^Marcar como reparado TL-001/ }));
  return within(screen.getByRole('dialog'));
};
const repairBtn = (dialog) => dialog.getByRole('button', { name: /^Marcar como reparado \(|^Marcar como reparado$|Guardando/ });
const noteBox = (dialog) => dialog.getByRole('textbox', { name: /^Nota/ });
const done = (over = {}, remaining = null) => ({
  data: { resolved: makeRecord({ status: 'repaired', resolution: 'REPAIRED', resolution_display: 'Reparado', ...over }), remaining },
});

describe('repair and write-off', () => {
  beforeEach(() => { api.getOutOfService.mockResolvedValue(listResponse([makeRecord({ can_write_off: true })])); });

  it('repairs everything by default and needs a note', async () => {
    api.repairOutOfService.mockResolvedValue(done());
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    expect(dialog.getByLabelText(/^Cantidad/)).toHaveValue('3');
    expect(noteBox(dialog)).toHaveFocus();
    await user.click(repairBtn(dialog));
    expect(dialog.getByText('Escriba qué se reparó.')).toBeInTheDocument();
    await user.type(noteBox(dialog), 'Cambio de carbones');
    const calls = api.getOutOfService.mock.calls.length;
    await user.click(repairBtn(dialog));
    await waitFor(() => expect(api.repairOutOfService).toHaveBeenCalledWith(31, { quantity: 3, note: 'Cambio de carbones' }));
    expect(await screen.findByText('Reparado: 3 UND de TL-001 — AMOLADORA.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText(/Sigue pendiente/)).not.toBeInTheDocument();
    await waitFor(() => expect(api.getOutOfService.mock.calls.length).toBeGreaterThan(calls));
  });

  it('a part says what is left, and never more than the record', async () => {
    api.repairOutOfService.mockResolvedValue(done({ quantity: '1.000' }, makeRecord({ quantity: '2.000' })));
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    await user.clear(dialog.getByLabelText(/^Cantidad/));
    await user.type(dialog.getByLabelText(/^Cantidad/), '4');
    await user.click(repairBtn(dialog));
    expect(dialog.getByText('La cantidad supera lo pendiente en este registro (3). Indique 3 o menos.')).toBeInTheDocument();
    await user.clear(dialog.getByLabelText(/^Cantidad/));
    await user.type(dialog.getByLabelText(/^Cantidad/), '1');
    await user.click(repairBtn(dialog));
    expect(await screen.findByText('Sigue pendiente: 2 UND.')).toBeInTheDocument();
    const summary = screen.getByRole('group', { name: /^Reparado: 1 UND/ });
    expect(summary).toHaveAccessibleDescription(/Vuelve a estar disponible.*Sigue pendiente: 2 UND/);
    await waitFor(() => expect(summary).toHaveFocus());
  });

  it('the write-off explains itself and reports the adjustment', async () => {
    api.writeOffOutOfService.mockResolvedValue({ data: { resolved: WRITTEN_OFF, remaining: null } });
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2 });
    await ready();
    await user.click(screen.getByRole('button', { name: /^Dar de baja TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    expect(screen.getByRole('dialog')).toHaveAccessibleDescription(/reduce las existencias.*kardex como un ajuste.*no se puede deshacer/);
    expect(dialog.getByText('3 UND de TL-001 — AMOLADORA')).toBeInTheDocument();
    await user.type(noteBox(dialog), 'Sin arreglo');
    await user.click(dialog.getByRole('button', { name: /^Dar de baja/ }));
    await waitFor(() => expect(api.writeOffOutOfService).toHaveBeenCalledWith(31, { quantity: 3, note: 'Sin arreglo' }));
    expect(await screen.findByText(/ajuste N° AJU-2026-000123/)).toBeInTheDocument();
    expect(api.repairOutOfService).not.toHaveBeenCalled();
  });

  it('the destructive button names what it removes and repeats the warning', async () => {
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2 });
    await ready();
    await user.click(screen.getByRole('button', { name: /^Dar de baja TL-001 AMOLADORA, 3 UND del .*, Dañado$/ }));
    const dialog = within(screen.getByRole('dialog'));
    expect(noteBox(dialog)).toHaveFocus();
    const submit = dialog.getByRole('button', { name: 'Dar de baja (3 UND)' });
    expect(submit).toHaveAccessibleDescription(/Va a dar de baja 3 UND de TL-001.*No se puede deshacer/);
    await user.clear(dialog.getByLabelText(/^Cantidad/));
    await user.type(dialog.getByLabelText(/^Cantidad/), '2');
    expect(submit).toHaveAccessibleName('Dar de baja (2 UND)');
  });

  it.each([
    [apiError(409, 'OUT_OF_SERVICE_RESOLVED', 'Este registro ya fue resuelto.')],
    [apiError(404, 'OUT_OF_SERVICE_NOT_FOUND', 'Este registro ya fue resuelto.')],
    [apiError(409, 'DUPLICATE_RESOLUTION', 'Este registro ya fue resuelto.')],
  ])('already resolved by someone else: warns, closes and reloads (%#)', async (error) => {
    api.repairOutOfService.mockRejectedValue(error);
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    const calls = api.getOutOfService.mock.calls.length;
    await user.click(repairBtn(dialog));
    expect(await screen.findByText('Este registro ya fue resuelto. La lista se actualizó.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(api.getOutOfService.mock.calls.length).toBeGreaterThan(calls));
  });

  it('drops the «Actualice la pantalla.» of the server, since the list reloads by itself', async () => {
    api.repairOutOfService.mockRejectedValue(apiError(409, 'OUT_OF_SERVICE_RESOLVED', 'Este registro ya fue resuelto. Actualice la pantalla.'));
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    await user.click(repairBtn(dialog));
    expect(await screen.findByText('Este registro ya fue resuelto. La lista se actualizó.')).toBeInTheDocument();
  });

  it('keeps what was typed when another person must approve', async () => {
    api.writeOffOutOfService.mockRejectedValue(apiError(403, 'WRITE_OFF_REQUIRES_OTHER_PERSON', 'La baja debe aprobarla otra persona.'));
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2 });
    await ready();
    await user.click(screen.getByRole('button', { name: /^Dar de baja TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(noteBox(dialog), 'x');
    await user.click(dialog.getByRole('button', { name: /^Dar de baja/ }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('La baja debe aprobarla otra persona.');
    expect(noteBox(dialog)).toHaveValue('x');
    expect(dialog.queryByRole('button', { name: /^Dar de baja/ })).not.toBeInTheDocument();
    // The button that had the focus is gone: «Cerrar» (the footer one) takes it.
    await waitFor(() => expect(dialog.getByText('Cerrar', { selector: 'button' })).toHaveFocus());
    expect(dialog.queryByText(/Va a dar de baja/)).not.toBeInTheDocument();
  });

  const writeOff = async (user) => {
    await user.click(screen.getByRole('button', { name: /^Dar de baja TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(noteBox(dialog), 'x');
    await user.click(dialog.getByRole('button', { name: /^Dar de baja/ }));
    return dialog;
  };

  it('a role that cannot write off gets the message and no second send', async () => {
    api.writeOffOutOfService.mockRejectedValue(apiError(403, 'WRITE_OFF_FORBIDDEN', 'Solo Logística puede dar de baja.'));
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2 });
    await ready();
    const dialog = await writeOff(user);
    expect(await dialog.findByRole('alert')).toHaveTextContent('Solo Logística puede dar de baja.');
    expect(dialog.queryByRole('button', { name: /^Dar de baja/ })).not.toBeInTheDocument();
    // The button that had the focus is gone: «Cerrar» (the footer one) takes it.
    await waitFor(() => expect(dialog.getByText('Cerrar', { selector: 'button' })).toHaveFocus());
    expect(dialog.queryByText(/Va a dar de baja/)).not.toBeInTheDocument();
  });

  it('a busy write-off can be repeated in a few seconds', async () => {
    api.writeOffOutOfService.mockRejectedValueOnce(apiError(409, 'WRITE_OFF_BUSY', 'Hubo un choque. Puede volver a intentarlo en unos segundos.'))
      .mockResolvedValue({ data: { resolved: WRITTEN_OFF, remaining: null } });
    const user = view({ roles: ['LOGISTICS_CHIEF'], userId: 2 });
    await ready();
    const dialog = await writeOff(user);
    expect(await dialog.findByRole('alert')).toHaveTextContent('Puede volver a intentarlo en unos segundos.');
    await user.click(dialog.getByRole('button', { name: /^Dar de baja/ }));
    await waitFor(() => expect(api.writeOffOutOfService).toHaveBeenCalledTimes(2));
  });

  it('someone resolved a part: the message goes by the quantity and the pending amount is updated', async () => {
    api.repairOutOfService.mockRejectedValueOnce(apiError(400, 'QUANTITY_EXCEEDS_RECORD', 'Solo quedan 1 pendientes.'))
      .mockResolvedValue(done({ id: 99, quantity: '1.000' }));
    api.getOutOfServiceRecord.mockResolvedValue({ data: makeRecord({ quantity: '1.000' }) });
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    await user.click(repairBtn(dialog));
    expect(await dialog.findByText(/Pendiente: 1 UND/)).toBeInTheDocument();
    const field = dialog.getByLabelText(/^Cantidad/);
    expect(field).toHaveAccessibleDescription(expect.stringContaining('Solo quedan 1 pendientes.'));
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(dialog.queryByRole('alert')).not.toBeInTheDocument();
    expect(noteBox(dialog)).toHaveValue('x');
    await user.clear(field);
    await user.type(field, '1');
    await user.click(repairBtn(dialog));
    await waitFor(() => expect(api.repairOutOfService).toHaveBeenLastCalledWith(31, { quantity: 1, note: 'x' }));
  });

  it.each([
    ['QUANTITY_MUST_BE_INTEGER', /^Cantidad/],
    ['SERIALIZED_ITEM_SINGLE_UNIT', /^Cantidad/],
    ['OUT_OF_SERVICE_NOTE_REQUIRED', /^Nota/],
  ])('%s goes by its field', async (code, label) => {
    api.repairOutOfService.mockRejectedValue(apiError(400, code, 'Mensaje del servidor.'));
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    await user.click(repairBtn(dialog));
    await waitFor(() => expect(dialog.getByLabelText(label)).toHaveAccessibleDescription(expect.stringContaining('Mensaje del servidor.')));
    expect(dialog.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('after a partial resolution the original row stays, with what is left', async () => {
    api.repairOutOfService.mockResolvedValue(done({ id: 99, quantity: '1.000' }, makeRecord({ quantity: '2.000' })));
    const user = view();
    await ready();
    const dialog = await openRepair(user);
    await user.type(noteBox(dialog), 'x');
    await user.clear(dialog.getByLabelText(/^Cantidad/));
    await user.type(dialog.getByLabelText(/^Cantidad/), '1');
    api.getOutOfService.mockResolvedValue(listResponse([makeRecord({ quantity: '2.000' })]));
    await user.click(repairBtn(dialog));
    expect(await screen.findByText('Reparado: 1 UND de TL-001 — AMOLADORA.')).toBeInTheDocument();
    await waitFor(() => expect(within(row('TL-001')).getByText('2 UND')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: /^Marcar como reparado TL-001 AMOLADORA, 2 UND/ })).toBeInTheDocument();
  });

  describe('with no answer', () => {
    const attempt = async (user) => {
      const dialog = await openRepair(user);
      await user.type(noteBox(dialog), 'x');
      await user.click(repairBtn(dialog));
      return dialog;
    };
    beforeEach(() => { api.repairOutOfService.mockRejectedValue(new Error('Network Error')); });

    it('does not offer to send again what was saved', async () => {
      api.getOutOfServiceRecord.mockResolvedValue({ data: makeRecord({ quantity: '2.000' }) });
      const user = view();
      await ready();
      const dialog = await attempt(user);
      expect(await dialog.findByText(/Puede que sí se haya registrado/)).toBeInTheDocument();
      expect(dialog.queryByRole('button', { name: /^Marcar como reparado/ })).not.toBeInTheDocument();
      expect(api.getOutOfServiceRecord).toHaveBeenCalledWith(31);
    });

    it('allows a retry when nothing changed', async () => {
      const user = view();
      await ready();
      const dialog = await attempt(user);
      expect(await dialog.findByText(/no se registró/)).toBeInTheDocument();
      await user.click(repairBtn(dialog));
      await waitFor(() => expect(api.repairOutOfService).toHaveBeenCalledTimes(2));
    });

    it('does not resend while it cannot check', async () => {
      api.getOutOfServiceRecord.mockRejectedValue(new Error('Network Error'));
      const user = view();
      await ready();
      const dialog = await attempt(user);
      await dialog.findByText(/No se pudo comprobar/);
      await user.click(repairBtn(dialog));
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(api.repairOutOfService).toHaveBeenCalledTimes(1);
    });
  });
});

describe('«Todos los almacenes»', () => {
  const all = { ...ALL, warehouses: [CENTRAL, OBRA_A] };

  it('takes the focus to the explanation and remembers the panel for after choosing', async () => {
    const user = view({ warehouse: all });
    await ready();
    await user.click(screen.getByRole('button', { name: 'Marcar inoperativo' }));
    const region = screen.getByRole('region', { name: 'Marcar inoperativo' });
    await waitFor(() => expect(region).toHaveFocus());
    expect(screen.getByTestId('url')).toHaveTextContent('marcar=1');
    await user.click(screen.getByRole('tab', { name: 'Resueltos' }));
    expect(screen.getByTestId('url')).toHaveTextContent('tab=resueltos&marcar=1');
    await user.click(screen.getByRole('button', { name: 'Marcar inoperativo' }));
    expect(screen.getByTestId('url')).not.toHaveTextContent('marcar');
  });

  it('opens the form again once there is a warehouse', async () => {
    view({ query: '?marcar=1' });
    const region = await screen.findByRole('region', { name: 'Marcar inoperativo' });
    await waitFor(() => expect(within(region).getByRole('heading', { name: 'Marcar inoperativo' })).toHaveFocus());
    expect(screen.getByTestId('url')).not.toHaveTextContent('marcar');
  });
});

describe('a lost item that turns up («Recuperado»)', () => {
  const LOST = makeRecord({ reason: 'LOST', reason_display: 'Perdido', quantity: '2.000' });
  const recovered = makeRecord({
    id: 99, reason: 'LOST', reason_display: 'Perdido', quantity: '2.000', status: 'repaired', resolution: 'REPAIRED',
    resolution_display: 'Recuperado', resolved_on: '2026-01-09', resolved_by: { id: 7, full_name: 'Almacenero Prueba' },
    resolution_note: 'Estaba en otra caja',
  });
  const open = async (user) => {
    await user.click(screen.getByRole('button', { name: /^Marcar como recuperado TL-001/ }));
    return within(screen.getByRole('dialog', { name: 'Marcar como recuperado' }));
  };

  it('says «Recuperado» on the row and in the dialog, and sends the repair', async () => {
    api.getOutOfService.mockResolvedValue(listResponse([LOST]));
    api.repairOutOfService.mockResolvedValue({ data: { resolved: recovered, remaining: null } });
    const user = view();
    await ready();
    expect(within(row('TL-001')).getByRole('button', { name: /recuperado/ })).toHaveTextContent('Recuperado');
    expect(screen.queryByRole('button', { name: /reparado/i })).not.toBeInTheDocument();
    const dialog = await open(user);
    expect(screen.getByRole('dialog')).toHaveAccessibleDescription('Lo recuperado vuelve a estar disponible.');
    expect(noteBox(dialog)).toHaveAccessibleName('Nota de la recuperación');
    expect(noteBox(dialog)).toHaveAccessibleDescription('Explique dónde o cómo apareció.');
    await user.click(dialog.getByRole('button', { name: 'Marcar como recuperado (2 UND)' }));
    expect(dialog.getByText('Escriba dónde o cómo apareció.')).toBeInTheDocument();
    expect(api.repairOutOfService).not.toHaveBeenCalled();
    await user.type(noteBox(dialog), 'Estaba en otra caja');
    await user.click(dialog.getByRole('button', { name: 'Marcar como recuperado (2 UND)' }));
    await waitFor(() => expect(api.repairOutOfService).toHaveBeenCalledWith(31, { quantity: 2, note: 'Estaba en otra caja' }));
    expect(await screen.findByText('Recuperado: 2 UND de TL-001 — AMOLADORA.')).toBeInTheDocument();
    expect(screen.getByText('Recuperación registrada.')).toBeInTheDocument();
  });

  it('a damaged one is still «Reparado»', async () => {
    api.getOutOfService.mockResolvedValue(listResponse([makeRecord()]));
    api.repairOutOfService.mockResolvedValue(done());
    const user = view();
    await ready();
    expect(screen.queryByRole('button', { name: /recuperado/i })).not.toBeInTheDocument();
    const dialog = await openRepair(user);
    expect(screen.getByRole('dialog', { name: 'Marcar como reparado' })).toBeInTheDocument();
    await user.type(noteBox(dialog), 'x');
    await user.click(repairBtn(dialog));
    expect(await screen.findByText('Reparado: 3 UND de TL-001 — AMOLADORA.')).toBeInTheDocument();
    expect(screen.getByText('Reparación registrada.')).toBeInTheDocument();
  });

  it('«Resueltos» shows the label of the server, and the filter names both', async () => {
    api.getOutOfService.mockResolvedValue(listResponse([recovered]));
    view({ tab: 'resueltos' });
    await ready();
    expect(within(row('TL-001')).getByText('Recuperado')).toBeInTheDocument();
    expect(within(row('TL-001')).queryByText('Reparado')).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Reparado o recuperado' })).toHaveValue('REPAIRED');
  });
});

describe('stale answers', () => {
  it('a late answer of the previous view is ignored', async () => {
    let late;
    api.getOutOfService.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    api.getOutOfService.mockResolvedValue(listResponse([WRITTEN_OFF]));
    const user = view();
    await user.click(screen.getByRole('tab', { name: 'Resueltos' }));
    await screen.findByText('Dado de baja', { selector: 'span' });
    await act(async () => late(listResponse([DRILL])));
    expect(screen.queryByRole('rowheader', { name: /EQ-002/ })).not.toBeInTheDocument();
  });
});
