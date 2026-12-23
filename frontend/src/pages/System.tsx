import type { MaintenanceRun, SystemStatus } from "../api";
import { Alert, formatTime, useLoad } from "../ui";

const PARTS: [keyof Pick<SystemStatus, "database" | "background_work" | "email">, string][] = [
  ["database", "Database"],
  ["background_work", "Alerts, reminders and question papers"],
  ["email", "Mail server"],
];

function describe(run: MaintenanceRun) {
  if (run.kind === "restore_test") return `Restore test worked: ${run.details.rows} rows from ${run.details.file}`;
  return `Backup ${run.details.file}, ${(Number(run.details.bytes) / 1e6).toFixed(1)} MB`;
}

export function System() {
  const { data, error } = useLoad<SystemStatus>("/platform/system");
  return (
    <>
      <h1>System</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          {data.backup_overdue && <Alert>There is no backup from the last day.</Alert>}
          {data.restore_test_overdue && <Alert>No backup was restored as a test in the last month.</Alert>}
          <ul className="list">
            {PARTS.map(([part, name]) => (
              <li key={part}>
                <div>
                  <strong>{name}</strong>
                </div>
                <span className={data[part] ? "muted" : "problem"}>{data[part] ? "Working" : "Not working"}</span>
              </li>
            ))}
          </ul>
          <p>
            {data.alert_email
              ? `Errors, failed work and missing backups are emailed to ${data.alert_email}.`
              : "No alert email is set, so problems are only written to the API log."}
          </p>
          <h2 className="after">Backups and restore tests</h2>
          {data.runs.length === 0 && <p>None yet. The steps are in docs/operations.md.</p>}
          <ul className="list">
            {data.runs.map((run) => (
              <li key={run.finished_at}>
                <div>
                  <strong>{describe(run)}</strong>
                  <span className="muted">Took {run.seconds === 1 ? "1 second" : `${run.seconds} seconds`}</span>
                </div>
                <time className="muted" dateTime={run.finished_at}>
                  {formatTime(run.finished_at)}
                </time>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
