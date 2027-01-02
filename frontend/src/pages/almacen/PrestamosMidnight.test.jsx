import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { CENTRAL } from '../../test/warehouseFixtures';
import { listResponse, makeLoan } from '../../test/loanFixtures';
import {
  ITEMS, filledForm, mockApi, openLend, pickItem, pickWorker, quantityInput, renderPage, submitLoan,
} from '../../test/prestamosView';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-051 — the screen left open overnight, lost answers, stale stock and document numbers.
const view = (options) => renderPage(useAuth, options);
const saved = { data: { loans: [makeLoan()] } };

beforeEach(() => {
  vi.resetAllMocks();
  mockApi(api);
});

describe('past midnight', () => {
  // Only the clock is faked: timers keep running.
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2027, 0, 2, 23, 59));
  });
  afterEach(() => vi.useRealTimers());
  const tomorrow = () => vi.setSystemTime(new Date(2027, 0, 3, 0, 5));

  it('lends with the date of the day it is sent', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await filledForm(user);
    await user.selectOptions(form.getByLabelText(/^Tipo/), 'DAILY');
    tomorrow();
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(api.createToolLoans.mock.calls[0][0].loan_date).toBe('2027-01-03');
  });

  it('keeps a chosen date until it is saved, then goes back to today', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await filledForm(user);
    fireEvent.change(form.getByLabelText(/^Fecha/), { target: { value: '2027-01-01' } });
    tomorrow();
    await submitLoan(user, form);
    await form.findByText(/Puede registrar el siguiente/);
    expect(api.createToolLoans.mock.calls[0][0].loan_date).toBe('2027-01-01');
    expect(form.getByLabelText(/^Fecha/)).toHaveValue('2027-01-03');
  });

  it('returns with the date of the day it is sent', async () => {
    api.returnToolLoans.mockResolvedValue({ data: { returns: [{}], loans: [], out_of_service: [] } });
    const { user } = view();
    await user.click(await screen.findByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: /^Devolver/ }));
    tomorrow();
    await user.click(screen.getByRole('button', { name: 'Registrar devolución' }));
    await waitFor(() => expect(api.returnToolLoans).toHaveBeenCalled());
    expect(api.returnToolLoans.mock.calls[0][0].returned_on).toBe('2027-01-03');
  });

  it('«Hoy» follows the new day', async () => {
    const { user } = view({ tab: 'hoy' });
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalledWith(expect.objectContaining({ date: '2027-01-02' }), CENTRAL.id));
    tomorrow();
    // Any redraw of the page is enough.
    await user.click(screen.getByRole('button', { name: 'Prestar' }));
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalledWith(expect.objectContaining({ date: '2027-01-03' }), CENTRAL.id));
    expect(screen.getByLabelText('Fecha del reporte')).toHaveValue('2027-01-03');
  });
});

describe('a return with no answer', () => {
  const open = async (user) => {
    await user.click(await screen.findByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: /^Devolver/ }));
    return within(screen.getByRole('dialog'));
  };
  const send = (user, dialog) => user.click(dialog.getByRole('button', { name: 'Registrar devolución' }));

  it('does not offer to send again a partial return that was saved', async () => {
    api.returnToolLoans.mockRejectedValue(new Error('Network Error'));
    const { user } = view();
    const dialog = await open(user);
    await user.clear(dialog.getByLabelText(/Cantidad/));
    await user.type(dialog.getByLabelText(/Cantidad/), '1');
    api.getToolLoans.mockResolvedValue(listResponse([makeLoan({ pending_quantity: '1.000', closed_quantity: '1.000' })]));
    await send(user, dialog);
    expect(await dialog.findByText(/Puede que la devolución sí se haya guardado/)).toBeInTheDocument();
    expect(dialog.queryByRole('button', { name: 'Registrar devolución' })).not.toBeInTheDocument();
    expect(api.returnToolLoans).toHaveBeenCalledTimes(1);
  });

  it('checks what is pending before a retry, and does not send while it cannot', async () => {
    api.returnToolLoans.mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValue({ data: { returns: [{}], loans: [], out_of_service: [] } });
    const { user } = view();
    const dialog = await open(user);
    api.getToolLoans.mockRejectedValue(new Error('Network Error'));
    await send(user, dialog);
    await dialog.findByText(/No se pudo actualizar lo pendiente/);
    await send(user, dialog);
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(api.returnToolLoans).toHaveBeenCalledTimes(1);
    // Back online and nothing was saved: the same lines go.
    api.getToolLoans.mockResolvedValue(listResponse([makeLoan()]));
    await send(user, dialog);
    await waitFor(() => expect(api.returnToolLoans).toHaveBeenCalledTimes(2));
  });

  it('a cancellation with no answer reloads the list', async () => {
    api.cancelToolLoan.mockRejectedValue(new Error('Network Error'));
    const { user } = view();
    await user.click(await screen.findByRole('button', { name: /Anular el préstamo de TL-001/ }));
    await user.type(screen.getByLabelText(/Motivo/), 'x');
    const before = api.getToolLoans.mock.calls.length;
    await user.click(screen.getByRole('button', { name: 'Anular préstamo' }));
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(before));
  });
});

describe('stale stock', () => {
  it('asks again before refusing, and sends if there is enough now', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await openLend(user);
    await pickWorker(user, form);
    await pickItem(user, form);
    await user.type(quantityInput(form), '4');
    api.getInventory.mockResolvedValue({ data: [{ ...ITEMS[0], available_stock: '5.000' }] });
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(api.createToolLoans.mock.calls[0][0].items).toEqual([{ inventory_id: 512, quantity: 4 }]);
  });

  it('tells apart «Sin disponible» from «Sin stock»', async () => {
    api.getInventory.mockResolvedValue({
      data: [
        { ...ITEMS[0], available_stock: '0.000' },
        { ...ITEMS[1], scope_stock: '0.000', available_stock: '0.000' },
      ],
    });
    const { user } = view();
    const form = await openLend(user);
    await user.click(await form.findByRole('combobox', { name: /^Ítem/ }));
    expect(form.getByRole('option', { name: /TL-001/ })).toHaveTextContent('Sin disponible');
    expect(form.getByRole('option', { name: /EQ-002/ })).toHaveTextContent('Sin stock');
  });
});

describe('a document number is never a name', () => {
  it.each(['99999999', '9999 9999', 'DNI 99999999'])('«%s» cannot be written by hand', async (text) => {
    api.lookupPersonal.mockResolvedValue({ data: [] });
    const { user } = view();
    const form = await openLend(user);
    const box = await form.findByRole('combobox', { name: /Trabajador/ });
    expect(box).toHaveAccessibleDescription(expect.stringContaining('o el DNI o fotocheck completos'));
    await user.type(box, text);
    expect((await form.findAllByText('No se encontró ningún trabajador con ese DNI o fotocheck. Escriba su nombre.')).length).toBeGreaterThan(0);
    expect(form.queryByRole('option', { name: /Escribir manualmente/ })).not.toBeInTheDocument();
    await user.keyboard('{Enter}');
    expect(form.getByRole('combobox', { name: /Trabajador/ })).toBeInTheDocument();
  });

  it('a name can', async () => {
    api.lookupPersonal.mockResolvedValue({ data: [] });
    const { user } = view();
    const form = await openLend(user);
    await user.type(await form.findByRole('combobox', { name: /Trabajador/ }), 'Nombre Prueba');
    expect(await form.findByRole('option', { name: /Escribir manualmente/ })).toBeInTheDocument();
  });

});
