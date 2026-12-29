import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ToastProvider } from './ToastContext';
import { useToast } from './useToast';

// SYSPCC-025 · react-frontend ronda 3 — textos de usuario del aviso emergente.

function Trigger() {
  const { showToast } = useToast();
  return <button type="button" onClick={() => showToast({ type: 'success', message: 'Todo bien.' })}>Avisar</button>;
}

describe('ToastContext', () => {
  it('el botón de cerrar se llama «Cerrar notificación» (con tilde) y quita el aviso', async () => {
    const user = userEvent.setup();
    render(<ToastProvider><Trigger /></ToastProvider>);
    await user.click(screen.getByRole('button', { name: 'Avisar' }));
    expect(await screen.findByText('Todo bien.')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cerrar notificación' }));
    expect(screen.queryByText('Todo bien.')).not.toBeInTheDocument();
  });

  describe('temporizadores', () => {
    afterEach(() => vi.useRealTimers());
    const show = () => {
      vi.useFakeTimers();
      const view = render(<ToastProvider><Trigger /></ToastProvider>);
      fireEvent.click(screen.getByRole('button', { name: 'Avisar' }));
      return view;
    };

    it('el aviso se quita solo al cumplirse su duración', () => {
      show();
      act(() => vi.advanceTimersByTime(3999));
      expect(screen.getByText('Todo bien.')).toBeInTheDocument();
      act(() => vi.advanceTimersByTime(1));
      expect(screen.queryByText('Todo bien.')).not.toBeInTheDocument();
      expect(vi.getTimerCount()).toBe(0);
    });

    it.each([
      ['desmontar el proveedor', (view) => view.unmount()],
      ['cerrar el aviso', () => fireEvent.click(screen.getByRole('button', { name: 'Cerrar notificación' }))],
    ])('no queda ninguno pendiente al %s', (_name, finish) => {
      const view = show();
      act(() => finish(view));
      expect(vi.getTimerCount()).toBe(0);
    });
  });
});
