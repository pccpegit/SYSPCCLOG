import { describe, it, expect, vi, beforeEach } from 'vitest';

// SYSPCC-051 (QA) — contrato de las funciones de préstamos contra la API de `tool-loans/`.
vi.mock('./client', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import client from './client';
import * as api from './almacen';

beforeEach(() => {
  vi.clearAllMocks();
  Object.values(client).forEach((fn) => fn.mockResolvedValue({ data: {} }));
});

const URL = '/warehouse/tool-loans/';

describe('api/almacen — préstamos, lecturas', () => {
  it.each([
    ['vigentes', { status: 'open', page: 1, page_size: 25 }],
    ['por trabajador', { status: 'open', worker_key: 'p:41', page: 2, page_size: 100 }],
    ['hoy', { date: '2027-01-02', with_returns: true, status: 'all' }],
    ['historial con rango', { status: 'cancelled', kind: 'FIELD', date_from: '2027-01-01', date_to: '2027-01-31', search: 'x' }],
    ['vencidos', { status: 'overdue', personal: 41, inventory: 512 }],
  ])('getToolLoans: %s', (_, params) => {
    api.getToolLoans(params, 3);
    expect(client.get).toHaveBeenCalledExactlyOnceWith(URL, { params: { ...params, warehouse: 3 } });
  });

  it('con «Todos» no viaja `warehouse` en ninguna lectura', () => {
    api.getToolLoans({ status: 'open' }, null);
    api.getToolLoanWorkers({ search: 'ana' }, null);
    api.getToolLoanSummary(null);
    const sent = client.get.mock.calls.map(([, config]) => config?.params ?? {});
    sent.forEach((params) => expect(params).not.toHaveProperty('warehouse', expect.anything()));
    expect(sent[0]).toEqual({ status: 'open' });
    expect(sent[1]).toEqual({ search: 'ana' });
  });

  it('detalle, trabajadores y contadores', () => {
    api.getToolLoan(88);
    api.getToolLoanWorkers({ search: 'ana', page: 1, page_size: 25 }, 2);
    api.getToolLoanSummary(2);
    expect(client.get.mock.calls[0]).toEqual([`${URL}88/`]);
    expect(client.get.mock.calls[1]).toEqual([
      `${URL}workers/`, { params: { search: 'ana', page: 1, page_size: 25, warehouse: 2 } },
    ]);
    expect(client.get.mock.calls[2][0]).toBe(`${URL}summary/`);
    expect(client.get.mock.calls[2][1].params).toEqual({ warehouse: 2 });
  });
});

describe('api/almacen — préstamos, escrituras', () => {
  const lend = { personal: 41, kind: 'DAILY', loan_date: '2027-01-02', request_key: 'k', items: [{ inventory_id: 1, quantity: 1 }] };
  const back = { returned_on: '2027-01-02', items: [{ loan_id: 88, quantity: 1, condition: 'LOST', note: 'x' }] };

  it.each([
    ['createToolLoans', [lend, 3], URL, { ...lend, warehouse: 3 }],
    ['returnToolLoans', [back, 3], `${URL}return/`, { ...back, warehouse: 3 }],
    ['cancelToolLoan', [88, { reason: 'x' }], `${URL}88/cancel/`, { reason: 'x' }],
  ])('%s', (name, args, url, body) => {
    api[name](...args);
    expect(client.post).toHaveBeenCalledExactlyOnceWith(url, body);
    expect(client.get).not.toHaveBeenCalled();
  });

  it('no altera el objeto que recibe', () => {
    const copy = { ...lend };
    api.createToolLoans(copy, 3);
    expect(copy).toEqual(lend);
  });
});
