import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, Route, Routes, useNavigate } from 'react-router-dom';
import { renderWithProviders } from '../../test/renderWithProviders';
import { SUMMARY, exactItem, makeItem, page } from '../../test/almacenFixtures';
import { CENTRAL, OBRA_A } from '../../test/warehouseFixtures';
import InventarioPage from './InventarioPage';
import EntradaPage from './EntradaPage';
import KardexPage from './KardexPage';
import VoucherPrint from './VoucherPrint';
import MovimientosPage from './MovimientosPage';
import ResumenPage from './ResumenPage';
import * as api from '../../api/almacen';
import { useAuth } from '../../context/useAuth';

vi.mock('../../api/almacen');
vi.mock('../../api/core', () => ({ getProjects: vi.fn(() => Promise.resolve({ data: [] })) }));
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-046 — ubicación en texto libre en almacenes de obra y documentos con su almacén.

const ITEMS = [
  makeItem({ id: 1, product_code: 'EPP000001', description: 'Casco blanco', scope_location: '' }),
  makeItem({ id: 2, product_code: 'EPP000002', description: 'Guantes', scope_location: 'Estante 2' }),
];
const OBRA = { active: OBRA_A };

const input = (code) => screen.findByRole('textbox', { name: new RegExp(`^Ubicación de ${code},`) });
const saved = (id, location) => ({ data: { inventory: id, warehouse: OBRA_A, location } });
const rejection = (data, status = 400) => Object.assign(new Error('x'), { response: { status, data } });

beforeEach(() => {
  vi.clearAllMocks();
  useAuth.mockReturnValue({ userRoles: ['SITE_WAREHOUSE'], currentUser: { id: 1, roles: [] } });
  api.getInventory.mockResolvedValue(page(ITEMS));
  api.getCategories.mockResolvedValue({ data: [] });
  api.getSummary.mockResolvedValue({ data: SUMMARY });
  api.getMovementSummary.mockResolvedValue(page([], { meta: { totals: { closing: 0 } } }));
  api.setItemLocation.mockImplementation((id, location) => Promise.resolve(saved(id, location)));
});

describe('Inventario en un almacén de obra — ubicación', () => {
  const view = (warehouse = OBRA) => renderWithProviders(<InventarioPage />, { warehouse });

  it('muestra la columna con la ubicación de la obra, «Sin ubicación» y la ayuda', async () => {
    view();
    expect(await input('EPP000001')).toHaveValue('');
    expect(await input('EPP000002')).toHaveValue('Estante 2');
    expect(await input('EPP000001')).toHaveAttribute('maxlength', '60');
    // El nombre identifica la fila; la ayuda larga describe la tabla, no cada casilla.
    expect(await input('EPP000001')).toHaveAccessibleName('Ubicación de EPP000001, Casco blanco');
    expect(await input('EPP000001')).toHaveAccessibleDescription('Sin ubicación');
    expect(screen.getByRole('table')).toHaveAccessibleDescription(/al salir de la casilla/i);
    expect(screen.getByRole('columnheader', { name: 'Ubicación' })).toBeInTheDocument();
    expect(screen.getByRole('searchbox', { name: 'Buscar' })).toHaveAttribute('placeholder', expect.stringContaining('ubicación'));
  });

  it('Enter guarda, baja a la fila siguiente y confirma con texto y aviso', async () => {
    const user = userEvent.setup();
    view();
    const first = await input('EPP000001');
    await user.type(first, '  Contenedor azul {Enter}');
    expect(await input('EPP000002')).toHaveFocus();
    expect(api.setItemLocation).toHaveBeenCalledTimes(1);
    expect(api.setItemLocation).toHaveBeenCalledWith(1, 'Contenedor azul', OBRA_A.id);
    await waitFor(() => expect(first).toHaveValue('Contenedor azul'));
    expect(first).toHaveAccessibleDescription(/guardado/i);
    expect(screen.getByTestId('location-status')).toHaveTextContent('Ubicación de EPP000001 guardada: Contenedor azul.');
  });

  it('Shift+Enter sube; salir de la casilla guarda; vaciarla borra', async () => {
    const user = userEvent.setup();
    view();
    const second = await input('EPP000002');
    await user.clear(second);
    await user.keyboard('{Shift>}{Enter}{/Shift}');
    expect(await input('EPP000001')).toHaveFocus();
    expect(api.setItemLocation).toHaveBeenCalledWith(2, '', OBRA_A.id);
    await waitFor(() => expect(second).toHaveAccessibleDescription(/ubicación borrada/i));

    await user.type(await input('EPP000001'), 'Patio');
    await user.tab();
    expect(api.setItemLocation).toHaveBeenLastCalledWith(1, 'Patio', OBRA_A.id);
  });

  it('no envía nada sin cambios y Escape deshace lo escrito', async () => {
    const user = userEvent.setup();
    view();
    const second = await input('EPP000002');
    await user.click(second);
    await user.tab();
    await user.type(second, ' abc');
    expect(second).toHaveAccessibleDescription(/sin guardar/i);
    await user.keyboard('{Escape}');
    expect(second).toHaveValue('Estante 2');
    await user.tab();
    expect(api.setItemLocation).not.toHaveBeenCalled();
  });

  it('mientras guarda lo dice y no envía dos veces', async () => {
    const user = userEvent.setup();
    let resolve;
    api.setItemLocation.mockReturnValue(new Promise((r) => { resolve = r; }));
    view();
    const first = await input('EPP000001');
    await user.type(first, 'A1{Enter}');
    expect(first).toHaveAccessibleDescription(/guardando/i);
    expect(first).toHaveAttribute('readonly');
    await user.click(first);
    await user.keyboard('{Enter}');
    expect(api.setItemLocation).toHaveBeenCalledTimes(1);
    resolve(saved(1, 'A1'));
    await waitFor(() => expect(first).not.toHaveAttribute('readonly'));
  });

  it('el error queda en su fila, conserva lo escrito, avisa al cambiar de almacén y permite reintentar', async () => {
    const user = userEvent.setup();
    const setDirty = vi.fn();
    api.setItemLocation.mockRejectedValueOnce(rejection({ code: 'WAREHOUSE_INACTIVE', detail: 'El almacén está desactivado: Logística puede reactivarlo.' }));
    view({ ...OBRA, setDirty });
    const first = await input('EPP000001');
    await user.type(first, 'A1{Enter}');
    await waitFor(() => expect(first).toHaveAttribute('aria-invalid', 'true'));
    expect(first).toHaveValue('A1');
    expect(first).toHaveAccessibleDescription(/está desactivado/i);
    expect(screen.getByTestId('location-alert')).toHaveTextContent(/no se guardó la ubicación de EPP000001/i);
    expect(await input('EPP000002')).not.toHaveAttribute('aria-invalid');
    expect(setDirty).toHaveBeenLastCalledWith(true);

    // Salir de la casilla no reintenta por su cuenta.
    await user.click(first);
    await user.tab();
    expect(api.setItemLocation).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Reintentar guardar la ubicación de EPP000001' }));
    await waitFor(() => expect(first).toHaveAccessibleDescription(/guardado/i));
    expect(first).toHaveFocus();
    expect(setDirty).toHaveBeenLastCalledWith(false);
  });

  it('sin permiso de almacén, el 403 recarga el alcance y muestra el motivo del servidor', async () => {
    const user = userEvent.setup();
    const reload = vi.fn();
    api.setItemLocation.mockRejectedValue(rejection({ code: 'WAREHOUSE_FORBIDDEN', detail: 'No tiene acceso a ese almacén.' }, 403));
    view({ ...OBRA, reload });
    await user.type(await input('EPP000001'), 'A1{Enter}');
    expect(await screen.findByTestId('location-alert')).toHaveTextContent('No tiene acceso a ese almacén.');
    await waitFor(() => expect(reload).toHaveBeenCalled());
  });

  it.each([
    ['sin permiso de operar', { can_operate: false }, /puede ver las ubicaciones, pero no cambiarlas/i],
    ['almacén inactivo', { is_active: false }, /está desactivado: puede ver las ubicaciones/i],
  ])('%s: solo lectura', async (_name, extra, message) => {
    view({ active: { ...OBRA_A, ...extra } });
    const row = await screen.findByRole('row', { name: /casco blanco/i });
    expect(row).toHaveTextContent('Sin ubicación');
    expect(screen.getByRole('row', { name: /guantes/i })).toHaveTextContent('Estante 2');
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
  });

  it('con el Central activo no hay casillas ni ayuda, y la ubicación sigue siendo la de pabellón', async () => {
    useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'] });
    api.getInventory.mockResolvedValue(page([exactItem({ id: 3, scope_location: 'F3-2' })]));
    view({ active: CENTRAL });
    const table = await screen.findByRole('table');
    expect(within(table).getByText('F3-2')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByText(/al pulsar enter/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^asignar ubicación a EPP/i })).toBeInTheDocument();
    expect(screen.getByRole('searchbox', { name: 'Buscar' })).toHaveAttribute('placeholder', 'Buscar por código, descripción, serie, OC o packing list…');
  });
});

describe('Inventario en obra — límite y errores fuera de la vista', () => {
  const view = () => renderWithProviders(<InventarioPage />, { warehouse: OBRA });

  it('cuenta los caracteres cerca del límite y avisa al llegar', async () => {
    const user = userEvent.setup();
    view();
    const first = await input('EPP000001');
    await user.type(first, 'a'.repeat(50));
    expect(first).toHaveAccessibleDescription(/50 de 60 caracteres/i);
    await user.type(first, 'a'.repeat(12));
    expect(first).toHaveValue('a'.repeat(60));
    expect(first).toHaveAccessibleDescription(/límite de 60/i);
    expect(screen.getByTestId('location-status')).toHaveTextContent('Llegó al límite de 60 caracteres.');
  });

  it('lo que no se guardó no se pierde al filtrar: se lista, se puede ver o descartar', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockRejectedValue(rejection({ detail: 'x' }, 500));
    api.getInventory.mockImplementation(({ search }) => Promise.resolve(
      page(search === 'Guantes' ? [ITEMS[1]] : ITEMS),
    ));
    view();
    await user.type(await input('EPP000001'), 'A1');
    await user.tab();
    await screen.findByRole('button', { name: /reintentar/i });

    await user.type(screen.getByRole('searchbox', { name: 'Buscar' }), 'Guantes');
    await user.click(await screen.findByRole('button', { name: 'Ver el ítem EPP000001' }, { timeout: 3000 }));
    await waitFor(async () => expect(await input('EPP000001')).toHaveValue('A1'), { timeout: 3000 });
    expect(await input('EPP000001')).toHaveAttribute('aria-invalid', 'true');

    await user.clear(screen.getByRole('searchbox', { name: 'Buscar' }));
    await user.type(screen.getByRole('searchbox', { name: 'Buscar' }), 'Guantes');
    await user.click(await screen.findByRole('button', { name: 'Descartar el cambio de EPP000001' }, { timeout: 3000 }));
    expect(screen.queryByText(/no están a la vista/i)).not.toBeInTheDocument();
  });
});

describe('Ingreso — ubicación por línea', () => {
  const fill = async (user) => {
    await user.click(await screen.findByRole('combobox', { name: /ítem 1/i }));
    await user.click(screen.getByRole('option', { name: /guantes/i }));
    await user.type(screen.getByRole('textbox', { name: /cantidad ingresada/i }), '2');
  };

  // Con llaves: lo que devuelve `beforeEach` se ejecuta como limpieza.
  beforeEach(() => { api.registerEntryBatch.mockResolvedValue({ data: { id: 5, group_number: 'ING-1' } }); });

  it('en obra muestra la actual y envía `location` solo si se escribe', async () => {
    const user = userEvent.setup();
    renderWithProviders(<EntradaPage />, { warehouse: OBRA });
    await fill(user);
    const field = screen.getByRole('textbox', { name: 'Ubicación en este almacén' });
    expect(field).toHaveAccessibleDescription(/ubicación actual: estante 2\. deje la casilla vacía/i);
    expect(field).toHaveAttribute('maxlength', '60');
    await user.type(field, ' Patio {Enter}');
    expect(api.registerEntryBatch).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: /registrar ingreso/i }));
    await waitFor(() => expect(api.registerEntryBatch).toHaveBeenCalled());
    expect(api.registerEntryBatch.mock.calls[0][0].items).toEqual([{ inventory: 2, quantity: 2, location: 'Patio' }]);
  });

  it('vacía no se envía', async () => {
    const user = userEvent.setup();
    renderWithProviders(<EntradaPage />, { warehouse: OBRA });
    await fill(user);
    await user.click(screen.getByRole('button', { name: /registrar ingreso/i }));
    await waitFor(() => expect(api.registerEntryBatch).toHaveBeenCalled());
    expect(api.registerEntryBatch.mock.calls[0][0].items).toEqual([{ inventory: 2, quantity: 2 }]);
  });

  const invalid = 'La ubicación contiene caracteres no válidos.';
  const badRequest = (detail) => rejection({ error: true, status_code: 400, detail });

  it.each([
    ['lista', [{}, { location: [invalid] }]],
    ['objeto indexado', { 1: { location: [invalid] } }],
  ])('un 400 por línea (%s) marca esa casilla con el motivo del servidor', async (_shape, items) => {
    const user = userEvent.setup();
    api.registerEntryBatch.mockRejectedValue(badRequest({ items }));
    renderWithProviders(<EntradaPage />, { warehouse: OBRA });
    await fill(user);
    await user.click(screen.getByRole('button', { name: /agregar ítem/i }));
    await user.click(screen.getByRole('combobox', { name: /ítem 2/i }));
    await user.click(screen.getByRole('option', { name: /casco/i }));
    await user.type(screen.getAllByRole('textbox', { name: /cantidad ingresada/i })[1], '1');
    await user.click(screen.getByRole('button', { name: /registrar ingreso/i }));

    const [first, second] = screen.getAllByRole('textbox', { name: 'Ubicación en este almacén' });
    await waitFor(() => expect(second).toHaveAttribute('aria-invalid', 'true'));
    expect(second).toHaveAccessibleDescription(expect.stringContaining(invalid));
    expect(first).not.toHaveAttribute('aria-invalid');
    await waitFor(() => expect(second).toHaveFocus());
    expect(screen.getAllByText(`Ítem 2: ${invalid}`).length).toBeGreaterThan(0);
  });

  it('un campo sin casilla propia se explica en el aviso general, con su ítem', async () => {
    const user = userEvent.setup();
    api.registerEntryBatch.mockRejectedValue(badRequest({ items: [{ tag: ['El TAG es demasiado largo.'] }] }));
    renderWithProviders(<EntradaPage />, { warehouse: OBRA });
    await fill(user);
    await user.click(screen.getByRole('button', { name: /registrar ingreso/i }));
    expect((await screen.findAllByText('Ítem 1: El TAG es demasiado largo.')).length).toBeGreaterThan(0);
  });

  it('en el Central no existe el campo', async () => {
    renderWithProviders(<EntradaPage />, { warehouse: { active: CENTRAL } });
    await screen.findByRole('combobox', { name: /ítem 1/i });
    expect(screen.queryByRole('textbox', { name: 'Ubicación en este almacén' })).not.toBeInTheDocument();
  });
});

describe('Kardex — ubicación y almacén', () => {
  const movement = {
    id: 9, movement_number: 'MOV-1', movement_type: 'ENTRY', quantity: 2, delta: 2, balance_after: 2,
    movement_date: '2026-10-05', warehouse: { id: OBRA_A.id, name: OBRA_A.name },
  };
  const view = (warehouse) => {
    api.getKardex.mockResolvedValue({
      data: {
        item: { ...ITEMS[1], stocks: [{ id: 1, quantity: '2', warehouse: OBRA_A, site_location: 'Estante 2' }] },
        movements: [movement], opening_stock: 0, closing_stock: 2,
      },
    });
    renderWithProviders(<Routes><Route path="/i/:id" element={<KardexPage />} /></Routes>, { warehouse, route: '/i/2' });
  };

  it('en obra muestra su ubicación libre y el almacén consultado', async () => {
    view(OBRA);
    expect(await screen.findByText('Estante 2')).toBeInTheDocument();
    expect(screen.getByText(/mostrando:/i)).toHaveTextContent(OBRA_A.name);
    expect(screen.queryByText(/pendiente de ubicar/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Almacén' })).not.toBeInTheDocument();
  });

  it('con «Todos», cada movimiento dice su almacén', async () => {
    view({ active: null, isAll: true, warehouses: [CENTRAL, OBRA_A] });
    expect(await screen.findByRole('cell', { name: OBRA_A.name })).toBeInTheDocument();
    expect(screen.getByRole('listitem')).toHaveTextContent('(ubicación: Estante 2)');
  });
});

describe('Vale — almacén en la cabecera', () => {
  it('el almacén va en la cabecera del documento que se imprime, sin columna de ubicación', async () => {
    api.getVoucher.mockResolvedValue({
      data: {
        movement_number: 'MOV-7', warehouse: OBRA_A, destination_type: 'PROJECT',
        items: [{ product_code: 'X', description: 'Casco', unit: 'EA', quantity: 1, location: 'Patio' }],
      },
    });
    renderWithProviders(<Routes><Route path="/v/:id" element={<VoucherPrint />} /></Routes>, { route: '/v/7' });
    const label = await screen.findByText('Almacén de origen:');
    const paper = document.getElementById('voucher-print');
    expect(paper.firstElementChild).toContainElement(label);
    expect(paper.firstElementChild).toHaveTextContent(OBRA_A.name);
    expect(screen.queryByRole('columnheader', { name: 'Ubicación' })).not.toBeInTheDocument();
    expect(paper).not.toHaveTextContent('Patio');
  });
});

describe('Movimientos y Resumen rotulan el almacén', () => {
  it.each([['Movimientos', MovimientosPage], ['Resumen', ResumenPage]])('%s', async (_name, Screen) => {
    api.getMovements.mockResolvedValue(page([]));
    renderWithProviders(<Screen />, { warehouse: OBRA });
    expect(await screen.findByText(/mostrando:/i)).toHaveTextContent(OBRA_A.name);
  });
});

describe('Resumen de movimiento — ubicación', () => {
  const row = { inventory_id: 1, product_code: 'EPP000001', description: 'Casco', unit: 'EA', closing_stock: 1, location: 'F3-2' };
  const view = (rows, warehouse) => {
    api.getMovementSummary.mockResolvedValue(page(rows, { meta: { totals: {} } }));
    renderWithProviders(<ResumenPage />, { warehouse });
  };

  it('en obra muestra `scope_location` y no la del Central', async () => {
    view([{ ...row, scope_location: 'Estante 2' }, { ...row, inventory_id: 2, product_code: 'EPP000002', scope_location: '' }], OBRA);
    expect(await screen.findByRole('cell', { name: 'Estante 2' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Sin ubicación' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Ubicación' })).toBeInTheDocument();
    expect(screen.queryByText('F3-2')).not.toBeInTheDocument();
  });

  it('con el Central sigue la de pabellón', async () => {
    view([{ ...row, scope_location: 'otra' }], { active: CENTRAL });
    expect(await screen.findByRole('cell', { name: 'F3-2' })).toBeInTheDocument();
    expect(screen.queryByText('otra')).not.toBeInTheDocument();
  });
});

describe('Inventario en obra — carrera y salida sin guardar', () => {
  const Kardex = () => <p>Pantalla kardex</p>;
  const view = () => renderWithProviders(
    <>
      <Link to="/almacen/movimientos">Ir a Movimientos</Link>
      <Routes>
        <Route path="/" element={<InventarioPage />} />
        <Route path="/almacen/movimientos" element={<p>Pantalla movimientos</p>} />
        <Route path="/almacen/inventario/:id" element={<Kardex />} />
      </Routes>
    </>,
    { warehouse: OBRA },
  );
  const failOnce = () => api.setItemLocation.mockRejectedValueOnce(rejection({ detail: 'Falló.' }));

  it('un listado pedido antes del guardado no vuelve a pintar la ubicación anterior', async () => {
    const user = userEvent.setup();
    let deliver;
    view();
    const first = await input('EPP000001');
    api.getInventory.mockReturnValueOnce(new Promise((resolve) => { deliver = resolve; }));
    await user.selectOptions(screen.getByLabelText('Estado de stock'), 'Con stock');
    await waitFor(() => expect(api.getInventory).toHaveBeenCalledTimes(2));
    await user.type(first, 'Patio{Enter}');
    await waitFor(() => expect(first).toHaveAccessibleDescription(/guardado/i));
    await act(async () => deliver(page(ITEMS)));
    expect(first).toHaveValue('Patio');
  });

  it.each([
    ['un enlace', () => screen.getByRole('link', { name: 'Ir a Movimientos' }), 'Pantalla movimientos'],
    ['el kardex', () => screen.getByRole('link', { name: 'EPP000002' }), 'Pantalla kardex'],
    ['la fila', () => screen.getByText('Guantes'), 'Pantalla kardex'],
  ])('con un error, salir por %s pide confirmación', async (_name, target, destination) => {
    const user = userEvent.setup();
    failOnce();
    view();
    await user.type(await input('EPP000001'), 'A1{Enter}');
    await screen.findByRole('button', { name: /reintentar/i });
    await user.click(target());
    const dialog = screen.getByRole('dialog', { name: '¿Salir sin guardar?' });
    expect(dialog).toHaveTextContent('EPP000001');
    await user.click(within(dialog).getByRole('button', { name: 'Seguir aquí' }));
    expect(await input('EPP000001')).toHaveValue('A1');
    await user.click(target());
    await user.click(screen.getByRole('button', { name: 'Salir sin guardar' }));
    expect(screen.getByText(destination)).toBeInTheDocument();
    expect(screen.queryByText(/vuelva a escribirla/i)).not.toBeInTheDocument();
  });

  it('sin errores se sale sin preguntar y lo escrito se guarda al dejar la casilla', async () => {
    const user = userEvent.setup();
    view();
    await user.type(await input('EPP000001'), 'A1');
    await user.click(screen.getByRole('link', { name: 'Ir a Movimientos' }));
    expect(screen.getByText('Pantalla movimientos')).toBeInTheDocument();
    expect(api.setItemLocation).toHaveBeenCalledWith(1, 'A1', OBRA_A.id);
  });

  it('avisa antes de recargar o cerrar solo si hay algo sin guardar', async () => {
    const user = userEvent.setup();
    view();
    const first = await input('EPP000001');
    const unload = () => {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(unload()).toBe(false);
    await user.type(first, 'A1');
    expect(unload()).toBe(true);
    await user.keyboard('{Escape}');
    expect(unload()).toBe(false);
  });
});

describe('Inventario en obra — salida sin pasar por un enlace', () => {
  function Shell() {
    const navigate = useNavigate();
    return (
      <>
        <button type="button" onClick={() => navigate('/otra')}>Fuera</button>
        <Routes>
          <Route path="/" element={<InventarioPage />} />
          <Route path="/otra" element={<p>Otra pantalla</p>} />
        </Routes>
      </>
    );
  }

  it('deja un aviso con lo que no se guardó', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockRejectedValueOnce(rejection({ detail: 'Falló.' }));
    renderWithProviders(<Shell />, { warehouse: OBRA });
    await user.type(await input('EPP000001'), 'A1{Enter}');
    await screen.findByRole('button', { name: /reintentar/i });
    await user.click(screen.getByRole('button', { name: 'Fuera' }));
    expect(screen.getByText(/no se guardó la ubicación de EPP000001\. vuelva a escribirla/i)).toBeInTheDocument();
  });

  it('lo que estaba a medio escribir se guarda aunque la casilla no llegue a perder el foco', async () => {
    const user = userEvent.setup();
    renderWithProviders(<Shell />, { warehouse: OBRA });
    await user.type(await input('EPP000001'), 'A1');
    // Como «Atrás» del navegador: la pantalla cambia sin que el foco salga antes de la casilla.
    fireEvent.click(screen.getByRole('button', { name: 'Fuera' }));
    expect(screen.getByText('Otra pantalla')).toBeInTheDocument();
    expect(api.setItemLocation).toHaveBeenCalledTimes(1);
    expect(api.setItemLocation).toHaveBeenCalledWith(1, 'A1', OBRA_A.id);
  });

  it('las casillas de ubicación usan 16 px en pantallas táctiles', async () => {
    renderWithProviders(<Shell />, { warehouse: OBRA });
    expect(await input('EPP000001')).toHaveClass('pointer-coarse:text-base');
  });

  it('muestra el motivo del servidor para USE_ASSIGN_LOCATIONS', async () => {
    const user = userEvent.setup();
    api.setItemLocation.mockRejectedValueOnce(rejection({ code: 'USE_ASSIGN_LOCATIONS', detail: 'Use «Asignar ubicación».' }));
    renderWithProviders(<Shell />, { warehouse: OBRA });
    await user.type(await input('EPP000001'), 'A1{Enter}');
    await waitFor(async () => expect(await input('EPP000001')).toHaveAccessibleDescription('Use «Asignar ubicación».'));
  });
});
