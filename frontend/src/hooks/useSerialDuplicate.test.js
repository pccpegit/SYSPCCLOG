import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import useSerialDuplicate from './useSerialDuplicate';
import * as api from '../api/almacen';

vi.mock('../api/almacen');

// SYSPCC-051 (QA) — consulta de serie repetida.
const page = (rows, count = rows.length) => ({ data: { count, results: rows } });
const row = (id) => ({ id, product_code: `EQ-${id}` });
const wait = (ms = 400) => act(() => vi.advanceTimersByTimeAsync(ms));

const mount = (serial, ownId) => renderHook(
  (props) => useSerialDuplicate(props.serial, props.ownId), { initialProps: { serial, ownId } },
);

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers();
  api.findInventoryBySerial.mockResolvedValue(page([]));
});
afterEach(() => vi.useRealTimers());

describe('useSerialDuplicate', () => {
  it.each([[''], ['   '], [null], [undefined]])('sin serie («%s») no consulta', async (serial) => {
    const { result } = mount(serial);
    await wait(1000);
    expect(api.findInventoryBySerial).not.toHaveBeenCalled();
    expect(result.current).toBeNull();
  });

  it('espera la pausa y consulta la serie recortada una sola vez', async () => {
    const { rerender } = mount(' SN-1 ');
    await wait(399);
    expect(api.findInventoryBySerial).not.toHaveBeenCalled();
    await wait(1);
    rerender({ serial: 'SN-1   ' });      // mismo texto con otros espacios
    await wait();
    expect(api.findInventoryBySerial).toHaveBeenCalledExactlyOnceWith('SN-1');
  });

  it('al editar descuenta el propio ítem del nombrado y del conteo', async () => {
    api.findInventoryBySerial.mockResolvedValue(page([row(5), row(8), row(9)]));
    const { result } = mount('SN-1', 5);
    await wait();
    expect(result.current).toMatchObject({ item: row(8), more: 1 });
  });

  it('con más páginas usa el total del servidor', async () => {
    api.findInventoryBySerial.mockResolvedValue(page([row(8)], 30));
    const { result } = mount('SN-1');
    await wait();
    expect(result.current.more).toBe(29);
  });

  it('acepta una respuesta sin paginar', async () => {
    api.findInventoryBySerial.mockResolvedValue({ data: [row(8)] });
    const { result } = mount('SN-1');
    await wait();
    expect(result.current).toMatchObject({ item: row(8), more: 0 });
  });

  it('el aviso de la serie anterior se oculta en cuanto cambia el texto', async () => {
    api.findInventoryBySerial.mockResolvedValueOnce(page([row(8)]));
    const { result, rerender } = mount('SN-1');
    await wait();
    expect(result.current).not.toBeNull();
    rerender({ serial: 'SN-10' });
    expect(result.current).toBeNull();
  });

  it('un fallo posterior no deja el aviso de la consulta anterior', async () => {
    api.findInventoryBySerial.mockResolvedValueOnce(page([row(8)])).mockRejectedValueOnce(new Error('x'));
    const { result, rerender } = mount('SN-1');
    await wait();
    rerender({ serial: 'SN-2' });
    await wait();
    expect(result.current).toBeNull();
  });

  it('al desmontar antes de la pausa no consulta', async () => {
    const { unmount } = mount('SN-1');
    unmount();
    await wait(1000);
    expect(api.findInventoryBySerial).not.toHaveBeenCalled();
  });
});
