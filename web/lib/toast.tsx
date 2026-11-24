"use client";

import Link from "next/link";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

export type ToastAction = {
  label: string;
  href: string;
  onClick?: () => void;
};

type Toast = {
  id: number;
  message: string;
  action?: ToastAction;
};

const ToastContext = createContext<
  ((message: string, action?: ToastAction) => void) | null
>(null);

export function useToast() {
  const showToast = useContext(ToastContext);
  if (!showToast) throw new Error("useToast requires a ToastProvider.");
  return showToast;
}

function ToastItem({
  toast,
  dismiss,
}: {
  toast: Toast;
  dismiss: (id: number) => void;
}) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const previousFocus = useRef<HTMLElement | null>(null);
  const { id, message, action } = toast;

  useEffect(() => {
    if (hovered || focused) return;
    const timer = window.setTimeout(() => dismiss(id), action ? 8_000 : 5_000);
    return () => window.clearTimeout(timer);
  }, [action, dismiss, focused, hovered, id]);

  return (
    <div
      className="toast"
      onPointerEnter={(event) => {
        if (event.pointerType === "mouse") setHovered(true);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === "mouse") setHovered(false);
      }}
      onFocus={(event) => {
        if (event.currentTarget.contains(event.relatedTarget)) return;
        previousFocus.current =
          event.relatedTarget instanceof HTMLElement
            ? event.relatedTarget
            : null;
        setFocused(true);
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget))
          setFocused(false);
      }}
    >
      <span className="toast-mark" aria-hidden="true">
        ✓
      </span>
      <div>
        <p>{message}</p>
        {action && (
          <Link
            href={action.href}
            onClick={() => {
              action.onClick?.();
              dismiss(id);
            }}
          >
            {action.label}
          </Link>
        )}
      </div>
      <button
        type="button"
        className="toast-dismiss"
        aria-label="Dismiss notification"
        onClick={() => {
          previousFocus.current?.focus({ preventScroll: true });
          dismiss(id);
        }}
      >
        <span aria-hidden="true">×</span>
      </button>
    </div>
  );
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const sequence = useRef(0);

  const showToast = useCallback((message: string, action?: ToastAction) => {
    const id = ++sequence.current;
    setToasts((current) => [...current, { id, message, action }]);
  }, []);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  return (
    <ToastContext.Provider value={showToast}>
      {children}
      <section
        aria-label="Notifications"
        aria-live="polite"
        aria-relevant="additions"
        className="toast-stack"
      >
        {toasts.map((toast) => (
          <ToastItem key={toast.id} toast={toast} dismiss={dismiss} />
        ))}
      </section>
    </ToastContext.Provider>
  );
}
