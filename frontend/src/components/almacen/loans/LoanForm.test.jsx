import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../../test/renderWithProviders';
import { LOAN_ITEMS } from '../../../test/loanFixtures';
import LoanForm from './LoanForm';
import * as api from '../../../api/almacen';

vi.mock('../../../api/almacen');

beforeEach(() => {
  vi.resetAllMocks();
  api.getInventory.mockResolvedValue({ data: LOAN_ITEMS });
});

describe('LoanForm prefilled («Volver a prestar»)', () => {
  it('sends the preset worker, kind and lines', async () => {
    api.createToolLoans.mockResolvedValue({ data: { loans: [{}] } });
    const onSaved = vi.fn();
    renderWithProviders(
      <LoanForm
        open
        onSaved={onSaved}
        initial={{ worker: { kind: 'personal', id: 41, name: 'PRUEBA UNO' }, kind: 'DAILY', lines: [{ inventory: '512', quantity: '2' }] }}
      />,
    );
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Registrar préstamo' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api.createToolLoans.mock.calls[0][0]).toMatchObject({
      personal: 41, kind: 'DAILY', items: [{ inventory_id: 512, quantity: 2 }],
    });
  });
});
