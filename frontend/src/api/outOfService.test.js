import { describe, it, expect, vi, beforeEach } from 'vitest';
import client from './client';
import {
  createOutOfService, getOutOfService, getOutOfServiceRecord, repairOutOfService, writeOffOutOfService,
} from './almacen';

vi.mock('./client', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

beforeEach(() => vi.resetAllMocks());

describe('out-of-service api', () => {
  it('lists with the warehouse, or without it for «Todos»', () => {
    getOutOfService({ status: 'open', page: 1 }, 2);
    expect(client.get).toHaveBeenLastCalledWith('/warehouse/out-of-service/', { params: { status: 'open', page: 1, warehouse: 2 } });
    getOutOfService({ status: 'resolved' }, null);
    expect(client.get).toHaveBeenLastCalledWith('/warehouse/out-of-service/', { params: { status: 'resolved' } });
  });

  it('passes every filter of the contract as it is', () => {
    const params = {
      status: 'resolved', reason: 'LOST', resolution: 'WRITTEN_OFF', inventory: 5, search: 'tl', page: 2, page_size: 100,
    };
    getOutOfService(params, 1);
    expect(client.get).toHaveBeenCalledWith('/warehouse/out-of-service/', { params: { ...params, warehouse: 1 } });
  });

  it('reads one record', () => {
    getOutOfServiceRecord(31);
    expect(client.get).toHaveBeenCalledWith('/warehouse/out-of-service/31/');
  });

  it('creates with the warehouse in the body', () => {
    const body = { inventory_id: 512, quantity: 1, reason: 'LOST', note: 'x', reported_on: '2026-01-05' };
    createOutOfService(body, 2);
    expect(client.post).toHaveBeenCalledWith('/warehouse/out-of-service/', { ...body, warehouse: 2 });
  });

  it('repairs and writes off by id, with no warehouse', () => {
    repairOutOfService(31, { quantity: 1, note: 'ok' });
    expect(client.post).toHaveBeenLastCalledWith('/warehouse/out-of-service/31/repair/', { quantity: 1, note: 'ok' });
    writeOffOutOfService(31, { quantity: 2, note: 'roto' });
    expect(client.post).toHaveBeenLastCalledWith('/warehouse/out-of-service/31/write-off/', { quantity: 2, note: 'roto' });
  });
});
