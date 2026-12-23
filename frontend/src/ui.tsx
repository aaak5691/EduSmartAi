import { useId, useState } from "react";
import type { FormEvent, InputHTMLAttributes, ReactNode } from "react";
import { errorText } from "./api";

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
