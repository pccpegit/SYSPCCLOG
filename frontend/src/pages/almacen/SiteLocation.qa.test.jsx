import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import { SUMMARY, exactItem, makeItem, page } from '../../test/almacenFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import InventarioPage from './InventarioPage';
import SalidaPage from './SalidaPage';
import * as api from '../../api/almacen';
import { useAuth } from '../../context/useAuth';

vi.mock('../../api/almacen');
vi.mock('../../api/core', () => ({ getProjects: vi.fn(() => Promise.resolve({ data: [] })) }));
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-046 · QA — casos que faltaban de la casilla de ubicación y de la Salida en obra.

const ITEMS = [
  makeItem({ id: 1, product_code: 'EPP000001', description: 'Casco blanco', total_stock: 3, scope_location: '' }),
  exactItem({ id: 2, product_code: 'EPP000002', description: 'Guantes', total_stock: 9, scope_location: 'Estante 2' }),
];
const OBRA = { active: OBRA_A };

const input = (code) => screen.findByRole('textbox', { name: new RegExp(`^Ubicación de ${code},`) });
const rejection = (data, status = 400) => Object.assign(new Error('x'), { response: { status, data } });

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'], currentUser: { id: 1, roles: [] } });
  api.getInventory.mockResolvedValue(page(ITEMS));
  api.getCategories.mockResolvedValue({ data: [] });
  api.getSummary.mockResolvedValue({ data: SUMMARY });
  api.getMovementSummary.mockResolvedValue(page([], { meta: { totals: { closing: 0 } } }));
  api.getMovements.mockResolvedValue({ data: { results: [] } });
  api.setItemLocation.mockImplementation((id, location) => Promise.resolve({ data: { inventory: id, warehouse: OBRA_A, location } }));
});

describe('Inventario en obra — lo que manda es la respuesta del servidor', () => {
  const view = () => renderWithProviders(<InventarioPage />, { warehouse: OBRA });

  it('pinta el texto normalizado que devuelve el servidor', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockResolvedValue({ data: { inventory: 1, warehouse: OBRA_A, location: 'Patio norte' } });
    view();
    const first = await input('EPP000001');
    await user.type(first, 'Patio     norte{Enter}');
    await waitFor(() => expect(first).toHaveValue('Patio norte'));
    expect(screen.getByTestId('location-status')).toHaveTextContent('guardada: Patio norte.');
  });

  it('el 400 de validación del campo se muestra en su fila con el texto del servidor', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockRejectedValue(rejection({
      error: true, status_code: 400, detail: { location: ['La ubicación contiene caracteres no válidos.'] },
    }));
    view();
    const first = await input('EPP000001');
    await user.type(first, 'A1{Enter}');
    await waitFor(() => expect(first).toHaveAccessibleDescription('La ubicación contiene caracteres no válidos.'));
    expect(first).toHaveAttribute('aria-invalid', 'true');
  });

  it('tras un error, Escape vuelve a lo guardado y ya no queda nada pendiente', async () => {
    const user = userEvent.setup();
    const setDirty = vi.fn();
    api.setItemLocation.mockRejectedValueOnce(rejection({ detail: 'Falló.' }));
    renderWithProviders(<InventarioPage />, { warehouse: { ...OBRA, setDirty } });
    const second = await input('EPP000002');
    await user.clear(second);
    await user.type(second, 'Otro{Enter}');
    await screen.findByRole('button', { name: /reintentar/i });
    await user.click(second);
    await user.keyboard('{Escape}');
    expect(second).toHaveValue('Estante 2');
    expect(second).not.toHaveAttribute('aria-invalid');
    expect(screen.queryByRole('button', { name: /reintentar/i })).not.toBeInTheDocument();
    expect(setDirty).toHaveBeenLastCalledWith(false);
    expect(api.setItemLocation).toHaveBeenCalledTimes(1);
  });

  it('corregir lo escrito tras un error guarda el texto nuevo', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockRejectedValueOnce(rejection({ detail: 'Falló.' }));
    view();
    const first = await input('EPP000001');
    await user.type(first, 'A1{Enter}');
    await screen.findByRole('button', { name: /reintentar/i });
    await user.type(first, '2');
    await user.tab();
    expect(api.setItemLocation).toHaveBeenLastCalledWith(1, 'A12', OBRA_A.id);
    await waitFor(() => expect(first).toHaveAccessibleDescription(/guardado/i));
  });

  it('si el guardado falla cuando la fila ya no está, avisa y la lista sobre la tabla', async () => {
    const user = userEvent.setup();
    let fail;
    api.setItemLocation.mockReturnValue(new Promise((_resolve, reject) => { fail = reject; }));
    api.getInventory.mockImplementation(({ search }) => Promise.resolve(
      page(search === 'Guantes' ? [ITEMS[1]] : ITEMS),
    ));
    view();
    await user.type(await input('EPP000001'), 'A1{Enter}');
    await user.type(screen.getByRole('searchbox', { name: 'Buscar' }), 'Guantes');
    await waitFor(
      () => expect(screen.queryByRole('textbox', { name: /^Ubicación de EPP000001,/ })).not.toBeInTheDocument(),
      { timeout: 3000 },
    );
    await act(async () => fail(rejection({ detail: 'Sin conexión.' }, 500)));

    expect(screen.getByRole('button', { name: 'Ver el ítem EPP000001' })).toBeInTheDocument();
    expect(screen.getByText('EPP000001: «A1». Sin conexión.')).toBeInTheDocument();
    // El aviso flotante, además del anuncio y la lista.
    expect(screen.getAllByText(/No se guardó la ubicación de EPP000001\. Sin conexión\./).length).toBeGreaterThan(1);
  });
});

describe('Salida — qué ubicación acompaña al ítem', () => {
  const pick = async (user, typed) => {
    await user.click(await screen.findByRole('combobox', { name: /ítem 1/i }));
    if (typed) await user.keyboard(typed);
  };

  beforeEach(() => api.getInventory.mockResolvedValue({ data: ITEMS }));

  it('en obra muestra y busca la ubicación libre, sin posiciones del Central', async () => {
    const user = userEvent.setup();
    renderWithProviders(<SalidaPage />, { warehouse: OBRA });
    await pick(user, 'estante 2');
    const options = screen.getAllByRole('option');
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent('Ubicación: Estante 2');
    expect(options[0]).not.toHaveTextContent('F3-2');
    await user.click(options[0]);
    expect(screen.getByText('Estante 2', { selector: 'span' })).toBeInTheDocument();
  });

  it('en obra un ítem sin ubicación lo dice', async () => {
    const user = userEvent.setup();
    renderWithProviders(<SalidaPage />, { warehouse: OBRA });
    await pick(user, 'casco');
    expect(screen.getByRole('option', { name: /casco/i })).toHaveTextContent('Sin ubicación');
  });

  it('en el Central sigue la de pabellón y no se busca por texto de obra', async () => {
    useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'] });
    const user = userEvent.setup();
    renderWithProviders(<SalidaPage />, { warehouse: { active: CENTRAL } });
    await pick(user);
    expect(screen.getByRole('option', { name: /guantes/i })).toHaveTextContent(`Ubicación ${ITEMS[1].location}`);
    expect(screen.getByRole('option', { name: /casco/i })).toHaveTextContent('Pendiente de ubicar');
    await user.keyboard('estante');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
  });
});
