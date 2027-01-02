import { describe, it, expect } from 'vitest';
import { availableStock, scopeStock } from './almacen';

describe('availableStock (SYSPCC-051)', () => {
  it('usa available_stock cuando viene, aunque difiera de las existencias', () => {
    const item = { scope_stock: '5.000', available_stock: '3.000' };
    expect(availableStock(item)).toBe(3);
    expect(scopeStock(item)).toBe(5);
  });

  it('un disponible en cero no cae al respaldo', () => {
    expect(availableStock({ scope_stock: '5.000', available_stock: '0.000' })).toBe(0);
  });

  it('sin el campo usa scope_stock; sin ninguno, 0', () => {
    expect(availableStock({ scope_stock: '5.000', total_stock: 9 })).toBe(5);
    expect(availableStock({ total_stock: 9 })).toBe(0);
    expect(availableStock(undefined)).toBe(0);
  });
});
