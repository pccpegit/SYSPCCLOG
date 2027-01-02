import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import { LOAN_ITEMS, SUMMARY, apiError, listResponse, makeLoan } from '../../test/loanFixtures';
import PrestamosPage from './PrestamosPage';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const Url = () => <output data-testid="url">{useLocation().search}</output>;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function view({ tab, warehouse, roles = ['CENTRAL_WAREHOUSE'] } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: 1, roles: [] } });
  renderWithProviders(
    <LoanSummaryProvider>
      <PrestamosPage />
      <Url />
    </LoanSummaryProvider>,
    { route: `/almacen/prestamos${tab ? `?tab=${tab}` : ''}`, warehouse },
  );
  return userEvent.setup();
}

const DRILL = makeLoan({
  id: 90, quantity: '1.000', pending_quantity: '1.000', kind: 'FIELD', kind_display: 'En campo',
  due_date: '2026-01-06', is_overdue: true,
  inventory: { id: 513, product_code: 'EQ-002', description: 'TALADRO', serial_number: 'SN-9' },
  worker: { name: 'PRUEBA DOS, Trabajador', is_active: false },
});

beforeEach(() => {
  vi.resetAllMocks();
  api.getToolLoanSummary.mockResolvedValue({ data: SUMMARY });
  api.getToolLoans.mockResolvedValue(listResponse([makeLoan(), DRILL]));
  api.getInventory.mockResolvedValue({ data: LOAN_ITEMS });
  api.lookupPersonal.mockResolvedValue({ data: [{ id: 41, full_name: 'PRUEBA UNO, Trabajador', position: 'Soldador' }] });
});

const row = (code) => screen.getByRole('rowheader', { name: code }).closest('tr');
const ready = () => screen.findByRole('rowheader', { name: 'TL-001' });

describe('page and tabs', () => {
  it('follow the ARIA pattern and keep the active tab in the URL', async () => {
    const user = view();
    await ready();
    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((t) => t.textContent)).toEqual(['Vigentes', 'Por trabajador', 'Hoy', 'Historial']);
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    tabs[0].focus();
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Por trabajador' })).toHaveFocus();
    expect(screen.getByTestId('url')).toHaveTextContent('?tab=trabajador');
    expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Por trabajador');
    await user.keyboard('{End}');
    expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Historial');
  });

  it('opens the tab of the URL and falls back to «Vigentes»', async () => {
    view({ tab: 'hoy' });
    expect(screen.getByRole('tab', { name: 'Hoy' })).toHaveAttribute('aria-selected', 'true');
  });

  it('an unknown tab shows «Vigentes»', async () => {
    view({ tab: 'nada' });
    expect(await ready()).toBeInTheDocument();
  });

  it('shows the three counters of the active warehouse', async () => {
    view();
    await waitFor(() => expect(screen.getByText('Vigentes', { selector: 'p' }).previousSibling).toHaveTextContent('4'));
    expect(screen.getByRole('button', { name: /^Vencidos: 1\./ })).toBeInTheDocument();
    expect(screen.getByText('Prestados hoy').previousSibling).toHaveTextContent('2');
    expect(api.getToolLoanSummary).toHaveBeenCalledWith(CENTRAL.id);
  });

  it('a failed counter offers a retry', async () => {
    api.getToolLoanSummary.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    const user = view();
    await screen.findByText(/No se pudieron cargar los contadores/);
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('Prestados hoy')).toBeInTheDocument();
  });
});

describe('«Vigentes»', () => {
  it('marks overdue and terminated workers with text', async () => {
    view();
    await ready();
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', page: 1, page_size: 25 }, CENTRAL.id);
    const drill = within(row('EQ-002'));
    expect(drill.getByText('Vencido')).toBeInTheDocument();
    expect(drill.getByText('Cesado')).toBeInTheDocument();
    expect(drill.getByText('SN-9')).toBeInTheDocument();
    expect(drill.getByText('En campo')).toBeInTheDocument();
    expect(within(row('TL-001')).queryByText('Cesado')).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Almacén' })).not.toBeInTheDocument();
  });

  it('filters by search and kind', async () => {
    const user = view();
    await ready();
    await user.selectOptions(screen.getByLabelText('Tipo'), 'DAILY');
    await user.type(screen.getByLabelText('Buscar'), 'amol');
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      { status: 'open', search: 'amol', kind: 'DAILY', page: 1, page_size: 25 }, CENTRAL.id,
    ));
  });

  it('has empty and error states', async () => {
    api.getToolLoans.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    api.getToolLoans.mockResolvedValue(listResponse([]));
    const user = view();
    await screen.findByText('No se pudieron cargar los préstamos.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('No hay préstamos vigentes.')).toBeInTheDocument();
  });

  it('Logistics with «Todos» sees the warehouse and no actions', async () => {
    view({ roles: ['LOGISTICS_CHIEF'], warehouse: { active: null, isAll: true } });
    await ready();
    expect(screen.getByRole('columnheader', { name: 'Almacén' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /Seleccionar/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Prestar|Devolver|Anular/ })).not.toBeInTheDocument();
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', page: 1, page_size: 25 }, null);
  });

  it('Logistics on one warehouse only reads', async () => {
    view({ roles: ['LOGISTICS_SUPERVISOR'] });
    await ready();
    expect(screen.queryByRole('button', { name: /Prestar|Devolver|Anular/ })).not.toBeInTheDocument();
  });

  it('the site keeper operates the warehouse of the project', async () => {
    view({ roles: ['SITE_WAREHOUSE'], warehouse: { active: OBRA_A } });
    expect(screen.getByRole('button', { name: 'Prestar' })).toBeInTheDocument();
  });

  it('offers to cancel only loans without returns', async () => {
    api.getToolLoans.mockResolvedValue(listResponse([
      makeLoan(), makeLoan({ id: 91, closed_quantity: '1.000', pending_quantity: '1.000', inventory: { product_code: 'TL-009' } }),
    ]));
    view();
    await ready();
    expect(within(row('TL-001')).getByRole('button', { name: /Anular/ })).toBeInTheDocument();
    expect(within(row('TL-009')).queryByRole('button', { name: /Anular/ })).not.toBeInTheDocument();
  });
});

describe('return', () => {
  const openDialog = async (user, all = false) => {
    await ready();
    if (all) await user.click(screen.getByRole('checkbox', { name: /todos los de esta página/i }));
    else await user.click(screen.getByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: /^Devolver/ }));
    return within(screen.getByRole('dialog'));
  };

  it('sends a partial return with the pending quantity prefilled and shows what became unserviceable', async () => {
    api.returnToolLoans.mockResolvedValue({
      data: {
        returns: [{ id: 5 }],
        loans: [],
        out_of_service: [{ id: 2, quantity: '1.000', reason_display: 'Dañado', note: 'Cable roto', inventory: { product_code: 'TL-001', description: 'AMOLADORA', unit: 'UND' } }],
      },
    });
    const user = view();
    const dialog = await openDialog(user);
    const quantity = dialog.getByLabelText(/Cantidad/);
    expect(quantity).toHaveValue('2');
    await user.clear(quantity);
    await user.type(quantity, '1');
    await user.selectOptions(dialog.getByLabelText(/Condición/), 'DAMAGED');
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    expect(dialog.getByText('Explique qué se dañó o se perdió.')).toBeInTheDocument();
    expect(api.returnToolLoans).not.toHaveBeenCalled();
    await user.type(dialog.getByLabelText(/^Nota/), 'Cable roto');
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    await screen.findByText(/Quedó inoperativo/);
    expect(screen.getByRole('link', { name: 'Ver inoperativos' })).toHaveAttribute('href', '/almacen/inoperativos');
    expect(api.returnToolLoans).toHaveBeenCalledWith({
      returned_on: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/),
      items: [{ loan_id: 88, quantity: 1, condition: 'DAMAGED', note: 'Cable roto' }],
    }, CENTRAL.id);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(1));
  });

  it('never returns more than pending and fixes a serialized item', async () => {
    const user = view();
    const dialog = await openDialog(user, true);
    const [first, second] = dialog.getAllByLabelText(/Cantidad/);
    expect(second).toHaveAttribute('readonly');
    await user.clear(first);
    await user.type(first, '3');
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    expect(dialog.getByText('Solo está pendiente de devolver 2.')).toBeInTheDocument();
    expect(api.returnToolLoans).not.toHaveBeenCalled();
  });

  it('«No devolver ahora» moves the focus to the next loan', async () => {
    const user = view();
    const dialog = await openDialog(user, true);
    expect(dialog.getByRole('group', { name: /TL-001 — AMOLADORA\s*, PRUEBA UNO/ })).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: /No devolver ahora TL-001/ }));
    expect(dialog.getByLabelText(/Cantidad/)).toHaveFocus();
    expect(dialog.getAllByRole('group')).toHaveLength(1);
  });

  it('the wide table is a named region that takes the focus', async () => {
    view();
    await ready();
    expect(screen.getByRole('region', { name: 'Préstamos vigentes' })).toHaveAttribute('tabindex', '0');
  });

  it('«Quitar selección» leaves the focus on «Devolver»', async () => {
    const user = view();
    await ready();
    await user.click(screen.getByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: 'Quitar selección' }));
    expect(screen.getByRole('button', { name: 'Devolver' })).toHaveFocus();
  });

  it('shows a server error next to its line and keeps what was typed', async () => {
    api.returnToolLoans.mockRejectedValue({
      response: { status: 400, data: { detail: { items: [{}, { note: ['Nota demasiado larga.'] }] } } },
    });
    const user = view();
    const dialog = await openDialog(user, true);
    await user.type(dialog.getAllByLabelText(/^Nota/)[1], 'algo');
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    const lines = dialog.getAllByRole('group');
    expect(await within(lines[1]).findByText('Nota demasiado larga.')).toBeInTheDocument();
    expect(dialog.getAllByLabelText(/^Nota/)[1]).toHaveValue('algo');
  });

  it.each([
    ['DUPLICATE_RETURN', 'Esta devolución ya se registró.'],
    ['LOAN_CLOSED', 'Este préstamo ya está devuelto o anulado.'],
  ])('409 %s shows the message and reloads the list', async (code, detail) => {
    api.returnToolLoans.mockRejectedValue(apiError(409, code, detail));
    const user = view();
    const dialog = await openDialog(user);
    const before = api.getToolLoans.mock.calls.length;
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(detail);
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(before));
  });

  it('disables the button while sending', async () => {
    api.returnToolLoans.mockReturnValue(new Promise(() => {}));
    const user = view();
    const dialog = await openDialog(user);
    await user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));
    const button = dialog.getByRole('button', { name: 'Guardando…' });
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await user.click(button);
    expect(api.returnToolLoans).toHaveBeenCalledTimes(1);
  });
});

describe('cancel', () => {
  it('asks for a reason, sends it and reloads', async () => {
    api.cancelToolLoan.mockResolvedValue({ data: {} });
    const user = view();
    await ready();
    await user.click(screen.getByRole('button', { name: /Anular el préstamo de TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Anular préstamo' }));
    expect(dialog.getByText('Escriba el motivo de la anulación.')).toBeInTheDocument();
    await user.type(dialog.getByLabelText(/Motivo/), 'Error de registro');
    await user.click(dialog.getByRole('button', { name: 'Anular préstamo' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.cancelToolLoan).toHaveBeenCalledWith(88, { reason: 'Error de registro' });
    await waitFor(() => expect(screen.getByRole('tabpanel')).toHaveFocus());
  });

  it('LOAN_HAS_RETURNS keeps the reason, shows the message and reloads', async () => {
    api.cancelToolLoan.mockRejectedValue(apiError(409, 'LOAN_HAS_RETURNS', 'Ya tiene devoluciones.'));
    const user = view();
    await ready();
    await user.click(screen.getByRole('button', { name: /Anular el préstamo de TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText(/Motivo/), 'Error');
    const before = api.getToolLoans.mock.calls.length;
    await user.click(dialog.getByRole('button', { name: 'Anular préstamo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('Ya tiene devoluciones.');
    expect(dialog.getByLabelText(/Motivo/)).toHaveValue('Error');
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(before));
  });
});

describe('lend', () => {
  const open = async (user) => {
    await user.click(screen.getByRole('button', { name: 'Prestar' }));
    return within(await screen.findByRole('region', { name: 'Prestar' }));
  };
  const pickWorker = async (user, form, option = /PRUEBA UNO/) => {
    await user.type(await form.findByRole('combobox', { name: /Trabajador/ }), 'prueba');
    await user.click(await form.findByRole('option', { name: option }));
  };
  const pickItem = async (user, form, code = 'TL-001', index = 0) => {
    await user.click(form.getAllByRole('combobox', { name: /^Ítem/ })[index]);
    await user.click(form.getByRole('option', { name: new RegExp(code) }));
  };
  const submit = (user, form) => user.click(form.getByRole('button', { name: 'Registrar préstamo' }));
  const saved = { data: { request_key: 'k', loans: [makeLoan()] } };

  it('lends to a listed worker, then is ready for the next one with a new key', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const user = view();
    const form = await open(user);
    await waitFor(() => expect(form.getByRole('combobox', { name: /Trabajador/ })).toHaveFocus());
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '2');
    await submit(user, form);
    expect(await form.findByText(/Puede registrar el siguiente/)).toBeInTheDocument();
    const [payload, warehouse] = api.createToolLoans.mock.calls[0];
    expect(warehouse).toBe(CENTRAL.id);
    expect(payload).toEqual({
      personal: 41, kind: 'REGULAR', loan_date: expect.any(String), request_key: expect.stringMatching(UUID),
      items: [{ inventory_id: 512, quantity: 2 }],
    });
    await waitFor(() => expect(form.getByRole('combobox', { name: /Trabajador/ })).toHaveFocus());
    expect(form.getByLabelText(/^Cantidad/)).toHaveValue('');
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    await submit(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalledTimes(2));
    expect(api.createToolLoans.mock.calls[1][0].request_key).not.toBe(payload.request_key);
  });

  it('writes the name and position by hand; «Diario» has no due date', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const user = view();
    const form = await open(user);
    await pickWorker(user, form, /Escribir manualmente/);
    await user.type(form.getByLabelText('Cargo (opcional)'), 'Ayudante');
    await user.type(form.getByLabelText(/Devolución prevista/), '2099-01-01');
    await user.selectOptions(form.getByLabelText(/^Tipo/), 'DAILY');
    expect(form.queryByLabelText(/Devolución prevista/)).not.toBeInTheDocument();
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    await submit(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    const payload = api.createToolLoans.mock.calls[0][0];
    expect(payload).toMatchObject({ worker_name: 'prueba', worker_position: 'Ayudante', kind: 'DAILY' });
    expect(payload).not.toHaveProperty('personal');
    expect(payload).not.toHaveProperty('due_date');
  });

  it('caps the quantity at the available stock, not the existences', async () => {
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '4');
    expect(form.getByText(/Disponible: 3, solicitado: 4/)).toBeInTheDocument();
    await submit(user, form);
    expect(api.createToolLoans).not.toHaveBeenCalled();
  });

  it('a serialized item goes one at a time', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form, 'EQ-002');
    const quantity = form.getByLabelText(/^Cantidad/);
    expect(quantity).toHaveValue('1');
    expect(quantity).toHaveAttribute('readonly');
    await submit(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(api.createToolLoans.mock.calls[0][0].items).toEqual([{ inventory_id: 513, quantity: 1 }]);
  });

  it('429 shows its own text, keeps the data and retries with the same key', async () => {
    api.createToolLoans.mockRejectedValueOnce(apiError(429, 'throttled', 'Request was throttled.'));
    api.createToolLoans.mockResolvedValue(saved);
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    await submit(user, form);
    expect(await form.findByText('Demasiadas solicitudes seguidas. Espere unos segundos e intente de nuevo.')).toBeInTheDocument();
    expect(form.getByLabelText(/^Cantidad/)).toHaveValue('1');
    await submit(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalledTimes(2));
    const [a, b] = api.createToolLoans.mock.calls;
    expect(b[0].request_key).toBe(a[0].request_key);
  });

  it('REQUEST_KEY_REUSED lets the user start a new loan without losing the data', async () => {
    api.createToolLoans.mockRejectedValueOnce(apiError(409, 'REQUEST_KEY_REUSED', 'Este formulario ya registró un préstamo.'));
    api.createToolLoans.mockResolvedValue(saved);
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    await submit(user, form);
    await user.click(await form.findByRole('button', { name: 'Registrar como préstamo nuevo' }));
    const dialog = within(screen.getByRole('dialog', { name: '¿Registrar como un préstamo nuevo?' }));
    expect(dialog.getByText(/Es posible que el primer envío sí se haya registrado/)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: /Ver lo vigente de PRUEBA UNO/ }));
    expect(await dialog.findByRole('list', { name: /Préstamos vigentes de PRUEBA UNO/ })).toHaveTextContent('TL-001');
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', personal: 41, page: 1, page_size: 100 }, CENTRAL.id);
    await user.click(dialog.getByRole('button', { name: 'No registrar' }));
    expect(api.createToolLoans).toHaveBeenCalledTimes(1);
    await user.click(form.getByRole('button', { name: 'Registrar como préstamo nuevo' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar como nuevo' }));
    await waitFor(() => expect(form.getByRole('button', { name: 'Registrar préstamo' })).toHaveFocus());
    expect(api.createToolLoans).toHaveBeenCalledTimes(1);
    await submit(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalledTimes(2));
    const [a, b] = api.createToolLoans.mock.calls;
    expect(b[0].request_key).not.toBe(a[0].request_key);
  });

  it('a 200 answer says it was already saved and reloads the list', async () => {
    api.createToolLoans.mockResolvedValue({ status: 200, ...saved });
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    const before = api.getToolLoans.mock.calls.length;
    await submit(user, form);
    expect((await screen.findAllByText('Este préstamo ya estaba registrado; no se registró otra vez. Revise en «Vigentes» lo que quedó guardado.')).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Préstamo registrado a/)).not.toBeInTheDocument();
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(before));
  });

  it('asks for the stock again on every opening and keeps what was chosen', async () => {
    const user = view();
    const form = await open(user);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '4');
    await user.click(form.getByRole('button', { name: 'Cerrar' }));
    api.getInventory.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    const again = await open(user);
    expect(await again.findByText(/No se pudo actualizar lo disponible/)).toBeInTheDocument();
    api.getInventory.mockResolvedValue({ data: [{ ...LOAN_ITEMS[0], available_stock: '5.000' }] });
    await user.click(again.getByRole('button', { name: 'Reintentar' }));
    expect(await again.findByText(/Disponible: 5 UND/)).toBeInTheDocument();
    expect(again.getByLabelText(/^Cantidad/)).toHaveValue('4');
  });

  it('shows the shortage the server reports on its line', async () => {
    api.createToolLoans.mockRejectedValue(apiError(400, 'INSUFFICIENT_AVAILABLE_STOCK', 'Stock insuficiente para TL-001.', {
      items: [{ inventory: 512, product_code: 'TL-001', quantity: '5.000', loaned: '4.000', unserviceable: '0.000', available: '1.000', requested: '2.000' }],
    }));
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '2');
    await submit(user, form);
    expect(await form.findByText(/Disponible: 1 \(existencias: 5, prestado: 4\)/)).toBeInTheDocument();
    await waitFor(() => expect(api.getInventory).toHaveBeenCalledTimes(2));
  });

  it('puts worker and field errors next to their field', async () => {
    api.createToolLoans.mockRejectedValueOnce(apiError(400, 'WORKER_INACTIVE', 'El trabajador no figura como activo.'));
    api.createToolLoans.mockRejectedValue({ response: { status: 400, data: { detail: { loan_date: ['Fecha rechazada.'] } } } });
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(form.getByLabelText(/^Cantidad/), '1');
    await submit(user, form);
    await waitFor(() => expect(form.getAllByText('El trabajador no figura como activo.').length).toBe(2));
    await submit(user, form);
    expect(await form.findByText('Fecha rechazada.')).toBeInTheDocument();
    expect(form.getByLabelText(/^Fecha/)).toHaveAttribute('aria-invalid', 'true');
  });

  it('closing keeps what was typed', async () => {
    const user = view();
    const form = await open(user);
    await pickWorker(user, form);
    await user.click(form.getByRole('button', { name: 'Cerrar' }));
    expect(screen.queryByRole('region', { name: 'Prestar' })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Prestar' })).toHaveFocus());
    const again = await open(user);
    expect(again.getByRole('group', { name: /Trabajador/ })).toHaveTextContent('PRUEBA UNO');
  });
});
