import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { FormEvent, InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";
import { errorText, request } from "./api";

export function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} aria-describedby={hint ? `${id}-hint` : undefined} {...input} />
      {hint && (
        <small id={`${id}-hint`} className="muted">
          {hint}
        </small>
      )}
    </div>
  );
}

export function Select({
  label,
  children,
  ...select
}: { label: string; children: ReactNode } & SelectHTMLAttributes<HTMLSelectElement>) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <select id={id} {...select}>
        {children}
      </select>
    </div>
  );
}

export function Alert({ kind = "error", children }: { kind?: "error" | "success"; children: ReactNode }) {
  return (
    <p className={`alert ${kind}`} role={kind === "error" ? "alert" : "status"}>
      {children}
    </p>
  );
}

/** Runs one action at a time and keeps its error for display. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

/** Loads a path again whenever it changes. A null path loads nothing. */
export function useLoad<T>(path: string | null) {
  const [loaded, setLoaded] = useState<{ path: string; data: T } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const turn = ++latest.current;
    setError(null);
    if (path === null) return null;
    try {
      const data = await request<T>("GET", path);
      if (turn === latest.current) setLoaded({ path, data });
      return data;
    } catch (caught) {
      if (turn === latest.current) setError(errorText(caught));
      return null;
    }
  }, [path]);
  useEffect(() => void reload(), [reload]);

  return { data: loaded?.path === path ? loaded.data : null, error, reload };
}

/** A form behind a heading. It closes once the form is saved. */
export function FormPanel({
  title,
  submit,
  onSubmit,
  children,
}: {
  title: string;
  submit: string;
  onSubmit: (values: Record<string, string>) => Promise<void>;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && (
        <ActionForm
          submit={submit}
          onSubmit={async (values) => {
            await onSubmit(values);
            setOpen(false);
          }}
        >
          {children}
        </ActionForm>
      )}
    </details>
  );
}

/** Asks once more before doing something that takes access or records away. */
export function ConfirmButton({
  name,
  confirm,
  busy,
  onConfirm,
}: {
  name: string;
  confirm: string;
  busy: boolean;
  onConfirm: () => void;
}) {
  const [asking, setAsking] = useState(false);
  if (!asking)
    return (
      <button type="button" className="secondary" disabled={busy} onClick={() => setAsking(true)}>
        {name}
      </button>
    );
  return (
    <>
      <button
        type="button"
        className="danger"
        disabled={busy}
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        {confirm}
      </button>
      <button type="button" className="secondary" onClick={() => setAsking(false)}>
        Cancel
      </button>
    </>
  );
}

export function formatDate(day: string) {
  return new Date(`${day}T00:00`).toLocaleDateString(undefined, { dateStyle: "medium" });
}

const RUPEES = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });

export function formatMoney(amount: string) {
  return RUPEES.format(Number(amount));
}

/** Moves through months written as 2026-09. */
export function MonthPicker({ month, onChange }: { month: string; onChange: (month: string) => void }) {
  const [year, number] = month.split("-").map(Number);
  function move(by: number) {
    const moved = new Date(Date.UTC(year, number - 1 + by, 1));
    onChange(moved.toISOString().slice(0, 7));
  }
  return (
    <div className="months">
      <button type="button" className="secondary" aria-label="Previous month" onClick={() => move(-1)}>
        Previous
      </button>
      <strong role="status">
        {new Date(year, number - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" })}
      </strong>
      <button type="button" className="secondary" aria-label="Next month" onClick={() => move(1)}>
        Next
      </button>
    </div>
  );
}

export function ActionForm({
  submit,
  onSubmit,
  children,
}: {
  submit: string;
  onSubmit: (values: Record<string, string>, form: HTMLFormElement) => Promise<void>;
  children: ReactNode;
}) {
  const { busy, error, run } = useAction();
  function handle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form)) as Record<string, string>;
    void run(() => onSubmit(values, form));
  }
  return (
    <form onSubmit={handle}>
      {children}
      {error && <Alert>{error}</Alert>}
      <button type="submit" disabled={busy}>
        {busy ? "Please wait" : submit}
      </button>
    </form>
  );
}

export function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="card">
      <p className="brand">EduSmart AI</p>
      <h1>{title}</h1>
      {children}
    </main>
  );
}
