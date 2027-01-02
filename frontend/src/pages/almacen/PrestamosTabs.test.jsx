import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import { CENTRAL } from '../../test/warehouseFixtures';
import { LOAN_ITEMS, SUMMARY, apiError, listResponse, makeLoan } from '../../test/loanFixtures';
import PrestamosPage from './PrestamosPage';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';
import { useAuth } from '../../context/useAuth';
import { localISODate } from '../../utils/almacen';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const TODAY = localISODate();

function view({ tab, warehouse, roles = ['CENTRAL_WAREHOUSE'] } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: 1, roles: [] } });
  renderWithProviders(
    <LoanSummaryProvider><PrestamosPage /></LoanSummaryProvider>,
    { route: `/almacen/prestamos${tab ? `?tab=${tab}` : ''}`, warehouse },
  );
  return userEvent.setup();
}

const LOGISTICS = { roles: ['LOGISTICS_CHIEF'], warehouse: { active: null, isAll: true } };

beforeEach(() => {
  vi.resetAllMocks();
  api.getToolLoanSummary.mockResolvedValue({ data: SUMMARY });
  api.getToolLoans.mockResolvedValue(listResponse([makeLoan()]));
  api.getInventory.mockResolvedValue({ data: LOAN_ITEMS });
});

describe('«Solo vencidos»', () => {
  it('the card and the checkbox switch the same filter', async () => {
    const user = view();
    const card = await screen.findByRole('button', { name: /^Vencidos: 1\./ });
    expect(card).toHaveAttribute('aria-pressed', 'false');
    await user.click(card);
    expect(card).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('checkbox', { name: 'Solo vencidos' })).toBeChecked();
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      { status: 'overdue', page: 1, page_size: 25 }, CENTRAL.id,
    ));
    await user.click(screen.getByRole('checkbox', { name: 'Solo vencidos' }));
    expect(card).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      { status: 'open', page: 1, page_size: 25 }, CENTRAL.id,
    ));
  });
});

describe('«Por trabajador»', () => {
  const ROW = {
    worker: { personal_id: 41, name: 'PRUEBA UNO, Trabajador', position: 'Soldador', key: 'p:41', is_active: false },
    open_loans: 2, overdue_loans: 1, oldest_loan_date: '2026-01-05',
  };
  const SECOND = makeLoan({ id: 89, inventory: { id: 600, product_code: 'TL-002', description: 'SIERRA' } });

  beforeEach(() => {
    api.getToolLoanWorkers.mockResolvedValue(listResponse([ROW]));
    api.getToolLoans.mockResolvedValue(listResponse([makeLoan(), SECOND]));
  });

  const pickWorker = async (user) => {
    await user.type(screen.getByLabelText(/Buscar trabajador/), 'prueba');
    await waitFor(() => expect(api.getToolLoanWorkers).toHaveBeenLastCalledWith(
      { search: 'prueba', page: 1, page_size: 25 }, CENTRAL.id,
    ));
    await screen.findByRole('button', { name: /PRUEBA UNO/ });
    await new Promise((resolve) => setTimeout(resolve, 0));
    await user.keyboard('{Enter}');
    return screen.findByRole('heading', { name: 'PRUEBA UNO, Trabajador' });
  };

  it('lists what each one holds', async () => {
    view({ tab: 'trabajador' });
    const row = await screen.findByRole('button', { name: /PRUEBA UNO/ });
    expect(row).toHaveTextContent('2 préstamos a cargo');
    expect(row).toHaveTextContent('05/01/2026');
    expect(row).toHaveTextContent('1 vencido');
    expect(row).toHaveTextContent('Cesado');
  });

  it('is solved with the keyboard: type, Enter, «Devolver todo»', async () => {
    const user = view({ tab: 'trabajador' });
    const heading = await pickWorker(user);
    expect(heading).toHaveFocus();
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', worker_key: 'p:41', page: 1, page_size: 25 }, CENTRAL.id);
    await user.click(await screen.findByRole('button', { name: 'Devolver todo' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getAllByLabelText(/Cantidad/)).toHaveLength(2);
    expect(api.getToolLoans).toHaveBeenCalledWith({ status: 'open', worker_key: 'p:41', page: 1, page_size: 100 }, CENTRAL.id);
  });

  it('«Devolver todo» walks every page', async () => {
    api.getToolLoans.mockImplementation(async (params) => {
      if (params.page_size !== 100) return listResponse([makeLoan()], 2);
      return { data: { count: 2, next: params.page === 1 ? 'x' : null, results: params.page === 1 ? [makeLoan()] : [SECOND] } };
    });
    const user = view({ tab: 'trabajador' });
    await pickWorker(user);
    await user.click(await screen.findByRole('button', { name: 'Devolver todo' }));
    expect(within(await screen.findByRole('dialog')).getAllByLabelText(/Cantidad/)).toHaveLength(2);
  });

  it('says that a complete DNI or fotocheck also works', async () => {
    view({ tab: 'trabajador' });
    const box = await screen.findByRole('searchbox', { name: 'Buscar trabajador con préstamos vigentes' });
    expect(box).toHaveAttribute('placeholder', 'Nombre, o DNI o fotocheck completos');
    expect(box).toHaveAccessibleDescription(/DNI o fotocheck completos/);
  });

  it('returns one line and goes back to the search', async () => {
    const user = view({ tab: 'trabajador' });
    await pickWorker(user);
    await user.click(await screen.findByRole('button', { name: 'Devolver TL-002' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getAllByLabelText(/Cantidad/)).toHaveLength(1);
    await user.click(dialog.getByRole('button', { name: 'Cancelar' }));
    await user.click(screen.getByRole('button', { name: 'Buscar otro trabajador' }));
    await waitFor(() => expect(screen.getByLabelText(/Buscar trabajador/)).toHaveFocus());
  });

  it('is read only for Logistics', async () => {
    const user = view({ tab: 'trabajador', ...LOGISTICS });
    await user.click(await screen.findByRole('button', { name: /PRUEBA UNO/ }));
    await screen.findByRole('rowheader', { name: 'TL-002' });
    expect(screen.queryByRole('button', { name: /Devolver/ })).not.toBeInTheDocument();
  });

  it('has error and empty states', async () => {
    api.getToolLoanWorkers.mockRejectedValueOnce(apiError(500, 'X', 'x'));
    api.getToolLoanWorkers.mockResolvedValue(listResponse([]));
    const user = view({ tab: 'trabajador' });
    await screen.findByText('No se pudieron cargar los trabajadores.');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('Nadie tiene préstamos vigentes.')).toBeInTheDocument();
  });
});

const ret = (id, quantity, condition, label, on = TODAY) => ({
  id, quantity, condition, condition_display: label, returned_on: on, note: condition === 'OK' ? '' : 'Detalle',
});

describe('«Hoy»', () => {
  // Out today: 5 (one fully back, one partly, mixed conditions). Back today: 2 + 1 + 1 + 3 (older loan).
  const DAY = [
    makeLoan({
      id: 1, loan_date: TODAY, quantity: '2.000', closed_quantity: '2.000', pending_quantity: '0.000', status: 'closed',
      kind: 'DAILY', kind_display: 'Diario', returns: [ret(10, '2.000', 'OK', 'Bien')],
    }),
    makeLoan({
      id: 2, loan_date: TODAY, quantity: '3.000', closed_quantity: '2.000', pending_quantity: '1.000',
      inventory: { id: 600, product_code: 'TL-002', description: 'SIERRA' },
      returns: [ret(11, '1.000', 'DAMAGED', 'Dañado'), ret(12, '1.000', 'LOST', 'Perdido')],
    }),
    makeLoan({
      id: 3, loan_date: '2026-01-05', quantity: '3.000', closed_quantity: '3.000', pending_quantity: '0.000', status: 'closed',
      kind: 'DAILY', kind_display: 'Diario', inventory: { id: 513, product_code: 'EQ-002', description: 'TALADRO' },
      returns: [ret(13, '3.000', 'OK', 'Bien'), ret(14, '1.000', 'OK', 'Bien', '2026-01-06')],
    }),
  ];

  beforeEach(() => { api.getToolLoans.mockResolvedValue(listResponse(DAY)); });

  it('totals partial and mixed returns and marks what is still out', async () => {
    view({ tab: 'hoy' });
    expect(await screen.findByText('Salió: 5 · Volvió: 7 · Sigue fuera: 1')).toBeInTheDocument();
    expect(api.getToolLoans).toHaveBeenCalledWith(
      { date: TODAY, with_returns: true, status: 'all', page: 1, page_size: 100 }, CENTRAL.id,
    );
    const out = within(screen.getByRole('table', { name: 'Lo que salió hoy' }));
    expect(out.getAllByRole('row')).toHaveLength(3);
    expect(out.getByText('Volvió en parte: falta 1')).toBeInTheDocument();
    const back = within(screen.getByRole('table', { name: 'Lo que volvió hoy' }));
    expect(back.getAllByRole('row')).toHaveLength(5);
    expect(back.getByText('Perdido')).toBeInTheDocument();
    expect(back.getByText('Dañado')).toBeInTheDocument();
  });

  it('walks every page so the totals are complete, and says so when they are not', async () => {
    api.getToolLoans.mockImplementation(async ({ page }) => ({
      data: { count: 1500, next: 'x', results: Array.from({ length: 100 }, (_, i) => makeLoan({ id: page * 1000 + i, loan_date: TODAY, quantity: '1.000', pending_quantity: '1.000', returns: [] })) },
    }));
    view({ tab: 'hoy' });
    expect(await screen.findByText(/Totales parciales: solo se cuentan 1,000 de 1,500/, {}, { timeout: 5000 })).toBeInTheDocument();
    expect(api.getToolLoans).toHaveBeenCalledTimes(10);
  }, 20000);

  it('asks again for the chosen day and rejects a future one', async () => {
    view({ tab: 'hoy' });
    await screen.findByText(/Salió: 5/);
    const date = screen.getByLabelText('Fecha del reporte');
    fireEvent.change(date, { target: { value: '2099-01-01' } });
    expect(screen.getByText('La fecha no puede ser futura.')).toBeInTheDocument();
    expect(screen.queryByText(/Salió: /)).not.toBeInTheDocument();
    api.getToolLoans.mockResolvedValue(listResponse([]));
    fireEvent.change(date, { target: { value: '2026-01-02' } });
    expect(await screen.findByText('No hubo préstamos ni devoluciones el 02/01/2026.')).toBeInTheDocument();
  });

  it('retries after an error', async () => {
    api.getToolLoans.mockRejectedValueOnce(apiError(500, 'X', 'Falló el reporte.'));
    const user = view({ tab: 'hoy' });
    expect(await screen.findByText('Falló el reporte.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText(/Salió: 5/)).toBeInTheDocument();
  });

  it('is read only for Logistics', async () => {
    view({ tab: 'hoy', ...LOGISTICS });
    await screen.findByText(/Salió: 5/);
    expect(screen.queryByRole('button', { name: /Volver a prestar/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole('columnheader', { name: 'Almacén' })).toHaveLength(2);
  });

  it('«Volver a prestar» fills the form with the returned items, confirms before replacing and saves', async () => {
    api.createToolLoans.mockResolvedValue({ data: { loans: [makeLoan(), makeLoan({ id: 99 })] } });
    api.lookupPersonal.mockResolvedValue({ data: [] });
    const user = view({ tab: 'hoy' });
    await screen.findByText(/Salió: 5/);

    // Something typed in the form first.
    await user.click(screen.getByRole('button', { name: 'Prestar' }));
    const region = () => within(screen.getByRole('region', { name: 'Prestar' }));
    await waitFor(() => expect(region().getByRole('combobox', { name: /Trabajador/ })).toHaveFocus());
    await user.type(region().getByLabelText(/^Cantidad/), '1');

    const relend = screen.getAllByRole('button', { name: /Volver a prestar a PRUEBA UNO/ })[0];
    await user.click(relend);
    let confirm = within(screen.getByRole('dialog', { name: '¿Reemplazar lo escrito?' }));
    await user.click(confirm.getByRole('button', { name: 'Seguir editando' }));
    expect(region().getByLabelText(/^Cantidad/)).toHaveValue('1');

    await user.click(relend);
    confirm = within(screen.getByRole('dialog', { name: '¿Reemplazar lo escrito?' }));
    await user.click(confirm.getByRole('button', { name: 'Reemplazar' }));
    expect(await region().findByRole('group', { name: /Trabajador/ })).toHaveTextContent('PRUEBA UNO');
    expect(region().getByLabelText(/^Tipo/)).toHaveValue('DAILY');
    await user.click(region().getByRole('button', { name: 'Registrar préstamo' }));
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    // TL-001 (2) and the serialized EQ-002, which goes one at a time.
    expect(api.createToolLoans.mock.calls[0][0]).toMatchObject({
      personal: 41, kind: 'DAILY', items: [{ inventory_id: 512, quantity: 2 }, { inventory_id: 513, quantity: 1 }],
    });
  });
});

describe('«Historial»', () => {
  const CANCELLED = makeLoan({ id: 7, status: 'cancelled' });

  beforeEach(() => { api.getToolLoans.mockResolvedValue(listResponse([CANCELLED])); });

  it('filters by state, kind, dates and search', async () => {
    const user = view({ tab: 'historial' });
    expect(await screen.findByText('Anulado')).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Estado'), 'closed');
    await user.selectOptions(screen.getByLabelText('Tipo'), 'FIELD');
    fireEvent.change(screen.getByLabelText('Prestado desde'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('Prestado hasta'), { target: { value: '2026-01-31' } });
    await user.type(screen.getByLabelText('Buscar'), 'amol');
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith({
      status: 'closed', kind: 'FIELD', date_from: '2026-01-01', date_to: '2026-01-31', search: 'amol', page: 1, page_size: 25,
    }, CENTRAL.id));
    await user.click(screen.getByRole('button', { name: 'Limpiar filtros' }));
    expect(screen.getByLabelText('Buscar')).toHaveFocus();
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith({ status: 'all', page: 1, page_size: 25 }, CENTRAL.id));
  });

  it('filters the cancelled ones', async () => {
    const user = view({ tab: 'historial' });
    await screen.findByText('Anulado');
    await user.selectOptions(screen.getByLabelText('Estado'), 'Anulados');
    await waitFor(() => expect(api.getToolLoans).toHaveBeenLastCalledWith(
      { status: 'cancelled', page: 1, page_size: 25 }, CENTRAL.id,
    ));
  });

  it('does not ask with an inverted range', async () => {
    view({ tab: 'historial' });
    await screen.findByText('Anulado');
    fireEvent.change(screen.getByLabelText('Prestado desde'), { target: { value: '2026-02-01' } });
    fireEvent.change(screen.getByLabelText('Prestado hasta'), { target: { value: '2026-01-01' } });
    expect(screen.getByLabelText('Prestado hasta')).toHaveAccessibleDescription('La fecha inicial no puede ser posterior a la final.');
    expect(screen.getByRole('alert')).toHaveTextContent('Corrija el rango');
    expect(screen.getByText('Corrija el rango de fechas para ver los préstamos.')).toBeInTheDocument();
    expect(api.getToolLoans.mock.calls.some(([p]) => p.invalid || p.date_from > p.date_to)).toBe(false);
  });

  it('shows the server error of a date next to its field', async () => {
    const user = view({ tab: 'historial' });
    await screen.findByText('Anulado');
    api.getToolLoans.mockRejectedValue({ response: { status: 400, data: { detail: { date_from: ['Fecha no válida.'] } } } });
    fireEvent.change(screen.getByLabelText('Prestado desde'), { target: { value: '2026-01-01' } });
    await waitFor(() => expect(screen.getByLabelText('Prestado desde')).toHaveAccessibleDescription('Fecha no válida.'));
    expect(screen.getByLabelText('Prestado desde')).toHaveAttribute('aria-invalid', 'true');
    await user.click(screen.getByRole('button', { name: 'Limpiar filtros' }));
  });

  it('opens the detail with returns, author and cancellation reason; Logistics reads the same', async () => {
    api.getToolLoan.mockRejectedValueOnce(apiError(500, 'X', 'No disponible.'));
    api.getToolLoan.mockResolvedValue({
      data: makeLoan({
        id: 7, status: 'cancelled', cancel_reason: 'Registrado por error', cancelled_at: '2026-01-05T15:00:00Z',
        registered_by: { id: 2, full_name: 'Almacenero Prueba' },
        returns: [{ ...ret(1, '1.000', 'DAMAGED', 'Dañado', '2026-01-06'), received_by: { full_name: 'Otro Prueba' } }],
      }),
    });
    const user = view({ tab: 'historial', ...LOGISTICS });
    await user.click(await screen.findByRole('button', { name: /Ver el préstamo de TL-001/ }));
    const dialog = within(screen.getByRole('dialog'));
    await user.click(await dialog.findByRole('button', { name: 'Reintentar' }));
    expect(await dialog.findByText('Registrado por error')).toBeInTheDocument();
    expect(dialog.getByText(/Almacenero Prueba/)).toBeInTheDocument();
    expect(dialog.getByText('06/01/2026 · 1 UND · Dañado')).toBeInTheDocument();
    expect(api.getToolLoan).toHaveBeenCalledWith(7);
    expect(screen.queryByRole('button', { name: /Anular|Devolver|Prestar/ })).not.toBeInTheDocument();
  });
});
