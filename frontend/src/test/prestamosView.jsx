// SYSPCC-051 (QA) — renders the loans page and drives it like a user. No mocks here: each test
// file mocks `api/almacen` and `context/useAuth`.
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from './renderWithProviders';
import { LOAN_ITEMS, SUMMARY, listResponse, makeLoan } from './loanFixtures';
import PrestamosPage from '../pages/almacen/PrestamosPage';
import LoanSummaryProvider from '../context/LoanSummaryProvider';
import WarehouseSidebar from '../components/layout/WarehouseSidebar';

export const ITEMS = [
  ...LOAN_ITEMS,
  { id: 514, product_code: 'CB-003', description: 'CABLE', unit: 'M', scope_stock: '20.500', available_stock: '20.500', serial_number: '' },
];

export const WORKERS = [{ id: 41, full_name: 'PRUEBA UNO, Trabajador', position: 'Soldador' }];

export function mockApi(api) {
  api.getToolLoanSummary.mockResolvedValue({ data: SUMMARY });
  api.getToolLoans.mockResolvedValue(listResponse([makeLoan()]));
  api.getInventory.mockResolvedValue({ data: ITEMS });
  api.lookupPersonal.mockResolvedValue({ data: WORKERS });
  api.getToolLoanWorkers.mockResolvedValue(listResponse([]));
}

export function renderPage(useAuth, { tab, warehouse, roles = ['CENTRAL_WAREHOUSE'], menu = false } = {}) {
  useAuth.mockReturnValue({ userRoles: roles, currentUser: { id: 1, roles: [] } });
  const utils = renderWithProviders(
    <LoanSummaryProvider>
      {menu && <WarehouseSidebar isOpen onClose={() => {}} />}
      <PrestamosPage />
    </LoanSummaryProvider>,
    { route: `/almacen/prestamos${tab ? `?tab=${tab}` : ''}`, warehouse },
  );
  return { ...utils, user: userEvent.setup() };
}

export async function openLend(user) {
  await user.click(screen.getByRole('button', { name: 'Prestar' }));
  return within(await screen.findByRole('region', { name: 'Prestar' }));
}

export async function pickWorker(user, form, option = /PRUEBA UNO/, text = 'prueba') {
  await user.type(await form.findByRole('combobox', { name: /Trabajador/ }), text);
  await user.click(await form.findByRole('option', { name: option }));
}

export async function pickItem(user, form, code = 'TL-001', index = 0) {
  await user.click(form.getAllByRole('combobox', { name: /^Ítem/ })[index]);
  await user.click(form.getByRole('option', { name: new RegExp(code) }));
}

export const quantityInput = (form, index = 0) => form.getAllByRole('textbox', { name: /^Cantidad/ })[index];
export const submitLoan = (user, form) => user.click(form.getByRole('button', { name: /Registrar préstamo|Guardando/ }));

/** A form with a listed worker, TL-001 and quantity 2. */
export async function filledForm(user) {
  const form = await openLend(user);
  await pickWorker(user, form);
  await pickItem(user, form);
  await user.type(quantityInput(form), '2');
  return form;
}

export const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};
