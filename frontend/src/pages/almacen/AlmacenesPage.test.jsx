import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import AlmacenesPage from './AlmacenesPage';
import { useAuth } from '../../context/useAuth';
import * as api from '../../api/almacen';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import { WAREHOUSE_ERROR_MESSAGES } from '../../utils/warehouseErrors';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const ROWS = [
  { ...CENTRAL, items_with_stock: 250 },
  { ...OBRA_A, items_with_stock: 0 },
];
const list = (results = ROWS, count = results.length) => ({ data: { count, results } });
const apiError = (code, status = 409) => ({ response: { status, data: { code, detail: 'x' } } });

let reload;
const view = () => {
  reload = vi.fn();
  renderWithProviders(<AlmacenesPage />, { warehouse: { canManage: true, reload } });
  return userEvent.setup();
};
const table = () => screen.findByRole('table', { name: 'Almacenes' });

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ isSuperUser: false });
  api.getWarehouses.mockResolvedValue(list());
  api.getAvailableProjects.mockResolvedValue({ data: [{ id: 11, code: 'BB', name: 'Beta' }] });
  api.createWarehouse.mockResolvedValue({ data: { id: 9, name: 'Almacén de Obra – Beta' } });
  api.updateWarehouse.mockResolvedValue({ data: {} });
});

describe('AlmacenesPage — lista', () => {
  it('muestra nombre, tipo, proyecto, ítems con stock y estado en texto', async () => {
    view();
    const row = within(await table()).getByRole('row', { name: /alfa/i });
    expect(row).toHaveTextContent('Obra');
    expect(row).toHaveTextContent('AA — Alfa');
    expect(row).toHaveTextContent('Activo');
    expect(screen.getByRole('row', { name: /almacén central/i })).toHaveTextContent('250');
    expect(screen.queryByRole('button', { name: 'Desactivar Almacén Central' })).not.toBeInTheDocument();
  });

  it('vacío y error con reintento', async () => {
    api.getWarehouses.mockRejectedValueOnce(new Error('red')).mockResolvedValue(list([]));
    const user = view();
    await user.click(await screen.findByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('Todavía no hay almacenes.')).toBeInTheDocument();
  });

  it('pagina cuando hay más de una página', async () => {
    api.getWarehouses.mockResolvedValue(list(ROWS, 26));
    const user = view();
    await table();
    await user.click(screen.getByRole('button', { name: /siguiente/i }));
    await waitFor(() => expect(api.getWarehouses).toHaveBeenLastCalledWith({ page: 2 }));
  });

  it('enlaza a /sistema solo para el superusuario', async () => {
    useAuth.mockReturnValue({ isSuperUser: true });
    view();
    await table();
    expect(screen.getByRole('link', { name: 'Asignar usuarios a proyectos' })).toHaveAttribute('href', '/sistema');
  });
});

describe('AlmacenesPage — alta', () => {
  async function open(user) {
    await table();
    await user.click(screen.getByRole('button', { name: 'Crear almacén' }));
    return screen.findByRole('dialog', { name: 'Crear almacén de obra' });
  }

  it('crea el almacén de un proyecto sin almacén y recarga lista y alcance', async () => {
    const user = view();
    const dialog = await open(user);
    await user.selectOptions(await within(dialog).findByLabelText(/^proyecto/i), 'BB — Beta');
    await user.click(within(dialog).getByRole('button', { name: 'Crear almacén' }));
    await waitFor(() => expect(api.createWarehouse).toHaveBeenCalledWith({ project: 11 }));
    expect(await screen.findByText('Se creó «Almacén de Obra – Beta».')).toBeInTheDocument();
    expect(reload).toHaveBeenCalled();
    expect(api.getWarehouses).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('exige el proyecto y asocia el error al campo', async () => {
    const user = view();
    const dialog = await open(user);
    const select = await within(dialog).findByLabelText(/^proyecto/i);
    await user.click(within(dialog).getByRole('button', { name: 'Crear almacén' }));
    expect(select).toHaveAttribute('aria-invalid', 'true');
    expect(select).toHaveAccessibleDescription('Elija el proyecto.');
    await waitFor(() => expect(select).toHaveFocus());
    expect(api.createWarehouse).not.toHaveBeenCalled();
  });

  it('WAREHOUSE_PROJECT_EXISTS: lo explica y vuelve a pedir los proyectos', async () => {
    api.createWarehouse.mockRejectedValue(apiError('WAREHOUSE_PROJECT_EXISTS'));
    const user = view();
    const dialog = await open(user);
    await user.selectOptions(await within(dialog).findByLabelText(/^proyecto/i), 'BB — Beta');
    await user.click(within(dialog).getByRole('button', { name: 'Crear almacén' }));
    expect(await within(dialog).findByText(WAREHOUSE_ERROR_MESSAGES.WAREHOUSE_PROJECT_EXISTS)).toBeInTheDocument();
    await waitFor(() => expect(api.getAvailableProjects).toHaveBeenCalledTimes(2));
  });

  it('muestra el error de validación del nombre en su campo', async () => {
    api.createWarehouse.mockRejectedValue({ response: { status: 400, data: { detail: { name: ['Nombre demasiado largo.'] } } } });
    const user = view();
    const dialog = await open(user);
    await user.selectOptions(await within(dialog).findByLabelText(/^proyecto/i), 'BB — Beta');
    await user.type(within(dialog).getByLabelText(/nombre del almacén/i), 'Mi almacén');
    await user.click(within(dialog).getByRole('button', { name: 'Crear almacén' }));
    expect(await within(dialog).findByText('Nombre demasiado largo.')).toBeInTheDocument();
    expect(api.createWarehouse).toHaveBeenCalledWith({ project: 11, name: 'Mi almacén' });
  });

  it('sin proyectos disponibles lo dice', async () => {
    api.getAvailableProjects.mockResolvedValue({ data: [] });
    const user = view();
    const dialog = await open(user);
    expect(await within(dialog).findByText('Todos los proyectos activos ya tienen su almacén.')).toBeInTheDocument();
  });

  it('error al cargar los proyectos con reintento; Esc cierra', async () => {
    api.getAvailableProjects.mockRejectedValueOnce(new Error('red'));
    const user = view();
    const dialog = await open(user);
    await user.click(await within(dialog).findByRole('button', { name: 'Reintentar' }));
    expect(await within(dialog).findByLabelText(/^proyecto/i)).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('AlmacenesPage — edición', () => {
  it('renombra', async () => {
    const user = view();
    await table();
    await user.click(screen.getByRole('button', { name: `Renombrar ${OBRA_A.name}` }));
    const input = screen.getByLabelText(/nombre del almacén/i);
    expect(input).toHaveFocus();
    await user.clear(input);
    await user.click(screen.getByRole('button', { name: 'Guardar' }));
    expect(input).toHaveAccessibleDescription('Escriba el nombre.');
    await user.type(input, 'Obra Norte');
    await user.click(screen.getByRole('button', { name: 'Guardar' }));
    await waitFor(() => expect(api.updateWarehouse).toHaveBeenCalledWith(OBRA_A.id, { name: 'Obra Norte' }));
    expect(await screen.findByText('Nombre guardado.')).toBeInTheDocument();
  });

  it.each([
    [true, 'Desactivar', false],
    [false, 'Activar', true],
  ])('activo=%s: «%s» pide confirmación y envía is_active=%s', async (isActive, verb, next) => {
    api.getWarehouses.mockResolvedValue(list([{ ...OBRA_A, is_active: isActive, items_with_stock: 0 }]));
    const user = view();
    await table();
    await user.click(screen.getByRole('button', { name: `${verb} ${OBRA_A.name}` }));
    expect(api.updateWarehouse).not.toHaveBeenCalled();
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: verb }));
    await waitFor(() => expect(api.updateWarehouse).toHaveBeenCalledWith(OBRA_A.id, { is_active: next }));
    await waitFor(() => expect(reload).toHaveBeenCalled());
  });

  it.each([
    ['WAREHOUSE_HAS_STOCK', '', WAREHOUSE_ERROR_MESSAGES.WAREHOUSE_HAS_STOCK],
    ['WAREHOUSE_HAS_STOCK', 'Todavía tiene stock; envíelo desde «Traslados».', 'envíelo desde «Traslados»'],
    ['WAREHOUSE_PROTECTED', 'x', WAREHOUSE_ERROR_MESSAGES.WAREHOUSE_PROTECTED],
  ])('%s se explica en español (detalle «%s»)', async (code, detail, expected) => {
    api.updateWarehouse.mockRejectedValue({ response: { status: 409, data: { code, detail } } });
    const user = view();
    await table();
    await user.click(screen.getByRole('button', { name: `Desactivar ${OBRA_A.name}` }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Desactivar' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(expected);
  });

  it('un 404 del almacén recarga el alcance', async () => {
    api.updateWarehouse.mockRejectedValue(apiError('WAREHOUSE_NOT_FOUND', 404));
    const user = view();
    await table();
    await user.click(screen.getByRole('button', { name: `Desactivar ${OBRA_A.name}` }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Desactivar' }));
    await waitFor(() => expect(reload).toHaveBeenCalled());
  });
});
