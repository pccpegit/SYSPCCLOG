import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen } from '@testing-library/react';
import { renderWithProviders } from '../../test/renderWithProviders';
import WarehouseSidebar from './WarehouseSidebar';
import LoanSummaryProvider from '../../context/LoanSummaryProvider';
import { useAuth } from '../../context/useAuth';
import { getToolLoanSummary } from '../../api/almacen';
import { CENTRAL } from '../../test/warehouseFixtures';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const view = () => renderWithProviders(
  <LoanSummaryProvider><WarehouseSidebar isOpen onClose={vi.fn()} /></LoanSummaryProvider>,
);

beforeEach(() => {
  vi.resetAllMocks();
  useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'] });
});

describe('«Préstamos» in the menu', () => {
  it.each([
    [1, '1 préstamo vencido'],
    [3, '3 préstamos vencidos'],
  ])('badge with %i overdue', async (overdue, text) => {
    getToolLoanSummary.mockResolvedValue({ data: { overdue } });
    view();
    const link = await screen.findByRole('link', { name: new RegExp(text) });
    expect(link).toHaveAccessibleName(expect.stringMatching(/^Préstamos/));
    expect(link).toHaveAttribute('href', '/almacen/prestamos');
    expect(getToolLoanSummary).toHaveBeenCalledWith(CENTRAL.id);
  });

  it.each([
    ['zero', () => getToolLoanSummary.mockResolvedValue({ data: { overdue: 0 } })],
    ['a failed request', () => getToolLoanSummary.mockRejectedValue(new Error('x'))],
  ])('no badge with %s', async (_, arrange) => {
    arrange();
    view();
    await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(getToolLoanSummary).toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Préstamos' })).toBeInTheDocument();
  });

  it('logistics also sees the entry', () => {
    useAuth.mockReturnValue({ userRoles: ['LOGISTICS_COORDINATOR'] });
    getToolLoanSummary.mockResolvedValue({ data: { overdue: 0 } });
    view();
    expect(screen.getByRole('link', { name: 'Préstamos' })).toBeInTheDocument();
  });
});
