// SYSPCC-054 — synthetic unserviceable records, with the shape of `OutOfServiceSerializer`.
export const makeRecord = (overrides = {}) => {
  const { inventory, ...rest } = overrides;
  return {
    id: 31,
    warehouse: { id: 1, code: 'CENTRAL', name: 'Almacén Central', kind: 'CENTRAL' },
    inventory: {
      id: 512, product_code: 'TL-001', description: 'AMOLADORA', unit: 'UND', item_type: 'TOOL', serial_number: '', ...inventory,
    },
    quantity: '3.000',
    reason: 'DAMAGED',
    reason_display: 'Dañado',
    note: 'Carbones quemados',
    reported_on: '2026-01-05',
    reported_by: { id: 7, full_name: 'Almacenero Prueba' },
    source: 'SHELF',
    loan_id: null,
    worker: null,
    status: 'open',
    resolution: '',
    resolution_display: '',
    resolved_on: null,
    resolved_by: null,
    resolution_note: '',
    adjustment: null,
    can_repair: true,
    can_write_off: false,
    ...rest,
  };
};
