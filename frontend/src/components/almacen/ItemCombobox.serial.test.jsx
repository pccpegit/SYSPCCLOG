import { useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { makeItem } from '../../test/almacenFixtures';
import ItemCombobox from './ItemCombobox';

// SYSPCC-051 — serie y disponible en el combobox.
const ITEMS = [
  makeItem({ id: 1, description: 'Taladro', serial_number: 'SN-AAA', total_stock: 1, available_stock: '0.000' }),
  makeItem({ id: 2, description: 'Taladro', serial_number: 'SN-BBB', total_stock: 1, available_stock: '1.000' }),
];

function Harness() {
  const [value, setValue] = useState('');
  return <ItemCombobox items={ITEMS} value={value} onChange={setValue} requireStock aria-label="Ítem" />;
}

describe('ItemCombobox — serie y disponible', () => {
  it('muestra la serie, busca por ella y la conserva al elegir', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const input = screen.getByRole('combobox', { name: 'Ítem' });
    await user.type(input, 'sn-bbb');
    expect(screen.getAllByRole('option')).toHaveLength(1);
    await user.click(screen.getByRole('option', { name: /Serie: SN-BBB/ }));
    expect(input.value).toMatch(/· Serie SN-BBB$/);
  });

  it('deshabilita lo que no tiene disponible aunque tenga existencias', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('combobox', { name: 'Ítem' }));
    const option = screen.getByRole('option', { name: /SN-AAA/ });
    expect(option).toHaveAttribute('aria-disabled', 'true');
    // It has stock on hand, all of it held: not «Sin stock» (SYSPCC-051).
    expect(option).toHaveTextContent('Sin disponible');
  });

  it('con el teclado desplaza la lista hasta la opción activa', async () => {
    const scrolled = [];
    Element.prototype.scrollIntoView = vi.fn(function record() { scrolled.push(this.textContent); });
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('combobox', { name: 'Ítem' }));
    await user.keyboard('{ArrowDown}');
    expect(scrolled.at(-1)).toContain('SN-BBB');
    delete Element.prototype.scrollIntoView;
  });
});
