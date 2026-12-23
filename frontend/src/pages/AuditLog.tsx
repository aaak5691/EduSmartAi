import { useCallback, useEffect, useState } from "react";
import { formatDollars, METHOD_NAMES, request, ROLE_NAMES } from "../api";
import type { AuditEvent, PaymentMethod, Role } from "../api";
import { Alert, formatDate, formatMoney, formatTime, useAction } from "../ui";

const PAGE_SIZE = 50;

const role = (value: string) => ROLE_NAMES[value as Role] ?? value;

const because = (d: Record<string, string>) => (d.reason ? `. Reason: ${d.reason}` : "");

const method = (value: string) => METHOD_NAMES[value as PaymentMethod] ?? value;

const concession = (d: Record<string, string>) =>
  d.kind === "percentage" ? `${Number(d.value)}%` : formatMoney(d.value);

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
  "auth.second_step_reset": () => "Second sign-in step reset by the platform operator",
  "year.created": (d) => `Added the year ${d.name}`,
  "year.updated": (d) => `Changed the year ${d.name}`,
  "year.made_current": (d) => `Made ${d.name} the current year`,
  "class.created": (d) => `Added the class ${d.name}`,
  "class.renamed": (d) => `Renamed the class ${d.from} to ${d.to}`,
  "class.deleted": (d) => `Deleted the class ${d.name}`,
  "subject.created": (d) => `Added the subject ${d.name}`,
  "subject.renamed": (d) => `Renamed the subject ${d.from} to ${d.to}`,
  "subject.deleted": (d) => `Deleted the subject ${d.name}`,
  "section.created": (d) => `Added the section ${d.name}, ${d.year}`,
  "section.renamed": (d) => `Renamed the section ${d.from} to ${d.to}`,
  "section.deleted": (d) => `Deleted the section ${d.name}, ${d.year}`,
  "teacher.assigned": (d) => `Assigned ${d.teacher} to ${d.subject} in ${d.section}`,
  "teacher.unassigned": (d) => `Took ${d.teacher} off ${d.subject} in ${d.section}`,
  "student.created": (d) => `Added student ${d.admission_number}`,
  "student.updated": (d) => `Changed the details of student ${d.admission_number}`,
  "student.section_changed": (d) => `Put student ${d.admission_number} in ${d.section}, ${d.year}`,
  "students.imported": (d) => `Imported students from a file: ${d.count}`,
  "students.moved_up": (d) => `Moved students from ${d.from} to ${d.to}: ${d.count}`,
  "guardian.added": (d) => `Added a guardian to student ${d.admission_number}`,
  "guardian.updated": (d) => `Changed a guardian of student ${d.admission_number}`,
  "guardian.removed": (d) => `Removed a guardian from student ${d.admission_number}`,
  "guardian.invited": (d) => `Gave ${d.email} parent access, student ${d.admission_number}`,
  "guardian.access_stopped": (d) => `Stopped parent access of ${d.email}, student ${d.admission_number}`,
  "paper.approved": (d) => `Approved the question paper ${d.title}, ${d.class}, ${d.subject}`,
  "paper.reopened": (d) => `Reopened the question paper ${d.title}, ${d.class}, ${d.subject}`,
  "ai_limit.changed": (d) =>
    `Changed the monthly AI limit from ${formatDollars(d.from)} to ${formatDollars(d.to)}`,
  "holiday.created": (d) => `Added the holiday ${d.name}, ${formatDate(d.from)} to ${formatDate(d.to)}`,
  "holiday.deleted": (d) => `Deleted the holiday ${d.name}, ${formatDate(d.from)} to ${formatDate(d.to)}`,
  "attendance.threshold_changed": (d) => `Changed the attendance limit from ${d.from}% to ${d.to}%`,
  "attendance.marked": (d) =>
    `Marked ${d.section} for ${formatDate(d.day)}: ${d.present} present, ${d.absent} absent, ${d.late} late${because(d)}`,
  "attendance.corrected": (d) =>
    `Changed attendance of student ${d.admission_number} on ${formatDate(d.day)} from ${d.from ?? "not marked"} to ${d.to}${because(d)}`,
  "fees.structure_created": (d) => `Added fees for ${d.class}, ${d.year}: ${formatMoney(d.total)}`,
  "fees.structure_changed": (d) => `Changed fees for ${d.class}, ${d.year}: now ${formatMoney(d.total)}`,
  "fees.dues_created": (d) =>
    `Charged ${d.instalment} to ${d.class}, ${d.year}: ${formatMoney(d.amount)} each, ${d.count} students`,
  "fees.concession_given": (d) =>
    `Gave student ${d.admission_number} a concession of ${concession(d)} on ${d.applies_to}${because(d)}`,
  "fees.concession_withdrawn": (d) =>
    `Withdrew the concession of ${concession(d)} from student ${d.admission_number}${because(d)}`,
  "fees.payment_recorded": (d) =>
    `Received ${formatMoney(d.amount)} by ${method(d.method)} for student ${d.admission_number}, receipt ${d.receipt}`,
  "fees.payment_reversed": (d) =>
    `Reversed receipt ${d.receipt} of ${formatMoney(d.amount)}, student ${d.admission_number}${because(d)}`,
  "fees.reminder_days_changed": (d) => `Changed fee reminders from ${d.from} to ${d.to} days before the due date`,
  "notice.posted": (d) => `Posted the notice ${d.title} to ${d.audience}`,
  "notice.scheduled": (d) => `Scheduled the notice ${d.title} to ${d.audience} for ${formatTime(d.at)}`,
  "notice.cancelled": (d) => `Cancelled the notice ${d.title}`,
  "school.exported": () => "Downloaded all of the school's data",
  "consent.given": (d) => `Recorded consent for ${d.purpose}, student ${d.admission_number}`,
  "consent.withdrawn": (d) => `Recorded withdrawn consent for ${d.purpose}, student ${d.admission_number}`,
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
              {formatTime(event.created_at)}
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
