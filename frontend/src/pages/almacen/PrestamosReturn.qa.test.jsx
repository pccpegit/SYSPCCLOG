import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { CENTRAL } from '../../test/warehouseFixtures';
import { SUMMARY, apiError, listResponse, makeLoan } from '../../test/loanFixtures';
import { deferred, mockApi, renderPage } from '../../test/prestamosView';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-051 (QA) — devolver, anular, «Vigentes» e insignia.
const ONE = makeLoan();
const TWO = makeLoan({ id: 89, loan_date: '2026-01-07', inventory: { id: 514, product_code: 'CB-003', description: 'CABLE', unit: 'M' } });
const done = { data: { returns: [{ id: 1 }, { id: 2 }], loans: [], out_of_service: [] } };
const view = (options) => renderPage(useAuth, options);
const ready = () => screen.findByRole('rowheader', { name: 'TL-001' });
const box = (code) => screen.getByRole('checkbox', { name: new RegExp(`Seleccionar ${code}`) });
const selectAll = () => screen.getByRole('checkbox', { name: /todos los de esta página/i });
const sent = (call = 0) => api.returnToolLoans.mock.calls[call][0];

async function openReturn(user, codes = ['TL-001', 'CB-003']) {
  await ready();
  for (const code of codes) await user.click(box(code));
  await user.click(screen.getByRole('button', { name: /^Devolver/ }));
  return within(screen.getByRole('dialog'));
}
const confirm = (user, dialog) => user.click(dialog.getByRole('button', { name: /Registrar devolución|Guardando/ }));

beforeEach(() => {
  vi.resetAllMocks();
  mockApi(api);
  api.getToolLoans.mockResolvedValue(listResponse([ONE, TWO]));
});

describe('devolver', () => {
  it('total de dos préstamos: lo pendiente, «Bien», sin nota', async () => {
    api.returnToolLoans.mockResolvedValue(done);
    const { user } = view();
    await confirm(user, await openReturn(user));
    await screen.findByText('Devolución registrada: 2 líneas.');
    expect(sent().items).toEqual([
      { loan_id: 88, quantity: 2, condition: 'OK' },
      { loan_id: 89, quantity: 2, condition: 'OK' },
    ]);
    expect(api.returnToolLoans.mock.calls[0][1]).toBe(CENTRAL.id);
    expect(screen.getByRole('button', { name: 'Devolver' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('«Perdido» con una nota de solo espacios no envía', async () => {
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await user.selectOptions(dialog.getByLabelText(/Condición/), 'LOST');
    await user.type(dialog.getByLabelText(/^Nota/), '   ');
    await confirm(user, dialog);
    expect(dialog.getByText('Explique qué se dañó o se perdió.')).toBeInTheDocument();
    expect(dialog.getByLabelText(/^Nota/)).toHaveFocus();
    expect(api.returnToolLoans).not.toHaveBeenCalled();
  });

  it('«No devolver ahora» quita esa línea del envío', async () => {
    api.returnToolLoans.mockResolvedValue(done);
    const { user } = view();
    const dialog = await openReturn(user);
    await user.click(dialog.getByRole('button', { name: /No devolver ahora TL-001/ }));
    await confirm(user, dialog);
    await waitFor(() => expect(api.returnToolLoans).toHaveBeenCalled());
    expect(sent().items.map((i) => i.loan_id)).toEqual([89]);
  });

  it.each([
    ['2099-01-01', 'La fecha no puede ser futura.'],
    ['2026-01-06', /no puede ser anterior al préstamo \(07\/01\/2026\)/],
    ['', 'Indique la fecha de devolución.'],
  ])('fecha «%s»: manda el préstamo más reciente', async (value, message) => {
    const { user } = view();
    const dialog = await openReturn(user);
    fireEvent.change(dialog.getByLabelText(/Fecha de devolución/), { target: { value } });
    await confirm(user, dialog);
    expect(dialog.getByText(message)).toBeInTheDocument();
    expect(api.returnToolLoans).not.toHaveBeenCalled();
  });

  it('LOAN_CLOSED en un lote: sigue abierto, recarga, y se puede devolver el resto', async () => {
    api.returnToolLoans
      .mockRejectedValueOnce(apiError(409, 'LOAN_CLOSED', 'Este préstamo ya está devuelto o anulado.'))
      .mockResolvedValue(done);
    const { user } = view();
    const dialog = await openReturn(user);
    await user.type(dialog.getAllByLabelText(/^Nota/)[1], 'se conserva');
    const before = api.getToolLoans.mock.calls.length;
    api.getToolLoans.mockResolvedValue(listResponse([TWO]));
    await confirm(user, dialog);
    expect(await dialog.findByRole('alert')).toHaveTextContent('ya está devuelto o anulado');
    await waitFor(() => expect(api.getToolLoans.mock.calls.length).toBeGreaterThan(before));
    expect(await dialog.findByText('TL-001 de PRUEBA UNO, Trabajador ya estaba devuelto o anulado: se quitó de la lista.')).toBeInTheDocument();
    expect(dialog.getAllByRole('group')).toHaveLength(1);
    expect(dialog.getByLabelText(/^Nota/)).toHaveValue('se conserva');
    await confirm(user, dialog);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(sent(1).items).toEqual([{ loan_id: 89, quantity: 2, condition: 'OK', note: 'se conserva' }]);
  });

  it.each([
    ['RETURN_EXCEEDS_PENDING', 400, 'No puede devolver más de lo pendiente de TL-001: 1.', true],
    ['WAREHOUSE_INACTIVE', 400, 'El almacén está desactivado.', false],
    ['throttled', 429, 'Demasiadas solicitudes seguidas. Espere unos segundos e intente de nuevo.', false],
  ])('%s: mensaje visible, nada se borra', async (code, status, message, reloads) => {
    api.returnToolLoans.mockRejectedValue(apiError(status, code, message));
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await user.clear(dialog.getByLabelText(/Cantidad/));
    await user.type(dialog.getByLabelText(/Cantidad/), '1');
    const before = api.getToolLoans.mock.calls.length;
    await confirm(user, dialog);
    expect(await dialog.findByRole('alert')).toHaveTextContent(message);
    expect(dialog.getByLabelText(/Cantidad/)).toHaveValue('1');
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(api.getToolLoans.mock.calls.length > before).toBe(reloads);
  });

  it('RETURN_EXCEEDS_PENDING actualiza lo pendiente y conserva condición y nota', async () => {
    api.returnToolLoans
      .mockRejectedValueOnce(apiError(400, 'RETURN_EXCEEDS_PENDING', 'La cantidad supera lo pendiente.'))
      .mockResolvedValue(done);
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await user.selectOptions(dialog.getByLabelText(/Condición/), 'DAMAGED');
    await user.type(dialog.getByLabelText(/^Nota/), 'Roto');
    api.getToolLoans.mockResolvedValue(listResponse([makeLoan({ pending_quantity: '1.000', closed_quantity: '1.000' })]));
    await confirm(user, dialog);
    expect(await dialog.findByText('TL-001 de PRUEBA UNO, Trabajador: ahora está pendiente de devolver 1.')).toBeInTheDocument();
    expect(dialog.getByLabelText(/Cantidad/)).toHaveValue('1');
    expect(dialog.getByLabelText(/Condición/)).toHaveValue('DAMAGED');
    expect(dialog.getByLabelText(/^Nota/)).toHaveValue('Roto');
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', worker_key: 'p:41', page: 1, page_size: 100 }, CENTRAL.id);
    await confirm(user, dialog);
    await waitFor(() => expect(api.returnToolLoans).toHaveBeenCalledTimes(2));
    expect(sent(1).items).toEqual([{ loan_id: 88, quantity: 1, condition: 'DAMAGED', note: 'Roto' }]);
  });

  it('si ya no queda ninguna línea, lo dice y solo deja cerrar', async () => {
    api.returnToolLoans.mockRejectedValue(apiError(409, 'LOAN_CLOSED', 'Ya está devuelto.'));
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    api.getToolLoans.mockResolvedValue(listResponse([]));
    await confirm(user, dialog);
    expect(await dialog.findByText('No queda nada por devolver en esta lista.')).toBeInTheDocument();
    expect(dialog.queryByRole('button', { name: 'Registrar devolución' })).not.toBeInTheDocument();
    expect(dialog.getAllByRole('button', { name: 'Cerrar' }).length).toBeGreaterThan(0);
  });

  it('el error del servidor en la fecha queda en la fecha', async () => {
    api.returnToolLoans.mockRejectedValue({
      response: { status: 400, data: { detail: { returned_on: ['La devolución no puede ser anterior.'] } } },
    });
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await confirm(user, dialog);
    const date = dialog.getByLabelText(/Fecha de devolución/);
    await waitFor(() => expect(date).toHaveAccessibleDescription('La devolución no puede ser anterior.'));
    expect(date).toHaveFocus();
  });

  it('doble clic y envío repetido mandan una sola devolución; mientras tanto no se cierra', async () => {
    const pending = deferred();
    api.returnToolLoans.mockReturnValue(pending.promise);
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await user.dblClick(dialog.getByRole('button', { name: 'Registrar devolución' }));
    await user.keyboard('{Escape}');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Cancelar' })).toBeDisabled();
    expect(api.returnToolLoans).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve(done));
  });

  it('empieza en la fecha; Escape cierra, devuelve el foco y conserva la selección', async () => {
    const { user } = view();
    const dialog = await openReturn(user, ['TL-001']);
    await waitFor(() => expect(dialog.getByLabelText(/Fecha de devolución/)).toHaveFocus());
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Devolver (1)' })).toHaveFocus();
    expect(box('TL-001')).toBeChecked();
  });
});

describe('anular', () => {
  const open = async (user) => {
    await ready();
    await user.click(screen.getByRole('button', { name: /Anular el préstamo de TL-001/ }));
    return within(screen.getByRole('dialog', { name: 'Anular el préstamo' }));
  };

  it('«No anular» y Escape no envían nada y devuelven el foco a la fila', async () => {
    const { user } = view();
    let dialog = await open(user);
    await user.click(dialog.getByRole('button', { name: 'No anular' }));
    expect(screen.getByRole('button', { name: /Anular el préstamo de TL-001/ })).toHaveFocus();
    dialog = await open(user);
    await waitFor(() => expect(dialog.getByLabelText(/Motivo/)).toHaveFocus());
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.cancelToolLoan).not.toHaveBeenCalled();
  });

  it('un motivo de solo espacios no envía; doble clic envía una vez y recortado', async () => {
    const pending = deferred();
    api.cancelToolLoan.mockReturnValue(pending.promise);
    const { user } = view();
    const dialog = await open(user);
    await user.type(dialog.getByLabelText(/Motivo/), '   ');
    await user.click(dialog.getByRole('button', { name: 'Anular préstamo' }));
    expect(api.cancelToolLoan).not.toHaveBeenCalled();
    await user.type(dialog.getByLabelText(/Motivo/), 'Error  ');
    await user.dblClick(dialog.getByRole('button', { name: 'Anular préstamo' }));
    expect(api.cancelToolLoan).toHaveBeenCalledExactlyOnceWith(88, { reason: 'Error' });
    await act(async () => pending.resolve({ data: {} }));
  });

  it('un error de red conserva el motivo', async () => {
    api.cancelToolLoan.mockRejectedValue(new Error('Network Error'));
    const { user } = view();
    const dialog = await open(user);
    await user.type(dialog.getByLabelText(/Motivo/), 'Error');
    await user.click(dialog.getByRole('button', { name: 'Anular préstamo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('No se pudo anular el préstamo.');
    expect(dialog.getByLabelText(/Motivo/)).toHaveValue('Error');
  });
});

describe('«Vigentes»', () => {
  it('sin contadores la tabla y las acciones siguen funcionando', async () => {
    api.getToolLoanSummary.mockRejectedValue(new Error('x'));
    const { user } = view();
    await screen.findByText(/No se pudieron cargar los contadores/);
    await ready();
    await user.click(box('TL-001'));
    expect(screen.getByRole('button', { name: 'Devolver (1)' })).toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: 'Solo vencidos' }));
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      { status: 'overdue', page: 1, page_size: 25 }, CENTRAL.id,
    ));
  });

  it('«seleccionar todo» pasa por el estado mixto', async () => {
    const { user } = view();
    await ready();
    expect(selectAll()).not.toBeChecked();
    await user.click(box('TL-001'));
    expect(selectAll()).toBePartiallyChecked();
    await user.click(selectAll());
    expect(selectAll()).toBeChecked();
    await user.click(selectAll());
    expect(box('TL-001')).not.toBeChecked();
    expect(box('CB-003')).not.toBeChecked();
  });

  it('la selección sobrevive a cambiar de página y de filtro, y se envía aunque no se vea', async () => {
    api.getToolLoans.mockImplementation(async ({ page, kind }) => {
      if (kind) return listResponse([]);
      return { data: { count: 30, results: page === 2 ? [TWO] : [ONE] } };
    });
    api.returnToolLoans.mockResolvedValue(done);
    const { user } = view();
    await ready();
    await user.click(box('TL-001'));
    await user.click(screen.getByRole('button', { name: /siguiente/i }));
    await user.click(await screen.findByRole('checkbox', { name: /Seleccionar CB-003/ }));
    expect(screen.getByText('2 préstamos seleccionados, 1 no visible en esta página.')).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Tipo'), 'FIELD');
    await screen.findByText('Ningún préstamo vigente coincide con la búsqueda.');
    expect(screen.getByText('2 préstamos seleccionados, 2 no visibles con este filtro.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Devolver (2)' }));
    await confirm(user, within(screen.getByRole('dialog')));
    await waitFor(() => expect(api.returnToolLoans).toHaveBeenCalled());
    expect(sent().items.map((i) => i.loan_id)).toEqual([88, 89]);
  });

  it('más de 200: marca hasta completar 200 y explica el límite', async () => {
    api.getToolLoans.mockImplementation(async ({ page }) => ({
      data: {
        count: 225,
        results: Array.from({ length: 25 }, (_, i) => makeLoan({ id: page * 100 + i, inventory: { product_code: `X-${page}-${i}` } })),
      },
    }));
    const { user } = view();
    for (let page = 1; page <= 9; page += 1) {
      await screen.findByRole('rowheader', { name: `X-${page}-0` });
      await user.click(selectAll());
      if (page < 9) await user.click(screen.getByRole('button', { name: /siguiente/i }));
    }
    expect(selectAll()).not.toBeChecked();
    expect(screen.getByRole('button', { name: 'Devolver (200)' })).toBeInTheDocument();
    expect(screen.getByText(/200 préstamos seleccionados.*Se pueden devolver hasta 200 préstamos a la vez\./)).toHaveAttribute('role', 'status');
  }, 60000);

  it('una página que quedó vacía (404) vuelve a la primera', async () => {
    api.getToolLoans.mockImplementation(async ({ page }) => {
      if (page === 2) throw apiError(404, 'not_found', 'Página inválida.');
      return { data: { count: 30, results: [ONE] } };
    });
    const { user } = view();
    await ready();
    await user.click(screen.getByRole('button', { name: /siguiente/i }));
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalledTimes(3));
    expect(await ready()).toBeInTheDocument();
    expect(screen.queryByText('No se pudieron cargar los préstamos.')).not.toBeInTheDocument();
  });

  it('una respuesta vieja que llega tarde no pisa la del filtro nuevo', async () => {
    const slow = deferred();
    api.getToolLoans.mockImplementation(({ kind }) => {
      if (kind === 'DAILY') return slow.promise;
      return Promise.resolve(listResponse(kind === 'FIELD' ? [TWO] : [ONE]));
    });
    const { user } = view();
    await ready();
    await user.selectOptions(screen.getByLabelText('Tipo'), 'DAILY');
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalledTimes(2));
    await user.selectOptions(screen.getByLabelText('Tipo'), 'FIELD');
    await screen.findByRole('rowheader', { name: 'CB-003' });
    await act(async () => slow.resolve(listResponse([ONE])));
    expect(screen.queryByRole('rowheader', { name: 'TL-001' })).not.toBeInTheDocument();
  });

  it('cambiar de pestaña con la lista en vuelo no trae filas de la anterior', async () => {
    const slow = deferred();
    api.getToolLoans.mockReturnValueOnce(slow.promise);
    const { user } = view();
    await waitFor(() => expect(api.getToolLoans).toHaveBeenCalledTimes(1));
    api.getToolLoans.mockResolvedValue(listResponse([TWO]));
    await user.click(screen.getByRole('tab', { name: 'Historial' }));
    await act(async () => slow.resolve(listResponse([ONE])));
    await screen.findByRole('rowheader', { name: 'CB-003' });
    expect(screen.queryByRole('rowheader', { name: 'TL-001' })).not.toBeInTheDocument();
  });
});

describe('insignia de vencidos', () => {
  const link = () => screen.getByRole('link', { name: /^Préstamos/ });
  const overdue = (n) => ({ data: { ...SUMMARY, overdue: n } });
  const withBadge = async () => {
    api.getToolLoanSummary.mockResolvedValue(overdue(3));
    const utils = view({ menu: true });
    await waitFor(() => expect(link()).toHaveAccessibleName(/3 préstamos vencidos/));
    api.getToolLoanSummary.mockResolvedValue(overdue(1));
    await ready();
    return utils;
  };
  const updated = () => waitFor(() => expect(link()).toHaveAccessibleName(/1 préstamo vencido/));

  it('se actualiza tras devolver', async () => {
    api.returnToolLoans.mockResolvedValue(done);
    const { user } = await withBadge();
    await confirm(user, await openReturn(user, ['TL-001']));
    await updated();
  });

  it('se actualiza tras anular', async () => {
    api.cancelToolLoan.mockResolvedValue({ data: {} });
    const { user } = await withBadge();
    await user.click(screen.getByRole('button', { name: /Anular el préstamo de TL-001/ }));
    await user.type(screen.getByLabelText(/Motivo/), 'x');
    await user.click(screen.getByRole('button', { name: 'Anular préstamo' }));
    await updated();
  });

  it('se actualiza tras prestar', async () => {
    api.createToolLoans.mockResolvedValue({ data: { loans: [ONE] } });
    const { user } = await withBadge();
    await user.click(screen.getByRole('button', { name: 'Prestar' }));
    const form = within(await screen.findByRole('region', { name: 'Prestar' }));
    await user.type(await form.findByRole('combobox', { name: /Trabajador/ }), 'prueba');
    await user.click(await form.findByRole('option', { name: /PRUEBA UNO/ }));
    await user.click(form.getByRole('combobox', { name: /^Ítem/ }));
    await user.click(form.getByRole('option', { name: /TL-001/ }));
    await user.type(form.getByRole('textbox', { name: /^Cantidad/ }), '1');
    await user.click(form.getByRole('button', { name: 'Registrar préstamo' }));
    await updated();
  });
});
