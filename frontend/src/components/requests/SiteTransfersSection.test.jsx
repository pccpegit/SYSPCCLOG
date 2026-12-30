import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import { renderWithProviders } from '../../test/renderWithProviders';
import SiteTransfersSection from './SiteTransfersSection';
import { useAuth } from '../../context/useAuth';

vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

const base = {
  id: 55, transfer_number: 'TR-2026-000055', guide_number: 'GR-2026-000042', status: 'IN_TRANSIT',
  status_display: 'En tránsito', destination_name: 'Almacén de Obra – Alfa',
  sent_at: '2026-12-29T10:00:00-05:00', received_at: null, has_difference: false,
};
const section = () => screen.getByRole('region', { name: 'Traslados al almacén de obra' });

beforeEach(() => useAuth.mockReturnValue({ userRoles: ['REQUESTER'] }));

describe('SiteTransfersSection', () => {
  it.each([[[]], [undefined]])('no se muestra sin traslados (%s)', (transfers) => {
    renderWithProviders(<SiteTransfersSection transfers={transfers} />);
    expect(screen.queryByText('Traslados al almacén de obra')).not.toBeInTheDocument();
  });

  it('muestra número, guía, estado y fechas, sin enlace para quien no usa el almacén', () => {
    renderWithProviders(<SiteTransfersSection transfers={[base]} />);
    const s = section();
    expect(s).toHaveTextContent('TR-2026-000055');
    expect(s).toHaveTextContent('GR-2026-000042');
    expect(s).toHaveTextContent('En tránsito');
    expect(s).toHaveTextContent('29/12/2026 10:00');
    expect(s).toHaveTextContent('Aún no');
    expect(within(s).queryByRole('link')).not.toBeInTheDocument();
    expect(s).not.toHaveTextContent('menos de lo enviado');
    expect(s).toHaveTextContent('usted no necesita hacer nada');
  });

  it('al almacenero de obra con algo en tránsito le dice dónde recibirlo', () => {
    useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'] });
    renderWithProviders(<SiteTransfersSection transfers={[base]} />);
    expect(section()).toHaveTextContent('Confirme lo que llegó en Traslados → Por recibir.');
    expect(section()).not.toHaveTextContent('no necesita hacer nada');
  });

  it('avisa la diferencia y enlaza para quien entra al almacén', () => {
    useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'] });
    renderWithProviders(<SiteTransfersSection transfers={[{
      ...base, status: 'RECEIVED_WITH_DIFFERENCE', status_display: 'Recibido con diferencia',
      received_at: '2026-12-30T09:30:00-05:00', has_difference: true,
    }]} />);
    expect(section()).toHaveTextContent('La obra recibió menos de lo enviado.');
    expect(section()).toHaveTextContent('30/12/2026 09:30');
    expect(screen.getByRole('link', { name: 'TR-2026-000055' })).toHaveAttribute('href', '/almacen/traslados/55');
  });
});

describe('SiteTransfersSection — lo que faltó', () => {
  const short = { ...base, status: 'RECEIVED_WITH_DIFFERENCE', status_display: 'Recibido con diferencia', has_difference: true };
  it.each([
    ['2.000', 'RETURN_TO_ORIGIN', 'Faltaron 2 unidades: devueltas al Almacén Central.'],
    ['1.000', 'WRITE_OFF', 'Faltó 1 unidad: dada de baja.'],
    ['3.000', null, 'Faltaron 3 unidades: por conciliar. Logística revisa la diferencia; usted no tiene que hacer nada.'],
  ])('%s %s', (missing, resolution, text) => {
    renderWithProviders(<SiteTransfersSection transfers={[{ ...short, missing_units: missing, resolution }]} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });
});
