import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ActiveWarehouseProvider } from './ActiveWarehouseContext';
import { useActiveWarehouse } from './useActiveWarehouse';
import { useAuth } from './useAuth';
import { storageKey } from '../utils/activeWarehouse';
import { getWarehouseScope } from '../api/almacen';
import { CENTRAL, OBRA_A, OBRA_B, scopeResponse } from '../test/warehouseFixtures';

vi.mock('../api/almacen');
vi.mock('./useAuth', () => ({ useAuth: vi.fn() }));

const KEY = storageKey(5);

function Probe() {
  const w = useActiveWarehouse();
  if (w.loading) return <p>cargando</p>;
  return (
    <div>
      <p data-testid="active">{w.isAll ? 'todos' : w.active?.name ?? 'ninguno'}</p>
      <p data-testid="announcement">{w.announcement}</p>
      {w.error && <p>falló</p>}
      <button type="button" onClick={() => w.setActive(OBRA_A.id)}>obra a</button>
      <button type="button" onClick={() => w.setActive(999)}>ajeno</button>
      <button type="button" onClick={() => w.setActive('all')}>todos</button>
      <button type="button" onClick={w.reload}>recargar</button>
    </div>
  );
}

const view = () => render(<ActiveWarehouseProvider><Probe /></ActiveWarehouseProvider>);
const active = () => screen.getByTestId('active').textContent;
const ready = () => screen.findByTestId('active');
const many = (extra) => scopeResponse({ warehouses: [CENTRAL, OBRA_A, OBRA_B], ...extra });

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  useAuth.mockReturnValue({ currentUser: { id: 5 } });
  getWarehouseScope.mockResolvedValue(many());
});

describe('ActiveWarehouseProvider', () => {
  it('muestra la carga y arranca en el predeterminado', async () => {
    view();
    expect(screen.getByText('cargando')).toBeInTheDocument();
    await ready();
    expect(active()).toBe(CENTRAL.name);
  });

  it('sin almacenes no inventa ninguno', async () => {
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [], default_warehouse_id: null }));
    view();
    await ready();
    expect(active()).toBe('ninguno');
  });

  it('guarda la elección por usuario y la recupera', async () => {
    const user = userEvent.setup();
    const first = view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'obra a' }));
    expect(localStorage.getItem(KEY)).toBe(String(OBRA_A.id));
    expect(screen.getByTestId('announcement')).toHaveTextContent(`Ahora está en ${OBRA_A.name}.`);
    first.unmount();
    view();
    await ready();
    expect(active()).toBe(OBRA_A.name);
  });

  it('la elección de otro usuario no se usa', async () => {
    localStorage.setItem(storageKey(99), String(OBRA_B.id));
    view();
    await ready();
    expect(active()).toBe(CENTRAL.name);
  });

  it('una elección guardada que ya no es accesible vuelve al predeterminado y se borra', async () => {
    localStorage.setItem(KEY, '999');
    view();
    await ready();
    expect(active()).toBe(CENTRAL.name);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('ignora un almacén ajeno y «todos» si no puede ver todos', async () => {
    const user = userEvent.setup();
    localStorage.setItem(KEY, 'all');
    view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'ajeno' }));
    await user.click(screen.getByRole('button', { name: 'todos' }));
    expect(active()).toBe(CENTRAL.name);
  });

  it('Logística puede dejar «todos» guardado', async () => {
    getWarehouseScope.mockResolvedValue(many({ can_view_all: true }));
    localStorage.setItem(KEY, 'all');
    view();
    await ready();
    expect(active()).toBe('todos');
  });

  it('si el alcance cambia al recargar, pasa al predeterminado y lo anuncia', async () => {
    const user = userEvent.setup();
    view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'obra a' }));
    getWarehouseScope.mockResolvedValue(scopeResponse({ warehouses: [OBRA_B], default_warehouse_id: OBRA_B.id }));
    await user.click(screen.getByRole('button', { name: 'recargar' }));
    await waitFor(() => expect(active()).toBe(OBRA_B.name));
    expect(screen.getByTestId('announcement')).toHaveTextContent(/cambió su acceso/i);
  });

  it('una recarga fallida conserva el almacén', async () => {
    const user = userEvent.setup();
    view();
    await ready();
    getWarehouseScope.mockRejectedValue(new Error('red'));
    await user.click(screen.getByRole('button', { name: 'recargar' }));
    await waitFor(() => expect(getWarehouseScope).toHaveBeenCalledTimes(2));
    expect(active()).toBe(CENTRAL.name);
    expect(screen.queryByText('falló')).not.toBeInTheDocument();
  });

  it('si la primera carga falla se puede reintentar', async () => {
    const user = userEvent.setup();
    getWarehouseScope.mockRejectedValueOnce(new Error('red'));
    view();
    expect(await screen.findByText('falló')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'recargar' }));
    await waitFor(() => expect(active()).toBe(CENTRAL.name));
  });

  it('funciona aunque localStorage falle', async () => {
    const user = userEvent.setup();
    const get = vi.spyOn(localStorage, 'getItem').mockImplementation(() => { throw new Error('bloqueado'); });
    const set = vi.spyOn(localStorage, 'setItem').mockImplementation(() => { throw new Error('bloqueado'); });
    view();
    await ready();
    await user.click(screen.getByRole('button', { name: 'obra a' }));
    expect(active()).toBe(OBRA_A.name);
    get.mockRestore();
    set.mockRestore();
  });
});
