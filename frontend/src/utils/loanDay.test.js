import { describe, it, expect } from 'vitest';
import { relendFor, relendGroups, summarizeDay } from './loanDay';
import { parseLoanError, plainQty, returnQuantityError, canCancelLoan, newRequestKey } from './toolLoans';
import { makeLoan, apiError } from '../test/loanFixtures';

// SYSPCC-051 (QA) — reglas puras del reporte diario y de los préstamos.
const DAY = '2027-01-02';
const back = (id, quantity, condition = 'OK', day = DAY) => ({ id, quantity, condition, returned_on: day });

describe('summarizeDay', () => {
  it('suma sin errores de coma flotante y separa por unidad', () => {
    const loans = [
      makeLoan({ id: 1, loan_date: DAY, quantity: '0.100', pending_quantity: '0.100', inventory: { unit: 'M' } }),
      makeLoan({ id: 2, loan_date: DAY, quantity: '0.200', pending_quantity: '0.200', inventory: { unit: 'M' } }),
      makeLoan({ id: 3, loan_date: '2027-01-01', returns: [back(1, '1.000'), back(2, '1.000', 'LOST'), back(3, '5.000', 'OK', '2027-01-01')] }),
    ];
    const { lent, returned, totals } = summarizeDay(loans, DAY);
    expect(lent.map((l) => l.id)).toEqual([1, 2]);
    expect(returned.map((r) => r.event.id)).toEqual([1, 2]);
    expect(totals).toEqual([
      { unit: 'M', out: 0.3, back: 0, pending: 0.3 },
      { unit: 'UND', out: 0, back: 2, pending: 0 },
    ]);
  });

  it('un día sin nada no tiene totales', () => {
    expect(summarizeDay([makeLoan()], '2020-01-01')).toEqual({ lent: [], returned: [], totals: [] });
  });
});

describe('«Volver a prestar»', () => {
  const closed = (id, extra) => makeLoan({
    id, status: 'closed', quantity: '1.000', pending_quantity: '0.000', returns: [back(id, '1.000')], ...extra,
  });

  it('no incluye lo que sigue fuera ni lo anulado, y separa por tipo', () => {
    const groups = relendGroups([
      closed(1), makeLoan({ id: 2, inventory: { id: 600 } }),
      closed(3, { status: 'cancelled', inventory: { id: 601 } }),
      closed(4, { kind: 'DAILY', inventory: { id: 602 } }),
    ]);
    expect(groups.size).toBe(2);
    expect(relendFor(groups, closed(1)).preset.lines).toEqual([{ inventory: '512', quantity: '1' }]);
  });

  it('del mismo ítem dos veces cuenta solo el préstamo más reciente', () => {
    const newer = closed(2, { quantity: '3.000', returns: [back(2, '3.000')] });
    const [group] = relendGroups([newer, closed(1)]).values();
    expect(group).toMatchObject({ count: 1, preset: { lines: [{ inventory: '512', quantity: '3' }] } });
  });

  it('solo propone lo que volvió «Bien»', () => {
    const [group] = relendGroups([
      closed(1, { quantity: '3.000', returns: [back(1, '2.000'), back(2, '1.000', 'LOST')] }),
      closed(2, { inventory: { id: 600 }, returns: [back(3, '1.000', 'DAMAGED')] }),
    ]).values();
    expect(group).toMatchObject({ count: 1, preset: { lines: [{ inventory: '512', quantity: '2' }] } });
    expect(relendFor(new Map([['p:41|REGULAR', group]]), closed(2, { inventory: { id: 600 } }))).toBeUndefined();
    expect(relendGroups([closed(1, { returns: [back(1, '1.000', 'LOST')] })]).size).toBe(0);
  });

  it('si el préstamo más reciente del ítem sigue fuera, no lo propone', () => {
    expect(relendGroups([closed(1), makeLoan({ id: 2 })]).size).toBe(0);
  });

  it('un trabajador sin ficha va con su nombre', () => {
    const [group] = relendGroups([closed(1, { worker: { personal_id: null, name: 'A Mano', position: '' } })]).values();
    expect(group.preset.worker).toEqual({ kind: 'manual', name: 'A Mano' });
  });
});

describe('reglas de devolución', () => {
  const loan = (unit, pending) => makeLoan({ pending_quantity: pending, inventory: { unit } });

  it.each([
    ['UND', '2.000', '2', ''],
    ['UND', '2.000', '1.5', 'La cantidad de UND debe ser un número entero.'],
    ['UND', '0.500', '0.5', ''],
    ['M', '2.000', '1.5', ''],
    ['M', '2.000', '', 'La cantidad debe ser mayor que 0.'],
    ['M', '2.000', '0', 'La cantidad debe ser mayor que 0.'],
    ['M', '2.000', '2.001', 'Solo está pendiente de devolver 2.'],
  ])('%s pendiente %s, devuelve «%s»', (unit, pending, raw, error) => {
    expect(returnQuantityError(raw, loan(unit, pending))).toBe(error);
  });

  it('plainQty y canCancelLoan', () => {
    expect(plainQty('2.000')).toBe('2');
    expect(canCancelLoan(makeLoan())).toBe(true);
    expect(canCancelLoan(makeLoan({ closed_quantity: '0.500' }))).toBe(false);
    expect(canCancelLoan(makeLoan({ status: 'closed' }))).toBe(false);
  });

  it('newRequestKey genera UUID v4 también sin randomUUID (HTTP sin TLS)', () => {
    const original = globalThis.crypto.randomUUID;
    Object.defineProperty(globalThis.crypto, 'randomUUID', { value: undefined, configurable: true });
    try {
      const keys = new Set(Array.from({ length: 50 }, newRequestKey));
      expect(keys.size).toBe(50);
      keys.forEach((k) => expect(k).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/));
    } finally {
      Object.defineProperty(globalThis.crypto, 'randomUUID', { value: original, configurable: true });
    }
  });
});

describe('parseLoanError', () => {
  it.each([
    ['sin red', {}, 'Respaldo'],
    ['500 en HTML', { response: { status: 500, data: '<html>' } }, 'Respaldo'],
    ['campos', { response: { status: 400, data: { detail: { due_date: ['X'] } } } }, 'Revise los campos marcados.'],
    ['detail', apiError(403, 'WAREHOUSE_FORBIDDEN', 'No es su almacén.'), 'No es su almacén.'],
  ])('%s', (_, err, message) => {
    expect(parseLoanError(err, 'Respaldo').message).toBe(message);
  });

  it('un error general de la lista de líneas tiene su campo', () => {
    const err = { response: { status: 400, data: { detail: { items: { non_field_errors: ['Demasiadas.'] } } } } };
    expect(parseLoanError(err, 'x').fields.items).toBe('Demasiadas.');
  });
});
