// Shared building blocks: buttons, fields, cards, states, error box, dialog, toast.

import {
  createContext, useCallback, useContext, useEffect, useId, useRef, useState,
  type ButtonHTMLAttributes, type ReactNode,
} from "react";
import { ChevronRight, CircleAlert, Info, LoaderCircle, TriangleAlert, X } from "lucide-react";
import { ApiError, toApiError } from "./api";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

// ---- buttons --------------------------------------------------------------------------------

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
  busy?: boolean;
  icon?: ReactNode;
};

export function Button({ variant = "secondary", size = "md", busy = false, icon, children, className, disabled, ...rest }: ButtonProps) {
  const look = {
    primary: "bg-accent text-on-accent border-accent hover:bg-accent-strong hover:border-accent-strong",
    secondary: "bg-surface text-ink border-line-strong hover:bg-sunken",
    ghost: "bg-transparent text-muted border-transparent hover:bg-sunken hover:text-ink",
    danger: "bg-surface text-danger border-danger-line hover:bg-danger-soft",
  }[variant];
  return (
    <button
      type="button"
      {...rest}
      disabled={disabled || busy}
      className={cx(
        "inline-flex items-center justify-center gap-2 rounded-md border font-medium whitespace-nowrap",
        "transition-colors disabled:opacity-50 disabled:cursor-not-allowed",
        size === "sm" ? "h-8 px-3 text-[13px]" : "h-9 px-4 text-sm",
        look, className,
      )}
    >
      {busy ? <LoaderCircle size={16} className="spin" aria-hidden="true" /> : icon}
      {children}
    </button>
  );
}

// ---- form fields ----------------------------------------------------------------------------

export const inputClass =
  "h-9 w-full rounded-md border border-line-strong bg-surface px-3 text-sm text-ink " +
  "placeholder:text-faint disabled:bg-sunken disabled:text-faint";

export function Field({ label, hint, error, children, className }: {
  label: string; hint?: string; error?: string | null; className?: string;
  children: (props: { id: string; "aria-describedby"?: string; "aria-invalid"?: boolean }) => ReactNode;
}) {
  const id = useId();
  const noteId = `${id}-note`;
  const note = error || hint;
  return (
    <div className={cx("flex flex-col gap-1.5", className)}>
      <label htmlFor={id} className="text-[13px] font-medium text-ink">{label}</label>
      {children({ id, "aria-describedby": note ? noteId : undefined, "aria-invalid": error ? true : undefined })}
      {note ? (
        <p id={noteId} className={cx("text-[13px]", error ? "text-danger" : "text-muted")}>{note}</p>
      ) : null}
    </div>
  );
}

// ---- layout ---------------------------------------------------------------------------------

export function Page({ title, subtitle, actions, children }: {
  title: string; subtitle?: string; actions?: ReactNode; children: ReactNode;
}) {
  return (
    <div className="mx-auto flex w-full max-w-[1180px] flex-col gap-6 px-8 py-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-[22px] font-semibold leading-7 tracking-tight text-ink">{title}</h1>
          {subtitle ? <p className="mt-1 text-sm text-muted">{subtitle}</p> : null}
        </div>
        {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
      </header>
      {children}
    </div>
  );
}

export function Card({ title, description, actions, children, className }: {
  title?: string; description?: string; actions?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={cx("rounded-lg border border-line bg-surface", className)}>
      {title ? (
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-6 py-4">
          <div>
            <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
            {description ? <p className="mt-0.5 text-[13px] text-muted">{description}</p> : null}
          </div>
          {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
        </div>
      ) : null}
      <div className="p-6">{children}</div>
    </section>
  );
}

export function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="text-[12px] font-medium uppercase tracking-wide text-faint">{label}</div>
      <div className="mt-1 text-xl font-semibold tabular-nums text-ink">{value}</div>
      {note ? <div className="mt-0.5 text-[12px] text-muted">{note}</div> : null}
    </div>
  );
}

export function Badge({ tone = "neutral", children }: {
  tone?: "neutral" | "accent" | "warn" | "danger"; children: ReactNode;
}) {
  const look = {
    neutral: "border-line bg-sunken text-muted",
    accent: "border-transparent bg-accent-soft text-accent-ink",
    warn: "border-warn-line bg-warn-soft text-warn",
    danger: "border-danger-line bg-danger-soft text-danger",
  }[tone];
  return (
    <span className={cx("inline-flex items-center rounded border px-1.5 py-px text-[12px] font-medium leading-5 whitespace-nowrap", look)}>
      {children}
    </span>
  );
}

// ---- states ---------------------------------------------------------------------------------

export function EmptyState({ icon, title, children, action }: {
  icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-line-strong px-6 py-12 text-center">
      {icon ? <div className="text-faint" aria-hidden="true">{icon}</div> : null}
      <h3 className="text-[15px] font-semibold text-ink">{title}</h3>
      {children ? <div className="max-w-md text-sm text-muted">{children}</div> : null}
      {action ? <div className="mt-1">{action}</div> : null}
    </div>
  );
}

export function Loading({ label = "Loading", lines = 3 }: { label?: string; lines?: number }) {
  return (
    <div role="status" aria-live="polite" className="flex flex-col gap-3">
      <span className="sr-only">{label}</span>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton h-9" style={{ width: `${92 - i * 14}%` }} />
      ))}
    </div>
  );
}

export function Notice({ tone = "info", title, children }: {
  tone?: "info" | "warn"; title?: string; children: ReactNode;
}) {
  const warn = tone === "warn";
  return (
    <div
      role={warn ? "alert" : "note"}
      className={cx("flex gap-3 rounded-md border px-4 py-3 text-sm",
        warn ? "border-warn-line bg-warn-soft text-warn" : "border-line bg-sunken text-muted")}
    >
      <span className="mt-0.5 shrink-0" aria-hidden="true">
        {warn ? <TriangleAlert size={16} /> : <Info size={16} />}
      </span>
      <div>
        {title ? <div className="font-semibold">{title}</div> : null}
        <div>{children}</div>
      </div>
    </div>
  );
}

/** A plain-language error with the technical details behind a "Show details" expander. */
export function ErrorBox({ error, message, details, onRetry }: {
  error?: unknown; message?: string | null; details?: string | null; onRetry?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const parsed = error !== undefined && error !== null ? toApiError(error) : null;
  const text = message ?? parsed?.message ?? "Something went wrong.";
  const more = details ?? parsed?.details ?? null;
  return (
    <div role="alert" className="rounded-md border border-danger-line bg-danger-soft px-4 py-3 text-sm text-danger">
      <div className="flex gap-3">
        <CircleAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="font-medium">{text}</p>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            {more ? (
              <button
                type="button"
                className="inline-flex items-center gap-1 text-[13px] underline underline-offset-2"
                aria-expanded={open}
                onClick={() => setOpen((v) => !v)}
              >
                <ChevronRight size={14} className={cx("transition-transform", open && "rotate-90")} aria-hidden="true" />
                {open ? "Hide details" : "Show details"}
              </button>
            ) : null}
            {onRetry ? (
              <button type="button" className="text-[13px] underline underline-offset-2" onClick={onRetry}>
                Try again
              </button>
            ) : null}
          </div>
          {open && more ? (
            <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded border border-danger-line bg-surface px-3 py-2 font-mono text-[12px] text-ink">
              {more}
            </pre>
          ) : null}
        </div>
      </div>
    </div>
  );
}

// ---- dialog ---------------------------------------------------------------------------------

export function ConfirmDialog({ open, title, children, confirmLabel, danger = false, busy = false, onConfirm, onCancel }: {
  open: boolean; title: string; children: ReactNode; confirmLabel: string; danger?: boolean;
  busy?: boolean; onConfirm: () => void; onCancel: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      onCancel={(event) => { event.preventDefault(); onCancel(); }}
      className="m-auto w-[min(92vw,460px)] rounded-lg border border-line bg-surface p-0 text-ink"
    >
      <div className="flex items-start justify-between gap-4 border-b border-line px-6 py-4">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        <button type="button" aria-label="Close" className="text-muted hover:text-ink" onClick={onCancel}>
          <X size={18} aria-hidden="true" />
        </button>
      </div>
      <div className="px-6 py-4 text-sm text-muted">{children}</div>
      <div className="flex justify-end gap-2 border-t border-line px-6 py-4">
        <Button onClick={onCancel}>Cancel</Button>
        <Button variant={danger ? "danger" : "primary"} busy={busy} onClick={onConfirm}>{confirmLabel}</Button>
      </div>
    </dialog>
  );
}

// ---- toast ----------------------------------------------------------------------------------

const ToastContext = createContext<(message: string) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [message, setMessage] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const show = useCallback((text: string) => {
    window.clearTimeout(timer.current);
    setMessage(text);
    timer.current = window.setTimeout(() => setMessage(null), 4000);
  }, []);
  return (
    <ToastContext.Provider value={show}>
      {children}
      <div aria-live="polite" role="status" className="pointer-events-none fixed bottom-6 left-1/2 z-50 -translate-x-1/2">
        {message ? (
          <div className="rounded-md border border-line-strong bg-ink px-4 py-2.5 text-sm font-medium text-bg shadow-sm">
            {message}
          </div>
        ) : null}
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);

// ---- data loading ---------------------------------------------------------------------------

export interface Loaded<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

/** Load something from the backend; reloads when `key` changes or reload() is called. */
export function useLoad<T>(loader: () => Promise<T>, key: string): Loaded<T> {
  const [state, setState] = useState<{ data: T | null; error: ApiError | null; loading: boolean }>({
    data: null, error: null, loading: true,
  });
  const [tick, setTick] = useState(0);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  useEffect(() => {
    let alive = true;
    setState((s) => ({ ...s, loading: true }));
    loaderRef.current()
      .then((data) => { if (alive) setState({ data, error: null, loading: false }); })
      .catch((cause) => { if (alive) setState({ data: null, error: toApiError(cause), loading: false }); });
    return () => { alive = false; };
  }, [key, tick]);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { ...state, reload };
}
