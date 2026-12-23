import { useCallback, useEffect, useState } from "react";
import { request, ROLE_NAMES } from "../api";
import type { AuditEvent, Role } from "../api";
import { Alert, useAction } from "../ui";

const PAGE_SIZE = 50;

const role = (value: string) => ROLE_NAMES[value as Role] ?? value;

const DESCRIPTIONS: Record<string, (details: Record<string, string>) => string> = {
  "auth.signed_in": () => "Signed in",
  "auth.signed_out": () => "Signed out",
  "auth.sign_in_failed": () => "Sign-in failed",
  "auth.second_step_enabled": () => "Set up the second sign-in step",
  "auth.recovery_code_used": () => "Used a recovery code",
  "auth.invite_accepted": () => "Accepted the invitation",
  "auth.password_reset": () => "Reset their password",
  "auth.school_opened": () => "Opened this school",
  "school.created": (d) => `Created ${d.name}`,
  "staff.invited": (d) => `Invited ${d.email} as ${role(d.role)}`,
  "staff.role_changed": (d) => `Changed ${d.email} from ${role(d.from)} to ${role(d.to)}`,
  "staff.removed": (d) => `Removed ${d.email}, ${role(d.role)}`,
};

export function AuditLog() {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [more, setMore] = useState(false);
  const { busy, error, run } = useAction();

  const fetchPage = useCallback(
    (before?: number) =>
      request<AuditEvent[]>("GET", `/audit-events?limit=${PAGE_SIZE}${before ? `&before=${before}` : ""}`),
    [],
  );

  useEffect(() => {
    void run(async () => {
      const page = await fetchPage();
      setEvents(page);
      setMore(page.length === PAGE_SIZE);
    });
  }, []);

  return (
    <>
      <h1>Activity log</h1>
      <p className="muted">Sign-ins and changes in your school. Entries cannot be edited or deleted.</p>
      {error && <Alert>{error}</Alert>}
      <ul className="list">
        {events.map((event) => (
          <li key={event.id}>
            <div>
              <strong>{DESCRIPTIONS[event.action]?.(event.details) ?? event.action}</strong>
              <span className="muted">{event.actor_email}</span>
            </div>
            <time className="muted" dateTime={event.created_at}>
              {new Date(event.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
            </time>
          </li>
        ))}
      </ul>
      {more && (
        <button
          className="secondary"
          disabled={busy}
          onClick={() =>
            run(async () => {
              const page = await fetchPage(events[events.length - 1]?.id);
              setEvents((current) => [...current, ...page]);
              setMore(page.length === PAGE_SIZE);
            })
          }
        >
          Show older
        </button>
      )}
    </>
  );
}
