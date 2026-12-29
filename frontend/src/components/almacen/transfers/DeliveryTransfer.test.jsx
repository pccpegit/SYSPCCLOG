import { describe, it, expect } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '../../../test/renderWithProviders';
import { DispatchTransferNotice, PendingSiteReception } from './DeliveryTransfer';

// SYSPCC-048 — avisos del flujo del requerimiento.
describe('DispatchTransferNotice', () => {
  it('no pinta nada en consumo directo y nombra el destino en modo traslado', () => {
    const { rerender } = renderWithProviders(<DispatchTransferNotice name="" />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    rerender(<DispatchTransferNotice name="Almacén de Obra – Alfa" />);
    expect(screen.getByRole('status')).toHaveTextContent('viajará como traslado hacia el almacén «Almacén de Obra – Alfa»');
  });
});

describe('PendingSiteReception', () => {
  it('no pinta nada sin traslados en tránsito', () => {
    renderWithProviders(<PendingSiteReception transfers={[{ id: 1, status: 'RECEIVED' }]} />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('dice que el paso no ingresa stock y enlaza cada traslado pendiente', () => {
    renderWithProviders(<PendingSiteReception transfers={[{ id: 55, status: 'IN_TRANSIT', transfer_number: 'TR-2026-000055' }]} />);
    expect(screen.getByRole('status')).toHaveTextContent('no ingresa el material al stock');
    expect(screen.getByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
  });
});
