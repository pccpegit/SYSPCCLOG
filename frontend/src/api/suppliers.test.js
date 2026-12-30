import { describe, it, expect, vi, beforeEach } from 'vitest';
import client from './client';
import { getAllSuppliers } from './suppliers';

vi.mock('./client', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));

const page = (ids, next) => ({ data: { count: 45, next, results: ids.map((id) => ({ id })) } });

describe('getAllSuppliers (SYSPCC-050)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('recorre todas las páginas: la API entrega 20 por página', async () => {
    client.get
      .mockResolvedValueOnce(page([1, 2], 'http://x/suppliers/?page=2'))
      .mockResolvedValueOnce(page([3, 4], 'http://x/suppliers/?page=3'))
      .mockResolvedValueOnce(page([5], null));

    const all = await getAllSuppliers();

    expect(all.map((s) => s.id)).toEqual([1, 2, 3, 4, 5]);
    expect(client.get).toHaveBeenCalledTimes(3);
    expect(client.get).toHaveBeenNthCalledWith(2, '/suppliers/', { params: { page: 2 } });
  });

  it('con una sola página no pide más', async () => {
    client.get.mockResolvedValueOnce(page([1], null));
    expect(await getAllSuppliers({ is_active: true })).toEqual([{ id: 1 }]);
    expect(client.get).toHaveBeenCalledTimes(1);
    expect(client.get).toHaveBeenCalledWith('/suppliers/', { params: { is_active: true, page: 1 } });
  });

  it('acepta una respuesta sin paginar', async () => {
    client.get.mockResolvedValueOnce({ data: [{ id: 9 }] });
    expect(await getAllSuppliers()).toEqual([{ id: 9 }]);
  });

  it('propaga el error de red para que la pantalla lo maneje', async () => {
    client.get.mockRejectedValueOnce(new Error('boom'));
    await expect(getAllSuppliers()).rejects.toThrow('boom');
  });
});
