import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import { apiError, listResponse, makeLoan } from '../../test/loanFixtures';
import { deferred, mockApi, renderPage } from '../../test/prestamosView';
import { useAuth } from '../../context/useAuth';
import { localISODate } from '../../utils/almacen';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-051 (QA) — «Por trabajador», «Hoy», «Historial» y quién puede actuar.
const TODAY = localISODate();
const view = (options) => renderPage(useAuth, options);
const region = () => within(screen.getByRole('region', { name: 'Prestar' }));
const WORKER = {
  worker: { personal_id: 41, name: 'PRUEBA UNO, Trabajador', position: 'Soldador', key: 'p:41', is_active: true },
  open_loans: 2, overdue_loans: 0, oldest_loan_date: '2026-01-05',
};
const closed = (extra) => makeLoan({
  status: 'closed', loan_date: TODAY, quantity: '1.000', pending_quantity: '0.000', closed_quantity: '1.000',
  returns: [{ id: 1, quantity: '1.000', condition: 'OK', condition_display: 'Bien', returned_on: TODAY, note: '' }], ...extra,
});

beforeEach(() => {
  vi.resetAllMocks();
  mockApi(api);
  api.getToolLoanWorkers.mockResolvedValue(listResponse([WORKER]));
});

describe('«Por trabajador»', () => {
  const open = async (user) => user.click(await screen.findByRole('button', { name: /PRUEBA UNO/ }));

  it('Enter no abre mientras la lista responde al texto anterior', async () => {
    const slow = deferred();
    const { user } = view({ tab: 'trabajador' });
    await screen.findByRole('button', { name: /PRUEBA UNO/ });
    api.getToolLoanWorkers.mockReturnValue(slow.promise);
    await user.type(screen.getByRole('searchbox'), 'zzz{Enter}');
    expect(screen.queryByRole('button', { name: /Buscar otro trabajador/ })).not.toBeInTheDocument();
    await act(async () => slow.resolve(listResponse([])));
  });

  it('Enter no abre con el resultado de un DNI a medio teclear; sí cuando la consulta del texto actual terminó', async () => {
    const slow = deferred();
    const { user } = view({ tab: 'trabajador' });
    const box = screen.getByRole('searchbox');
    await user.type(box, '9999');
    await waitFor(() => expect(api.getToolLoanWorkers).toHaveBeenLastCalledWith(
      { search: '9999', page: 1, page_size: 25 }, CENTRAL.id,
    ));
    await screen.findByRole('button', { name: /PRUEBA UNO/ });
    api.getToolLoanWorkers.mockReturnValue(slow.promise);
    await user.type(box, '9999{Enter}');
    expect(screen.queryByRole('button', { name: /Buscar otro trabajador/ })).not.toBeInTheDocument();
    await waitFor(() => expect(api.getToolLoanWorkers).toHaveBeenLastCalledWith(
      { search: '99999999', page: 1, page_size: 25 }, CENTRAL.id,
    ));
    await user.type(box, '{Enter}');
    expect(screen.queryByRole('button', { name: /Buscar otro trabajador/ })).not.toBeInTheDocument();
    await act(async () => slow.resolve(listResponse([WORKER])));
    await user.type(box, '{Enter}');
    expect(await screen.findByRole('button', { name: /Buscar otro trabajador/ })).toBeInTheDocument();
  });

  it('si «Devolver todo» falla lo dice y no abre el diálogo', async () => {
    const { user } = view({ tab: 'trabajador' });
    await open(user);
    await screen.findByRole('rowheader', { name: 'TL-001' });
    api.getToolLoans.mockRejectedValue(new Error('red'));
    await user.click(screen.getByRole('button', { name: /Devolver todo/ }));
    expect(await screen.findByText('No se pudo reunir lo que tiene a cargo. Intente nuevamente.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('salir mientras reúne los préstamos no abre el diálogo después', async () => {
    const { user } = view({ tab: 'trabajador' });
    await open(user);
    await screen.findByRole('rowheader', { name: 'TL-001' });
    const slow = deferred();
    api.getToolLoans.mockReturnValue(slow.promise);
    await user.click(screen.getByRole('button', { name: /Devolver todo/ }));
    await user.click(screen.getByRole('button', { name: /Buscar otro trabajador/ }));
    await act(async () => slow.resolve(listResponse([makeLoan()])));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('si ya no tiene nada a cargo, recarga en vez de abrir un diálogo vacío', async () => {
    const { user } = view({ tab: 'trabajador' });
    await open(user);
    await screen.findByRole('rowheader', { name: 'TL-001' });
    api.getToolLoans.mockResolvedValue(listResponse([]));
    await user.click(screen.getByRole('button', { name: /Devolver todo/ }));
    expect(await screen.findByText('Este trabajador ya no tiene nada a cargo.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Devolver todo/ })).not.toBeInTheDocument();
  });

  it('«Devolver todo» no pasa de 200 y avisa', async () => {
    api.getToolLoans.mockImplementation(async ({ page, page_size: size }) => ({
      data: { count: 250, next: 'x', results: Array.from({ length: size }, (_, i) => makeLoan({ id: page * 1000 + i })) },
    }));
    const { user } = view({ tab: 'trabajador' });
    await open(user);
    expect(await screen.findByText(/toma los primeros 200/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Devolver todo/ }));
    expect(await screen.findByRole('dialog', { name: 'Devolver 200 préstamos' }, { timeout: 10000 })).toBeInTheDocument();
  }, 30000);
});

describe('«Hoy»', () => {
  it('totales por unidad y un día con solo devoluciones de antes', async () => {
    api.getToolLoans.mockResolvedValue(listResponse([
      makeLoan({ id: 1, loan_date: TODAY, quantity: '0.100', pending_quantity: '0.100', inventory: { unit: 'M', product_code: 'CB-003' }, returns: [] }),
      makeLoan({ id: 2, loan_date: TODAY, quantity: '0.200', pending_quantity: '0.200', inventory: { unit: 'M', product_code: 'CB-004' }, returns: [] }),
      makeLoan({
        id: 3, loan_date: '2026-01-05',
        returns: [{ id: 9, quantity: '2.000', condition: 'OK', condition_display: 'Bien', returned_on: TODAY, note: '' }],
      }),
    ]));
    view({ tab: 'hoy' });
    expect(await screen.findByText('M: Salió: 0.3 · Volvió: 0 · Sigue fuera: 0.3')).toBeInTheDocument();
    expect(screen.getByText('UND: Salió: 0 · Volvió: 2 · Sigue fuera: 0')).toBeInTheDocument();
  });

  it('con el formulario vacío «Volver a prestar» no pide confirmación', async () => {
    api.getToolLoans.mockResolvedValue(listResponse([closed({ id: 1 })]));
    const { user } = view({ tab: 'hoy' });
    await user.click(await screen.findByRole('button', { name: /Volver a prestar a PRUEBA UNO/ }));
    expect(screen.queryByRole('dialog', { name: '¿Reemplazar lo escrito?' })).not.toBeInTheDocument();
    expect(await region().findByRole('group', { name: /Trabajador/ })).toHaveTextContent('PRUEBA UNO');
    expect(region().getByRole('textbox', { name: /^Cantidad/ })).toHaveValue('1');
    expect(api.createToolLoans).not.toHaveBeenCalled();
  });

  it('lo devuelto como perdido no se propone', async () => {
    api.getToolLoans.mockResolvedValue(listResponse([closed({
      id: 1,
      returns: [{ id: 9, quantity: '1.000', condition: 'LOST', condition_display: 'Perdido', returned_on: TODAY, note: 'x' }],
    })]));
    view({ tab: 'hoy' });
    await screen.findByText(/Salió: /);
    expect(screen.queryByRole('button', { name: /Volver a prestar/ })).not.toBeInTheDocument();
  });

  it('«(n)» coincide con lo que precarga: sin lo dañado y sin sumar dos vueltas', async () => {
    const ok = (quantity) => [{ id: Math.random(), quantity, condition: 'OK', condition_display: 'Bien', returned_on: TODAY, note: '' }];
    api.getToolLoans.mockResolvedValue(listResponse([
      closed({ id: 1, returns: ok('1.000') }),
      closed({ id: 2, returns: ok('1.000') }),
      closed({ id: 3, inventory: { id: 514, product_code: 'CB-003', unit: 'M' }, returns: ok('1.000') }),
      closed({
        id: 4, inventory: { id: 513, product_code: 'EQ-002', serial_number: 'SN-9' },
        returns: [{ id: 77, quantity: '1.000', condition: 'DAMAGED', condition_display: 'Dañado', returned_on: TODAY, note: 'x' }],
      }),
    ]));
    const { user } = view({ tab: 'hoy' });
    const [button] = await screen.findAllByRole('button', { name: /Volver a prestar a PRUEBA UNO/ });
    expect(button).toHaveTextContent('Volver a prestar (2)');
    await user.click(button);
    await region().findByRole('group', { name: /Trabajador/ });
    const quantities = region().getAllByRole('textbox', { name: /^Cantidad/ });
    expect(quantities.map((q) => q.value)).toEqual(['1', '1']);
  });

  it('un día que llega tarde no pisa el elegido después', async () => {
    const slow = deferred();
    api.getToolLoans.mockImplementation(({ date }) => {
      if (date === '2026-01-02') return slow.promise;
      return Promise.resolve(listResponse([]));
    });
    view({ tab: 'hoy' });
    const date = screen.getByLabelText('Fecha del reporte');
    fireEvent.change(date, { target: { value: '2026-01-02' } });
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      expect.objectContaining({ date: '2026-01-02' }), CENTRAL.id,
    ));
    fireEvent.change(date, { target: { value: '2026-01-03' } });
    await screen.findByText('No hubo préstamos ni devoluciones el 03/01/2026.');
    await act(async () => slow.resolve(listResponse([makeLoan({ loan_date: '2026-01-02', returns: [] })])));
    expect(screen.queryByText(/Salió: /)).not.toBeInTheDocument();
    expect(screen.getByText('No hubo préstamos ni devoluciones el 03/01/2026.')).toBeInTheDocument();
  });

  it('el error del servidor en la fecha queda junto a la fecha', async () => {
    api.getToolLoans.mockRejectedValue({ response: { status: 400, data: { detail: { date: ['Fecha no válida.'] } } } });
    view({ tab: 'hoy' });
    await waitFor(() => expect(screen.getByLabelText('Fecha del reporte')).toHaveAccessibleDescription('Fecha no válida.'));
  });
});

describe('«Historial»', () => {
  const last = () => api.getToolLoans.mock.calls.at(-1)[0];

  it('combina filtros, «Limpiar filtros» los quita y deja el foco en la búsqueda', async () => {
    const { user } = view({ tab: 'historial' });
    await screen.findByRole('rowheader', { name: 'TL-001' });
    await user.selectOptions(screen.getByLabelText('Estado'), 'cancelled');
    await user.selectOptions(screen.getByLabelText('Tipo'), 'DAILY');
    fireEvent.change(screen.getByLabelText('Prestado desde'), { target: { value: '2026-01-01' } });
    await user.type(screen.getByLabelText('Buscar'), ' ana ');
    await waitFor(() => expect(last()).toEqual({
      status: 'cancelled', kind: 'DAILY', date_from: '2026-01-01', search: 'ana', page: 1, page_size: 25,
    }));
    await user.click(screen.getByRole('button', { name: 'Limpiar filtros' }));
    await waitFor(() => expect(last()).toEqual({ status: 'all', page: 1, page_size: 25 }));
    expect(screen.getByLabelText('Buscar')).toHaveFocus();
  });

  it('el rango invertido se anuncia y no pide nada; el mismo día es válido', async () => {
    view({ tab: 'historial' });
    await screen.findByRole('rowheader', { name: 'TL-001' });
    const from = screen.getByLabelText('Prestado desde');
    const to = screen.getByLabelText('Prestado hasta');
    fireEvent.change(to, { target: { value: '2026-01-01' } });
    await waitFor(() => expect(last()).toHaveProperty('date_to', '2026-01-01'));
    const calls = api.getToolLoans.mock.calls.length;
    fireEvent.change(from, { target: { value: '2026-01-02' } });
    expect(screen.getByRole('alert')).toHaveTextContent('Corrija el rango de fechas');
    expect(to).toHaveAccessibleDescription('La fecha inicial no puede ser posterior a la final.');
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(api.getToolLoans).toHaveBeenCalledTimes(calls);
    fireEvent.change(from, { target: { value: '2026-01-01' } });
    await waitFor(() => expect(last()).toMatchObject({ date_from: '2026-01-01', date_to: '2026-01-01' }));
  });

  it('el 400 de `date_from` se muestra en «Prestado desde»', async () => {
    api.getToolLoans.mockRejectedValue({ response: { status: 400, data: { detail: { date_from: ['Escriba una fecha válida.'] } } } });
    view({ tab: 'historial' });
    await waitFor(() => expect(screen.getByLabelText('Prestado desde')).toHaveAccessibleDescription('Escriba una fecha válida.'));
  });

  it('detalle: error, reintento, Escape y retorno del foco; cerrar antes de cargar no deja nada', async () => {
    const slow = deferred();
    api.getToolLoan
      .mockRejectedValueOnce(apiError(404, 'LOAN_NOT_FOUND', 'El préstamo no existe.'))
      .mockResolvedValueOnce({ data: { ...makeLoan(), returns: [] } })
      .mockReturnValueOnce(slow.promise);
    const { user } = view({ tab: 'historial' });
    const see = await screen.findByRole('button', { name: /Ver el préstamo de TL-001/ });
    await user.click(see);
    const dialog = within(screen.getByRole('dialog', { name: 'Detalle del préstamo' }));
    expect(await dialog.findByText('El préstamo no existe.')).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Reintentar' }));
    expect(await dialog.findByText('No tiene devoluciones.')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(see).toHaveFocus();
    await user.click(see);
    await waitFor(() => expect(api.getToolLoan).toHaveBeenCalledTimes(3));
    await user.keyboard('{Escape}');
    await act(async () => slow.resolve({ data: { ...makeLoan(), returns: [] } }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('quién actúa', () => {
  const actions = () => screen.queryAllByRole('button', { name: /^(Prestar|Devolver|Anular|Volver a prestar)/ });
  const obra = { roles: ['SITE_WAREHOUSE'], warehouse: { active: OBRA_A } };

  it('el almacenero de obra presta y devuelve en SU almacén', async () => {
    const { user } = view(obra);
    await screen.findByRole('rowheader', { name: 'TL-001' });
    expect(api.getToolLoans).toHaveBeenCalledWith(expect.anything(), OBRA_A.id);
    expect(actions().length).toBeGreaterThanOrEqual(3);
    await user.click(screen.getByRole('button', { name: 'Prestar' }));
    await waitFor(() => expect(api.getInventory).toHaveBeenCalledWith({ no_page: true }, OBRA_A.id));
  });

  it.each([
    ['logística en un almacén', { roles: ['LOGISTICS_COORDINATOR'] }],
    ['un almacenero del Central en un almacén de obra', { roles: ['CENTRAL_WAREHOUSE'], warehouse: { active: OBRA_A } }],
    ['un almacén desactivado', { warehouse: { active: { ...CENTRAL, is_active: false } } }],
    ['un almacén que no opera', { warehouse: { active: { ...CENTRAL, can_operate: false } } }],
  ])('%s: solo lectura en todas las pestañas', async (_, options) => {
    api.getToolLoans.mockResolvedValue(listResponse([closed({ id: 1 })]));
    const { user } = view(options);
    for (const tab of ['Vigentes', 'Por trabajador', 'Hoy', 'Historial']) {
      await user.click(screen.getByRole('tab', { name: tab }));
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(actions()).toHaveLength(0);
      expect(screen.queryByRole('checkbox', { name: /Seleccionar/ })).not.toBeInTheDocument();
    }
  });
});
