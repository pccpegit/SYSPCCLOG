// SYSPCC-054 (QA) — gaps of the «Inoperativos» screen. All data is synthetic.
import { useState } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL, OBRA_A, makeWarehouseContext } from '../../test/warehouseFixtures';
import {
  LOAN_ITEMS, SUMMARY, apiError, listResponse, makeLoan,
} from '../../test/loanFixtures';
import { makeRecord } from '../../test/outOfServiceFixtures';
import InoperativosPage from './InoperativosPage';
import PrestamosPage from './PrestamosPage';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';
import { ActiveWarehouseContext } from '../../context/contexts';
import { ToastProvider } from '../../context/ToastContext';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const CHIEF = { roles: ['LOGISTICS_CHIEF'], userId: 2 };
const ALL = { active: null, isAll: true, warehouses: [CENTRAL, OBRA_A] };
const METERS = {
  id: 514, product_code: 'MT-001', description: 'CABLE', unit: 'M', scope_stock: '10.000', available_stock: '10.000', serial_number: '',
};
const RESOLVED = makeRecord({
  id: 40, status: 'written_off', resolution: 'WRITTEN_OFF', resolution_display: 'Dado de baja', resolved_on: '2026-01-08',
  resolved_by: { id: 2, full_name: 'Jefe Prueba' }, resolution_note: 'x', quantity: '1.000',
  adjustment: { id: 900, movement_number: 'AJU-2026-000123' }, can_repair: false,
});

function auth({ roles = ['CENTRAL_WAREHOUSE'], userId = 7 } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: userId, roles: [] } });
}

function view({ warehouse, query = '', ...who } = {}) {
  auth(who);
  renderWithProviders(
    <LoanSummaryProvider><InoperativosPage /></LoanSummaryProvider>,
    { route: `/almacen/inoperativos${query}`, warehouse },
  );
  return userEvent.setup();
}

beforeEach(() => {
  vi.resetAllMocks();
  api.getToolLoanSummary.mockResolvedValue({ data: SUMMARY });
  api.getOutOfService.mockResolvedValue(listResponse([makeRecord({ can_write_off: true })]));
  api.getOutOfServiceRecord.mockResolvedValue({ data: makeRecord() });
  api.getInventory.mockResolvedValue({ data: [...LOAN_ITEMS, METERS] });
});

const ready = () => screen.findByRole('rowheader', { name: /TL-001/ });
const lastList = () => api.getOutOfService.mock.calls.at(-1);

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
const qty = (scope) => scope.getByRole('textbox', { name: /^Cantidad/ });
const note = (scope) => scope.getByRole('textbox', { name: /^Nota/ });
async function fill(user, form, { code = 'TL-001', amount = '2', text = 'Disco roto' } = {}) {
  await pick(user, form, code);
  await user.type(qty(form), amount);
  await user.selectOptions(form.getByLabelText(/^Motivo/), 'DAMAGED');
  await user.type(note(form), text);
}
const send = (user, form) => user.click(form.getByRole('button', { name: /Registrar inoperativo|Guardando/ }));

const openWriteOff = async (user) => {
  await user.click(screen.getByRole('button', { name: /^Dar de baja TL-001/ }));
  return within(screen.getByRole('dialog'));
};
const confirm = (dialog) => dialog.getByRole('button', { name: /^Dar de baja|Guardando/ });
async function writeOff(user, text = 'Sin arreglo') {
  const dialog = await openWriteOff(user);
  await user.type(note(dialog), text);
  await user.click(confirm(dialog));
  return dialog;
}

// ---------------------------------------------------------------------------
// Marking
// ---------------------------------------------------------------------------

describe('marking', () => {
  it('sends exactly the fields of the contract, with today when no date is chosen', async () => {
    api.createOutOfService.mockResolvedValue({ data: makeRecord() });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    const today = form.getByLabelText(/^Fecha/).value;
    await send(user, form);
    await waitFor(() => expect(api.createOutOfService).toHaveBeenCalledTimes(1));
    expect(api.createOutOfService.mock.calls[0]).toStrictEqual([
      { inventory_id: 512, quantity: 2, reason: 'DAMAGED', note: 'Disco roto', reported_on: today },
      CENTRAL.id,
    ]);
  });

  it.each([
    ['TL-001', '1.5', false],
    ['MT-001', '2.25', true],
  ])('a fraction of %s (%s) is accepted only for a measured unit', async (code, amount, accepted) => {
    api.createOutOfService.mockResolvedValue({ data: makeRecord() });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form, { code, amount });
    await send(user, form);
    if (accepted) {
      await waitFor(() => expect(api.createOutOfService.mock.calls[0][0].quantity).toBe(2.25));
    } else {
      expect(qty(form)).toHaveAttribute('aria-invalid', 'true');
      expect(api.createOutOfService).not.toHaveBeenCalled();
    }
  });

  it('a note of only spaces is no note', async () => {
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form, { text: '    ' });
    await send(user, form);
    expect(form.getByText('Explique qué pasó.')).toBeInTheDocument();
    await waitFor(() => expect(note(form)).toHaveFocus());
    expect(api.createOutOfService).not.toHaveBeenCalled();
  });

  it.each([
    ['quantity', qty],
    ['reason', (form) => form.getByLabelText(/^Motivo/)],
    ['reported_on', (form) => form.getByLabelText(/^Fecha/)],
    ['inventory_id', (form) => form.getByRole('combobox', { name: /^Ítem/ })],
  ])('a field error of «%s» goes by its field', async (field, control) => {
    api.createOutOfService.mockRejectedValue(apiError(400, 'invalid', { [field]: ['Dato rechazado.'] }));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await send(user, form);
    await waitFor(() => expect(control(form)).toHaveAccessibleDescription(expect.stringContaining('Dato rechazado.')));
    expect(control(form)).toHaveAttribute('aria-invalid', 'true');
    await waitFor(() => expect(control(form)).toHaveFocus());
  });

  it('a warehouse error is announced', async () => {
    api.createOutOfService.mockRejectedValue(apiError(400, 'WAREHOUSE_INACTIVE', 'El almacén está inactivo.'));
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await send(user, form);
    expect(await form.findByRole('alert')).toHaveTextContent('El almacén está inactivo.');
  });

  it('after a 500 it checks the pending list: an equal one from a return or by another person does not count', async () => {
    api.createOutOfService.mockRejectedValueOnce(apiError(500, '', 'x')).mockResolvedValue({ data: makeRecord() });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    api.getOutOfService.mockImplementation(async (params) => {
      const sent = api.createOutOfService.mock.calls[0]?.[0];
      if (!params.inventory || !sent) return listResponse([makeRecord()]);
      const twin = { quantity: '2.000', note: sent.note, reported_on: sent.reported_on };
      return listResponse([
        makeRecord({ ...twin, id: 50, source: 'RETURN' }),
        makeRecord({ ...twin, id: 51, reported_by: { id: 99, full_name: 'Otro Prueba' } }),
      ]);
    });
    await send(user, form);
    expect(await form.findByText(/no se guardó/)).toBeInTheDocument();
    expect(api.getOutOfService).toHaveBeenCalledWith({ status: 'open', inventory: 512, page_size: 100 }, CENTRAL.id);
    await send(user, form);
    await waitFor(() => expect(api.createOutOfService).toHaveBeenCalledTimes(2));
  });

  it('«Es otro» lets a real second one be registered', async () => {
    api.createOutOfService.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValue({ data: makeRecord() });
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    api.getOutOfService.mockImplementation(async (params) => {
      const sent = api.createOutOfService.mock.calls[0]?.[0];
      return listResponse(params.inventory && sent
        ? [makeRecord({ quantity: '2.000', note: sent.note, reported_on: sent.reported_on })]
        : [makeRecord()]);
    });
    await send(user, form);
    await form.findByText(/Puede que sí se haya guardado/);
    await user.click(form.getByRole('button', { name: 'Es otro: permitir registrarlo' }));
    await send(user, form);
    await waitFor(() => expect(api.createOutOfService).toHaveBeenCalledTimes(2));
  });

  it('closing the panel keeps what was typed and returns the focus to its button', async () => {
    const user = view();
    await ready();
    const form = await openMark(user);
    await fill(user, form);
    await user.click(form.getByRole('button', { name: 'Cerrar' }));
    const opener = screen.getByRole('button', { name: 'Marcar inoperativo' });
    await waitFor(() => expect(opener).toHaveFocus());
    expect(opener).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('region', { name: 'Marcar inoperativo' })).not.toBeInTheDocument();
    const again = await openMark(user);
    expect(note(again)).toHaveValue('Disco roto');
    expect(qty(again)).toHaveValue('2');
  });

  it('asks the stock again after a resolution made with the panel open', async () => {
    api.repairOutOfService.mockResolvedValue({
      data: { resolved: makeRecord({ status: 'repaired', resolution_display: 'Reparado' }), remaining: null },
    });
    const user = view();
    await ready();
    const form = await openMark(user);
    await pick(user, form);
    expect(form.getByText(/Disponible: 3 UND/)).toBeInTheDocument();
    api.getInventory.mockResolvedValue({ data: [{ ...LOAN_ITEMS[0], available_stock: '6.000' }] });
    const counters = api.getToolLoanSummary.mock.calls.length;
    await user.click(screen.getByRole('button', { name: /^Marcar como reparado TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(note(dialog), 'x');
    await user.click(dialog.getByRole('button', { name: /^Marcar como reparado \(/ }));
    expect(await form.findByText(/Disponible: 6 UND/)).toBeInTheDocument();
    await waitFor(() => expect(api.getToolLoanSummary.mock.calls.length).toBeGreaterThan(counters));
  });
});

// ---------------------------------------------------------------------------
// Write-off
// ---------------------------------------------------------------------------

describe('a write-off is never sent without its confirmation', () => {
  it('neither by opening, cancelling, Escape, nor Enter without a note; the focus returns to the row', async () => {
    const user = view(CHIEF);
    await ready();
    const opener = screen.getByRole('button', { name: /^Dar de baja TL-001/ });

    let dialog = await openWriteOff(user);
    expect(note(dialog)).toHaveFocus();
    await user.click(dialog.getByRole('button', { name: 'Cancelar' }));
    await waitFor(() => expect(opener).toHaveFocus());

    dialog = await openWriteOff(user);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(opener).toHaveFocus());

    dialog = await openWriteOff(user);
    await user.type(qty(dialog), '{Enter}');
    expect(dialog.getByText('Escriba por qué se da de baja.')).toBeInTheDocument();
    await user.type(note(dialog), '   ');
    await user.click(confirm(dialog));
    expect(api.writeOffOutOfService).not.toHaveBeenCalled();
  });

  it('a double click sends once, and it cannot be closed while sending', async () => {
    api.writeOffOutOfService.mockReturnValue(new Promise(() => {}));
    const user = view(CHIEF);
    await ready();
    const dialog = await openWriteOff(user);
    await user.type(note(dialog), 'x');
    await user.dblClick(confirm(dialog));
    await user.keyboard('{Escape}');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Cancelar' })).toBeDisabled();
    expect(api.writeOffOutOfService).toHaveBeenCalledTimes(1);
  });

  it('a partial one says what was written off and what is left, and takes the focus', async () => {
    api.writeOffOutOfService.mockResolvedValue({
      data: { resolved: RESOLVED, remaining: makeRecord({ quantity: '2.000' }) },
    });
    const user = view(CHIEF);
    await ready();
    const dialog = await openWriteOff(user);
    await user.clear(qty(dialog));
    await user.type(qty(dialog), '1');
    await user.type(note(dialog), 'Sin arreglo');
    const counters = api.getToolLoanSummary.mock.calls.length;
    await user.click(dialog.getByRole('button', { name: 'Dar de baja (1 UND)' }));
    const summary = await screen.findByRole('group', { name: /^Dado de baja: 1 UND de TL-001/ });
    expect(api.writeOffOutOfService).toHaveBeenCalledWith(31, { quantity: 1, note: 'Sin arreglo' });
    expect(summary).toHaveAccessibleDescription(/ajuste N° AJU-2026-000123.*Sigue pendiente: 2 UND/);
    await waitFor(() => expect(summary).toHaveFocus());
    expect(screen.getByText('Baja registrada.')).toBeInTheDocument();
    await waitFor(() => expect(api.getToolLoanSummary.mock.calls.length).toBeGreaterThan(counters));

    await user.click(within(summary).getByRole('button', { name: 'Cerrar aviso' }));
    await waitFor(() => expect(screen.getByRole('tabpanel')).toHaveFocus());
  });

  it('429 is announced and can be sent again', async () => {
    api.writeOffOutOfService.mockRejectedValue(apiError(429, 'throttled', 'x'));
    const user = view(CHIEF);
    await ready();
    const dialog = await writeOff(user);
    expect(await dialog.findByRole('alert')).toHaveTextContent(/Demasiadas solicitudes seguidas/);
    await user.click(confirm(dialog));
    await waitFor(() => expect(api.writeOffOutOfService).toHaveBeenCalledTimes(2));
    expect(api.getOutOfServiceRecord).not.toHaveBeenCalled();
  });

  it('a 500 that did save it is not offered again', async () => {
    api.writeOffOutOfService.mockRejectedValue(apiError(500, '', 'x'));
    api.getOutOfServiceRecord.mockResolvedValue({ data: RESOLVED });
    const user = view(CHIEF);
    await ready();
    const dialog = await writeOff(user);
    expect(await dialog.findByText(/El registro ya figura resuelto/)).toBeInTheDocument();
    expect(dialog.queryByRole('button', { name: /^Dar de baja/ })).not.toBeInTheDocument();
    await waitFor(() => expect(dialog.getByText('Cerrar', { selector: 'button' })).toHaveFocus());
    expect(api.writeOffOutOfService).toHaveBeenCalledTimes(1);
  });

  it('with no network it is checked again before a second send, which is dropped if already done', async () => {
    api.writeOffOutOfService.mockRejectedValue(new Error('Network Error'));
    api.getOutOfServiceRecord.mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValue({ data: makeRecord({ quantity: '2.000' }) });
    const user = view(CHIEF);
    await ready();
    const dialog = await writeOff(user);
    await dialog.findByText(/No se pudo comprobar/);
    await user.click(confirm(dialog));
    expect(await dialog.findByText(/Puede que sí se haya registrado: ahora lo pendiente es 2 UND/)).toBeInTheDocument();
    expect(api.writeOffOutOfService).toHaveBeenCalledTimes(1);
  });

  it('a record that disappeared while checking closes the dialog', async () => {
    api.writeOffOutOfService.mockRejectedValue(new Error('Network Error'));
    api.getOutOfServiceRecord.mockRejectedValue(apiError(404, 'OUT_OF_SERVICE_NOT_FOUND', 'No se encontró el registro.'));
    const user = view(CHIEF);
    await ready();
    await writeOff(user);
    expect(await screen.findByText('No se encontró el registro. La lista se actualizó.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('someone resolved the rest while the quantity was being corrected: closes with the warning', async () => {
    api.writeOffOutOfService.mockRejectedValue(apiError(400, 'QUANTITY_EXCEEDS_RECORD', 'Quedan menos.'));
    api.getOutOfServiceRecord.mockResolvedValue({ data: RESOLVED });
    const user = view(CHIEF);
    await ready();
    await writeOff(user);
    expect(await screen.findByText('Este registro ya fue resuelto. La lista se actualizó.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('serialized equipment goes whole', async () => {
    api.getOutOfService.mockResolvedValue(listResponse([makeRecord({
      can_write_off: true, quantity: '1.000', inventory: { serial_number: 'SN-9' },
    })]));
    const user = view(CHIEF);
    await ready();
    const dialog = await openWriteOff(user);
    expect(qty(dialog)).toHaveValue('1');
    expect(qty(dialog)).toHaveAttribute('readonly');
    expect(qty(dialog)).toHaveAccessibleDescription('Equipo con serie: va completo.');
  });
});

// ---------------------------------------------------------------------------
// Lists
// ---------------------------------------------------------------------------

describe('lists', () => {
  const page = (rows, count) => ({ data: { results: rows, count } });

  it('pages through the records and goes back to the first page when a filter changes', async () => {
    api.getOutOfService.mockResolvedValue(page([makeRecord()], 60));
    const user = view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'Siguiente' }));
    await waitFor(() => expect(lastList()[0]).toMatchObject({ page: 2, page_size: 25 }));
    await user.selectOptions(screen.getByLabelText('Motivo'), 'DAMAGED');
    await waitFor(() => expect(lastList()[0]).toMatchObject({ page: 1, reason: 'DAMAGED' }));
  });

  it('a page that emptied after resolving goes back to the first one', async () => {
    api.getOutOfService.mockImplementation(async (params) => {
      if (params.page > 1) throw apiError(404, 'not_found', 'Página no válida.');
      return page([makeRecord()], 60);
    });
    const user = view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'Siguiente' }));
    await waitFor(() => expect(api.getOutOfService.mock.calls.some(([p]) => p.page === 2)).toBe(true));
    await waitFor(() => expect(lastList()[0].page).toBe(1));
    expect(await ready()).toBeInTheDocument();
    expect(screen.queryByText('Página no válida.')).not.toBeInTheDocument();
  });

  it('a late answer of the previous filter is ignored', async () => {
    const user = view();
    await ready();
    let late;
    api.getOutOfService.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    await user.selectOptions(screen.getByLabelText('Motivo'), 'LOST');
    await waitFor(() => expect(lastList()[0].reason).toBe('LOST'));
    api.getOutOfService.mockResolvedValue(listResponse([makeRecord({ inventory: { product_code: 'NEW-001' } })]));
    await user.selectOptions(screen.getByLabelText('Motivo'), 'DAMAGED');
    await screen.findByRole('rowheader', { name: /NEW-001/ });
    await act(async () => late(listResponse([makeRecord({ inventory: { product_code: 'OLD-001' } })])));
    expect(screen.queryByRole('rowheader', { name: /OLD-001/ })).not.toBeInTheDocument();
    expect(screen.getByRole('rowheader', { name: /NEW-001/ })).toBeInTheDocument();
  });

  it('a late answer of the previous warehouse is ignored', async () => {
    auth(CHIEF);
    let late;
    api.getOutOfService.mockImplementation((_params, warehouseId) => (warehouseId === CENTRAL.id
      ? new Promise((resolve) => { late = resolve; })
      : Promise.resolve(listResponse([makeRecord({ inventory: { product_code: 'OBRA-001' } })]))));
    function Switchable() {
      const [active, setActive] = useState(CENTRAL);
      return (
        <ActiveWarehouseContext.Provider value={makeWarehouseContext({ active, warehouses: [CENTRAL, OBRA_A] })}>
          <button type="button" onClick={() => setActive(OBRA_A)}>cambiar de almacén</button>
          <LoanSummaryProvider><InoperativosPage /></LoanSummaryProvider>
        </ActiveWarehouseContext.Provider>
      );
    }
    const user = userEvent.setup();
    render(<ToastProvider><MemoryRouter><Switchable /></MemoryRouter></ToastProvider>);
    await waitFor(() => expect(late).toBeDefined());
    await user.click(screen.getByRole('button', { name: 'cambiar de almacén' }));
    await screen.findByRole('rowheader', { name: /OBRA-001/ });
    await act(async () => late(listResponse([makeRecord({ inventory: { product_code: 'CEN-001' } })])));
    expect(screen.queryByRole('rowheader', { name: /CEN-001/ })).not.toBeInTheDocument();
  });

  it('with «Todos» each row names its warehouse and the actions follow the flags of the server', async () => {
    api.getOutOfService.mockResolvedValue(listResponse([
      makeRecord({ id: 1, can_write_off: true }),
      makeRecord({
        id: 2, can_repair: false, warehouse: { id: 2, name: 'Almacén Obra Alfa' }, inventory: { product_code: 'TL-009' },
      }),
    ]));
    view({ ...CHIEF, warehouse: ALL });
    await ready();
    const first = within(screen.getByRole('rowheader', { name: /TL-001/ }).closest('tr'));
    const second = within(screen.getByRole('rowheader', { name: /TL-009/ }).closest('tr'));
    expect(first.getByText('Almacén Central')).toBeInTheDocument();
    expect(first.getAllByRole('button')).toHaveLength(2);
    expect(second.getByText('Almacén Obra Alfa')).toBeInTheDocument();
    expect(second.queryByRole('button')).not.toBeInTheDocument();
  });

  it.each([
    ['?tab=resueltos', 'Todavía no hay registros resueltos.'],
    ['', 'No hay inoperativos pendientes.'],
  ])('empty view (%s), with and without filters', async (query, empty) => {
    api.getOutOfService.mockResolvedValue(listResponse([]));
    const user = view({ query });
    expect(await screen.findByText(empty)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Motivo'), 'LOST');
    expect(await screen.findByText('Ningún registro coincide con los filtros.')).toBeInTheDocument();
  });

  it('the tabs move with the arrows', async () => {
    const user = view();
    await ready();
    const pending = screen.getByRole('tab', { name: 'Pendientes' });
    expect(screen.getByRole('tablist', { name: 'Vistas de inoperativos' })).toBeInTheDocument();
    act(() => pending.focus());
    await user.keyboard('{ArrowRight}');
    const resolved = screen.getByRole('tab', { name: 'Resueltos' });
    expect(resolved).toHaveFocus();
    expect(resolved).toHaveAttribute('aria-selected', 'true');
    expect(pending).toHaveAttribute('tabindex', '-1');
    await waitFor(() => expect(lastList()[0].status).toBe('resolved'));
  });
});

// ---------------------------------------------------------------------------
// From «Préstamos»
// ---------------------------------------------------------------------------

describe('from «Préstamos»', () => {
  it('the warning of a damaged return leads to the pending records', async () => {
    auth();
    api.getToolLoans.mockResolvedValue(listResponse([makeLoan()]));
    api.returnToolLoans.mockResolvedValue({
      data: { returns: [{ id: 1 }], loans: [], out_of_service: [makeRecord({ source: 'RETURN' })] },
    });
    const user = userEvent.setup();
    renderWithProviders(
      <LoanSummaryProvider>
        <Routes>
          <Route path="/almacen/prestamos" element={<PrestamosPage />} />
          <Route path="/almacen/inoperativos" element={<InoperativosPage />} />
        </Routes>
      </LoanSummaryProvider>,
      { route: '/almacen/prestamos' },
    );
    await user.click(await screen.findByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: /^Devolver/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.selectOptions(dialog.getByLabelText(/Condición/), 'DAMAGED');
    await user.type(dialog.getByLabelText(/^Nota/), 'Cable roto');
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    await user.click(await screen.findByRole('link', { name: 'Ver inoperativos' }));
    expect(await screen.findByRole('heading', { name: 'Inoperativos' })).toBeInTheDocument();
    await ready();
    expect(lastList()[0]).toMatchObject({ status: 'open' });
  });
});
