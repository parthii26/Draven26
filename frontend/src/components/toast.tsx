"use client";

/**
 * Minimal toast queue. Deliberately not a context provider: pages can call
 * `useToasts()` locally, and the region renders inside the page.
 */

import { useCallback, useMemo, useRef, useState } from "react";

import type { ToastMessage, ToastTone } from "./ui";

const AUTO_DISMISS_MS = 4500;

export function useToasts() {
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const push = useCallback(
    (text: string, tone: ToastTone = "success") => {
      const id = nextId.current++;
      setToasts((current) => [...current, { id, tone, text }]);
      window.setTimeout(() => {
        setToasts((current) => current.filter((toast) => toast.id !== id));
      }, AUTO_DISMISS_MS);
      return id;
    },
    [],
  );

  return useMemo(() => ({ toasts, push, dismiss }), [toasts, push, dismiss]);
}
