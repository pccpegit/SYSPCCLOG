// SYSPCC-047 — traslados sintéticos con la forma del contrato de API.
import { CENTRAL, OBRA_A, OBRA_B } from './warehouseFixtures';

const ref = ({ id, code, name, kind }) => ({ id, code, name, kind });

export const DESTINATIONS = [ref(CENTRAL), ref(OBRA_A), ref(OBRA_B)];

export const ITEMS = [
  { id: 31, product_code: 'EPP-001', description: 'Casco blanco', unit: 'UND', scope_stock: '20.000' },
  { id: 32, product_code: 'MAT-002', description: 'Cable', unit: 'M', scope_stock: '8.500' },
];

export const makeTransfer = (overrides = {}) => ({
  id: 12,
  transfer_number: 'TR-2026-000012',
  status: 'IN_TRANSIT',
  status_display: 'En tránsito',
  origin: ref(CENTRAL),
  destination: ref(OBRA_A),
  guide_number: 'GR-2026-000345',
  movement_date: '2026-12-29',
  notes: '',
  created_by: { id: 7, full_name: 'Ana Ruiz' },
  created_at: '2026-12-29T15:04:05-05:00',
  received_by: null,
  received_at: null,
  reception_date: null,
  difference_note: '',
  cancelled_by: null,
  cancelled_at: null,
  cancel_reason: '',
  difference: {
    has_difference: false, resolved: false, resolution: null, resolution_note: '', resolved_by: null, resolved_at: null,
  },
  items_count: 2,
  total_sent: '15.000',
  items: [
    {
      inventory: { id: 31, product_code: 'EPP-001', description: 'Casco blanco', unit: 'UND' },
      quantity_sent: '10.000', quantity_received: null, difference: null, line_note: '', origin_location: null,
    },
    {
      inventory: { id: 32, product_code: 'MAT-002', description: 'Cable', unit: 'M' },
      quantity_sent: '5.000', quantity_received: null, difference: null, line_note: '', origin_location: null,
    },
  ],
  out_group_id: 880,
  in_group_id: null,
  can_receive: false,
  can_cancel: false,
  can_resolve: false,
  ...overrides,
});

export const listResponse = (rows = [], count = rows.length) => ({ data: { count, results: rows } });

export const apiError = (status, code, detail, extra = {}) => ({
  response: { status, data: { error: true, status_code: status, code, detail, ...extra } },
});
