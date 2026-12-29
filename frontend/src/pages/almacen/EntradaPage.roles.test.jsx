import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/renderWithProviders';
import { makeItem } from '../../test/almacenFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import EntradaPage from './EntradaPage';
import * as api from '../../api/almacen';
import { WAREHOUSE_ERROR_MESSAGES } from '../../utils/warehouseErrors';

vi.mock('../../api/almacen');

const ITEM = makeItem({ id: 1, product_code: 'EPP000001', description: 'Casco blanco', unit: 'EA', total_stock: 4 });

beforeEach(() => {
  vi.clearAllMocks();
  api.getInventory.mockResolvedValue({ data: [ITEM] });
  api.registerEntryBatch.mockResolvedValue({ data: { id: 5, group_number: 'ENT-2026-G0001', movements: [{ id: 50 }] } });
});

// SYSPCC-045: el almacén ya no se elige por rol en el formulario; es el almacén activo del módulo.
const view = (warehouse) => renderWithProviders(<EntradaPage />, { warehouse });
const ready = () => screen.findByRole('combobox', { name: /ítem 1/i });
const registeringIn = () => screen.getByRole('group', { name: 'Almacén del registro' });

async function fillAndSubmit(user) {
  await user.click(await ready());
  await user.click(await screen.findByRole('option', { name: /casco blanco/i }));
  await user.type(screen.getByLabelText(/cantidad ingresada/i), '3');
  await user.click(screen.getByRole('button', { name: /^registrar ingreso/i }));
  await waitFor(() => expect(api.registerEntryBatch).toHaveBeenCalledTimes(1));
}

describe('EntradaPage — almacén activo', () => {
  it.each([CENTRAL, OBRA_A])('muestra y envía «$name»', async (active) => {
    const user = userEvent.setup();
    view({ active });
    await ready();
    expect(registeringIn()).toHaveTextContent(`Registrando en: ${active.name}`);
    expect(screen.queryByRole('combobox', { name: /^almacén/i })).not.toBeInTheDocument();
    expect(api.getInventory).toHaveBeenCalledWith({ no_page: true }, active.id);
    await fillAndSubmit(user);
    expect(api.registerEntryBatch.mock.calls[0][1]).toBe(active.id);
    expect(api.registerEntryBatch.mock.calls[0][0]).not.toHaveProperty('warehouse');
  });

  it('en obra no ofrece transferencia entre pisos ni habla de ubicaciones pendientes', async () => {
    const user = userEvent.setup();
    view({ active: OBRA_A });
    await ready();
    expect(screen.queryByRole('checkbox', { name: /transferencia interna/i })).not.toBeInTheDocument();
    await fillAndSubmit(user);
    expect(await screen.findByRole('heading', { name: 'Ingreso registrado' })).toBeInTheDocument();
    expect(screen.queryByText(/pendiente.* de ubicar/i)).not.toBeInTheDocument();
  });

  it('con «Todos los almacenes» pide elegir uno, explica por qué y no carga el formulario', async () => {
    const user = userEvent.setup();
    const setActive = vi.fn();
    view({ active: null, isAll: true, warehouses: [CENTRAL, OBRA_A], setActive });
    expect(screen.getByRole('heading', { name: 'Elija un almacén' })).toBeInTheDocument();
    expect(screen.getByText(/solo sirve para consultar/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /registrar ingreso/i })).not.toBeInTheDocument();
    expect(api.getInventory).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: OBRA_A.name }));
    expect(setActive).toHaveBeenCalledWith(OBRA_A.id);
  });

  it.each([
    [{ is_active: false }, 'Almacén desactivado'],
    [{ can_operate: false }, 'Solo consulta'],
  ])('%o no deja registrar', (patch, title) => {
    view({ active: { ...OBRA_A, ...patch } });
    expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
    expect(api.getInventory).not.toHaveBeenCalled();
  });

  it.each(['WAREHOUSE_FORBIDDEN', 'WAREHOUSE_NOT_FOUND'])('%s: avisa en español y recarga el alcance', async (code) => {
    const user = userEvent.setup();
    const reload = vi.fn();
    api.registerEntryBatch.mockRejectedValue({ response: { status: 403, data: { code } } });
    view({ active: OBRA_A, reload });
    await fillAndSubmit(user);
    expect((await screen.findAllByText(WAREHOUSE_ERROR_MESSAGES[code])).length).toBeGreaterThan(0);
    expect(reload).toHaveBeenCalled();
  });

  it('WAREHOUSE_INACTIVE se explica sin recargar el alcance', async () => {
    const user = userEvent.setup();
    const reload = vi.fn();
    api.registerEntryBatch.mockRejectedValue({ response: { status: 400, data: { code: 'WAREHOUSE_INACTIVE' } } });
    view({ active: OBRA_A, reload });
    await fillAndSubmit(user);
    expect((await screen.findAllByText(WAREHOUSE_ERROR_MESSAGES.WAREHOUSE_INACTIVE)).length).toBeGreaterThan(0);
    expect(reload).not.toHaveBeenCalled();
  });

  it('avisa a la cabecera que hay datos escritos', async () => {
    const user = userEvent.setup();
    const setDirty = vi.fn();
    view({ active: OBRA_A, setDirty });
    await ready();
    expect(setDirty).toHaveBeenLastCalledWith(false);
    await user.type(screen.getByLabelText(/proveedor/i), 'x');
    expect(setDirty).toHaveBeenLastCalledWith(true);
  });

  it('WAREHOUSE_FORBIDDEN muestra la explicación del servidor', async () => {
    const user = userEvent.setup();
    const detail = 'Solo puede entregar material a trabajadores desde el almacén que tiene a su cargo.';
    api.registerEntryBatch.mockRejectedValue({ response: { status: 403, data: { code: 'WAREHOUSE_FORBIDDEN', detail } } });
    view({ active: OBRA_A });
    await fillAndSubmit(user);
    expect((await screen.findAllByText(detail)).length).toBeGreaterThan(0);
  });
});
