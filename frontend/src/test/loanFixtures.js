// SYSPCC-051 — synthetic loans for the tests.
export { apiError, listResponse } from './transferFixtures';

export const makeLoan = (overrides = {}) => {
  const { inventory, worker, ...rest } = overrides;
  return {
    id: 88,
    warehouse: { id: 1, code: 'CENTRAL', name: 'Almacén Central', kind: 'CENTRAL' },
    inventory: {
      id: 512, product_code: 'TL-001', description: 'AMOLADORA', unit: 'UND', item_type: 'TOOL', serial_number: '', ...inventory,
    },
    quantity: '2.000',
    closed_quantity: '0.000',
    pending_quantity: '2.000',
    worker: { personal_id: 41, name: 'PRUEBA UNO, Trabajador', position: 'Soldador', key: 'p:41', is_active: true, ...worker },
    kind: 'REGULAR',
    kind_display: 'Préstamo',
    loan_date: '2026-01-05',
    due_date: null,
    is_overdue: false,
    status: 'open',
    note: '',
    ...rest,
  };
};

export const SUMMARY = { open: 4, overdue: 1, lent_today: 2, returned_today: 0, out_of_service_open: 0 };

export const LOAN_ITEMS = [
  { id: 512, product_code: 'TL-001', description: 'AMOLADORA', unit: 'UND', scope_stock: '5.000', available_stock: '3.000', serial_number: '' },
  { id: 513, product_code: 'EQ-002', description: 'TALADRO', unit: 'UND', scope_stock: '1.000', available_stock: '1.000', serial_number: 'SN-9' },
];
