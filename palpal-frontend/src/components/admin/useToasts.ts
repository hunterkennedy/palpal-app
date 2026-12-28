'use client';

import { useCallback, useState } from 'react';
import type { ToastItem } from './ui';
import type { ToastOptions } from './AdminContext';

let toastCounter = 0;

export type ToastFn = (
  message: string,
  tone?: ToastItem['tone'],
  options?: ToastOptions,
) => void;

export function useToasts() {
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const toast = useCallback<ToastFn>(
    (message, tone = 'ok', options) => {
      const id = ++toastCounter;
      setToasts((prev) => [
        ...prev.slice(-3),
        { id, message, tone, detail: options?.detail, action: options?.action },
      ]);
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((item) => item.id !== id));
      }, tone === 'error' ? 7000 : 4200);
    },
    [],
  );

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  return { toasts, toast, dismissToast };
}
