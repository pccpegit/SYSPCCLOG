import { describe, it, expect } from 'vitest';
import { exitLineErrors } from './almacen';

// SYSPCC-051 (QA) — errores de línea de una salida.
const LINES = [{ id: 'a' }, { id: 'b' }];
const err = (items) => ({ response: { status: 400, data: { detail: { items } } } });

describe('exitLineErrors', () => {
  it('asigna cada error a su línea y campo, y numera el mensaje', () => {
    expect(exitLineErrors(err({ 1: { quantity: ['Debe ser entero.'], inventory: ['No existe.'] } }), LINES))
      .toEqual({
        byLine: { b: { qty: 'Debe ser entero.', item: 'No existe.' } },
        message: 'Ítem 2: Debe ser entero. Ítem 2: No existe.',
      });
  });

  it('un campo sin control en pantalla no marca la línea pero sí se dice', () => {
    expect(exitLineErrors(err({ 0: { notes: ['Muy larga.'] } }), LINES))
      .toEqual({ byLine: {}, message: 'Ítem 1: Muy larga.' });
  });

  it('ignora un índice que no corresponde a ninguna línea', () => {
    expect(exitLineErrors(err({ 7: { quantity: ['x'] } }), LINES)).toEqual({ byLine: {}, message: '' });
  });

  it.each([
    [undefined],
    [{ response: { data: { detail: 'Stock insuficiente para X.' } } }],
    [{ response: { data: { detail: { quantity: ['x'] } } } }],
  ])('sin errores de línea devuelve vacío (%#)', (error) => {
    expect(exitLineErrors(error, LINES)).toEqual({ byLine: {}, message: '' });
  });
});
