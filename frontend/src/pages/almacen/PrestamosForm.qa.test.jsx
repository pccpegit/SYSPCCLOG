import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { CENTRAL } from '../../test/warehouseFixtures';
import { apiError, listResponse, makeLoan } from '../../test/loanFixtures';
import {
  ITEMS, deferred, filledForm, mockApi, openLend, pickItem, pickWorker, quantityInput, renderPage, submitLoan,
} from '../../test/prestamosView';
import LoanForm from '../../components/almacen/loans/LoanForm';
import { renderWithProviders } from '../../test/renderWithProviders';
import { useAuth } from '../../context/useAuth';
import { localISODate } from '../../utils/almacen';
import * as api from '../../api/almacen';

vi.mock('../../api/almacen');
vi.mock('../../context/useAuth', () => ({ useAuth: vi.fn() }));

// SYSPCC-051 (QA) — «Prestar»: lo que no cubren los tests de la pantalla.
const saved = { data: { request_key: 'k', loans: [makeLoan()] } };
const view = (options) => renderPage(useAuth, options);
const payloads = () => api.createToolLoans.mock.calls.map(([data]) => data);

beforeEach(() => {
  vi.resetAllMocks();
  mockApi(api);
});

describe('el trabajador: de la lista o a mano, nunca los dos', () => {
  it('al cambiar de manual a la lista no viajan nombre ni cargo', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await openLend(user);
    await pickWorker(user, form, /Escribir manualmente/);
    await user.type(form.getByLabelText('Cargo (opcional)'), 'Ayudante');
    await user.click(form.getByRole('button', { name: /Cambiar trabajador/i }));
    await user.clear(form.getByRole('combobox', { name: /Trabajador/ }));
    await pickWorker(user, form);
    expect(form.queryByLabelText('Cargo (opcional)')).not.toBeInTheDocument();
    await pickItem(user, form);
    await user.type(quantityInput(form), '1');
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(payloads()[0]).toHaveProperty('personal', 41);
    expect(payloads()[0]).not.toHaveProperty('worker_name');
    expect(payloads()[0]).not.toHaveProperty('worker_position');
  });

  it('a mano y sin cargo no envía `worker_position`', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await openLend(user);
    await pickWorker(user, form, /Escribir manualmente/);
    await user.type(form.getByLabelText('Cargo (opcional)'), '   ');
    await pickItem(user, form);
    await user.type(quantityInput(form), '1');
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(Object.keys(payloads()[0]).sort()).toEqual(['items', 'kind', 'loan_date', 'request_key', 'worker_name']);
  });
});

describe('validación antes de enviar', () => {
  it('sin nada escrito marca trabajador, ítem y cantidad', async () => {
    const { user } = view();
    const form = await openLend(user);
    await submitLoan(user, form);
    expect(form.getByText(/Indique el trabajador/)).toBeInTheDocument();
    expect(form.getByText('Seleccione un ítem.')).toBeInTheDocument();
    expect(form.getByText('La cantidad debe ser mayor que 0.')).toBeInTheDocument();
    expect(api.createToolLoans).not.toHaveBeenCalled();
  });

  it.each([
    ['0', 'TL-001', 'La cantidad debe ser mayor que 0.'],
    ['1.5', 'TL-001', 'La cantidad de UND debe ser un número entero.'],
    ['21', 'CB-003', 'Stock insuficiente para CB-003. Disponible: 20.5, solicitado: 21.'],
  ])('cantidad %s de %s', async (quantity, code, message) => {
    const { user } = view();
    const form = await openLend(user);
    await pickWorker(user, form);
    await pickItem(user, form, code);
    await user.type(quantityInput(form), quantity);
    await submitLoan(user, form);
    expect(form.getAllByText(message).length).toBeGreaterThan(0);
    expect(quantityInput(form)).toHaveAttribute('aria-invalid', 'true');
    expect(api.createToolLoans).not.toHaveBeenCalled();
  });

  it('el signo menos no se puede escribir; un decimal en metros sí se envía', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await openLend(user);
    await pickWorker(user, form);
    await pickItem(user, form, 'CB-003');
    await user.type(quantityInput(form), '-2.5');
    expect(quantityInput(form)).toHaveValue('2.5');
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(payloads()[0].items).toEqual([{ inventory_id: 514, quantity: 2.5 }]);
  });

  it.each([
    [/^Fecha/, '2999-01-01', 'La fecha no puede ser futura.'],
    [/Devolución prevista/, '2000-01-01', 'La devolución prevista no puede ser anterior al préstamo.'],
  ])('fecha %s = %s', async (label, value, message) => {
    const { user } = view();
    const form = await filledForm(user);
    fireEvent.change(form.getByLabelText(label), { target: { value } });
    await submitLoan(user, form);
    expect(form.getByText(message)).toBeInTheDocument();
    expect(api.createToolLoans).not.toHaveBeenCalled();
  });

  it('«En campo» sin fecha prevista se envía sin `due_date`', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await filledForm(user);
    await user.selectOptions(form.getByLabelText(/^Tipo/), 'FIELD');
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(payloads()[0]).toMatchObject({ kind: 'FIELD', loan_date: localISODate() });
    expect(payloads()[0]).not.toHaveProperty('due_date');
  });

  it('el mismo ítem en dos líneas se rechaza; quitar la repetida deja enviar', async () => {
    api.createToolLoans.mockResolvedValue(saved);
    const { user } = view();
    const form = await filledForm(user);
    await user.click(form.getByRole('button', { name: 'Agregar ítem' }));
    await pickItem(user, form, 'TL-001', 1);
    await user.type(quantityInput(form, 1), '1');
    await submitLoan(user, form);
    expect(form.getByText('Este ítem ya está en otra línea.')).toBeInTheDocument();
    expect(api.createToolLoans).not.toHaveBeenCalled();
    await user.click(form.getByRole('button', { name: 'Quitar el ítem 2' }));
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalled());
    expect(payloads()[0].items).toEqual([{ inventory_id: 512, quantity: 2 }]);
  });

  it('dejar un equipo con serie por otro ítem borra el «1» fijo', async () => {
    const { user } = view();
    const form = await openLend(user);
    await pickItem(user, form, 'EQ-002');
    expect(quantityInput(form)).toHaveAttribute('readonly');
    await pickItem(user, form, 'TL-001');
    expect(quantityInput(form)).toHaveValue('');
    expect(quantityInput(form)).not.toHaveAttribute('readonly');
  });

  it('con 200 líneas no deja agregar otra', async () => {
    const lines = Array.from({ length: 200 }, () => ({}));
    useAuth.mockReturnValue({ userRoles: ['CENTRAL_WAREHOUSE'] });
    renderWithProviders(<LoanForm open initial={{ lines }} />);
    expect(await screen.findByRole('button', { name: 'Agregar ítem', hidden: false }, { timeout: 15000 })).toBeDisabled();
  }, 30000);
});

describe('request_key', () => {
  it('la misma tras un error de red y tras un 400, aunque se corrija; nueva tras guardar', async () => {
    api.createToolLoans
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockRejectedValueOnce(apiError(400, 'WORKER_NOT_FOUND', 'No existe.'))
      .mockResolvedValue(saved);
    const { user } = view();
    const form = await filledForm(user);
    await submitLoan(user, form);
    expect(await form.findByRole('alert')).toHaveTextContent('No se pudo registrar el préstamo. Intente nuevamente.');
    expect(quantityInput(form)).toHaveValue('2');
    await user.clear(quantityInput(form));
    await user.type(quantityInput(form), '3');
    await submitLoan(user, form);
    await waitFor(() => expect(api.createToolLoans).toHaveBeenCalledTimes(2));
    await submitLoan(user, form);
    await form.findByText(/Puede registrar el siguiente/);
    const keys = payloads().map((p) => p.request_key);
    expect(new Set(keys).size).toBe(1);
  });

  it('dos envíos seguidos del formulario (doble clic o Enter repetido) mandan uno solo', async () => {
    const pending = deferred();
    api.createToolLoans.mockReturnValue(pending.promise);
    const { user } = view();
    const form = await filledForm(user);
    await user.dblClick(form.getByRole('button', { name: 'Registrar préstamo' }));
    fireEvent.submit(form.getByRole('button', { name: 'Guardando…' }).closest('form'));
    expect(api.createToolLoans).toHaveBeenCalledTimes(1);
    expect(form.getByRole('button', { name: 'Guardando…' })).toHaveAttribute('aria-disabled', 'true');
    await act(async () => pending.resolve(saved));
  });
});

describe('errores del servidor: en su sitio y sin borrar lo escrito', () => {
  async function fail(error, options) {
    api.createToolLoans.mockRejectedValue(error);
    const utils = view(options);
    const form = await filledForm(utils.user);
    await submitLoan(utils.user, form);
    return { ...utils, form };
  }
  const keeps = (form) => {
    expect(quantityInput(form)).toHaveValue('2');
    expect(form.getByRole('group', { name: /Trabajador/ })).toHaveTextContent('PRUEBA UNO');
  };

  it.each([
    ['403 WAREHOUSE_FORBIDDEN', apiError(403, 'WAREHOUSE_FORBIDDEN', 'No tiene a su cargo ese almacén.'), 'No tiene a su cargo ese almacén.'],
    ['409 SERIALIZED', apiError(409, 'SERIALIZED_ITEM_SINGLE_UNIT', 'TL-001 tiene número de serie.'), 'TL-001 tiene número de serie.'],
    ['400 QUANTITY', apiError(400, 'QUANTITY_MUST_BE_INTEGER', 'Se presta por unidades enteras.'), 'Se presta por unidades enteras.'],
    ['500 en HTML', { response: { status: 500, data: '<html>boom</html>' } }, 'No se pudo registrar el préstamo. Intente nuevamente.'],
    ['sin red', new Error('Network Error'), 'No se pudo registrar el préstamo. Intente nuevamente.'],
  ])('%s', async (_, error, message) => {
    const { form } = await fail(error);
    expect(await form.findByRole('alert')).toHaveTextContent(message);
    keeps(form);
    expect(form.queryByText(/boom|Network Error/)).not.toBeInTheDocument();
  });

  it('un almacén que ya no es suyo hace recargar el alcance', async () => {
    const reload = vi.fn();
    const { form } = await fail(apiError(403, 'WAREHOUSE_FORBIDDEN', 'No.'), { warehouse: { reload } });
    await form.findByRole('alert');
    expect(reload).toHaveBeenCalled();
  });

  it('errores anidados por línea: cada uno junto a su campo', async () => {
    const detail = { items: [{ quantity: ['Demasiados decimales.'], note: ['Nota no válida.'] }] };
    const { form } = await fail({ response: { status: 400, data: { detail } } });
    expect(await form.findByText('Demasiados decimales.')).toBeInTheDocument();
    expect(quantityInput(form)).toHaveAccessibleDescription(expect.stringContaining('Demasiados decimales.'));
    expect(form.getByLabelText('Nota (opcional)')).toHaveAccessibleDescription('Nota no válida.');
    expect(form.getByRole('alert')).toHaveTextContent('Revise los campos marcados.');
    await waitFor(() => expect(quantityInput(form)).toHaveFocus());
    keeps(form);
  });

  it('el faltante de la segunda línea no se pinta en la primera', async () => {
    api.createToolLoans.mockRejectedValue(apiError(400, 'INSUFFICIENT_AVAILABLE_STOCK', 'Stock insuficiente.', {
      items: [{ inventory: 514, quantity: '2.000', loaned: '1.000', unserviceable: '1.000', available: '0.000' }],
    }));
    const { user } = view();
    const form = await filledForm(user);
    await user.click(form.getByRole('button', { name: 'Agregar ítem' }));
    await pickItem(user, form, 'CB-003', 1);
    await user.type(quantityInput(form, 1), '4');
    await submitLoan(user, form);
    const text = 'Disponible: 0 (existencias: 2, prestado: 1, inoperativo: 1).';
    expect(await form.findByText(text)).toBeInTheDocument();
    expect(quantityInput(form, 1)).toHaveAccessibleDescription(expect.stringContaining(text));
    expect(quantityInput(form)).not.toHaveAttribute('aria-invalid');
  });
});

describe('lo disponible en el formulario', () => {
  it('BUG: tras devolver, el formulario ya abierto sigue con el disponible anterior', async () => {
    api.returnToolLoans.mockResolvedValue({ data: { returns: [{ id: 1 }], loans: [], out_of_service: [] } });
    const { user } = view();
    const form = await openLend(user);
    await pickItem(user, form);
    await user.click(form.getByRole('button', { name: 'Cerrar' }));

    api.getInventory.mockResolvedValue({ data: [{ ...ITEMS[0], available_stock: '5.000' }] });
    await user.click(screen.getByRole('checkbox', { name: /Seleccionar TL-001/ }));
    await user.click(screen.getByRole('button', { name: /^Devolver/ }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Registrar devolución' }));
    await screen.findByText(/Devolución registrada:/);

    const again = await openLend(user);
    await waitFor(() => expect(again.getByText(/Disponible: 5 UND/)).toBeInTheDocument(), { timeout: 500 });
  });
});

describe('salir con peticiones en curso', () => {
  it('desmontar mientras guarda no escribe estados ni avisos de React', async () => {
    const pending = deferred();
    api.createToolLoans.mockReturnValue(pending.promise);
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { user, unmount } = view();
    const form = await filledForm(user);
    await submitLoan(user, form);
    unmount();
    await act(async () => pending.resolve(saved));
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it('el aviso de «guardado» y el almacén del envío son los del formulario', async () => {
    api.createToolLoans.mockResolvedValue({ data: { loans: [makeLoan(), makeLoan({ id: 89 })] } });
    api.getToolLoans.mockResolvedValue(listResponse([]));
    const { user } = view();
    const form = await filledForm(user);
    await submitLoan(user, form);
    expect(await form.findByText(/Préstamo registrado a PRUEBA UNO, Trabajador: 2 ítems\./)).toBeInTheDocument();
    expect(api.createToolLoans.mock.calls[0][1]).toBe(CENTRAL.id);
    expect(api.getInventory).toHaveBeenCalledWith({ no_page: true }, CENTRAL.id);
  });
});
