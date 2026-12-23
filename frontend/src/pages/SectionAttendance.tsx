import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { download, request } from "../api";
import type { AttendanceSheet, AttendanceStatus, SectionMonth } from "../api";
import { Alert, Field, formatDate, MonthPicker, useAction, useLoad } from "../ui";

function Marks({ sheet, onSave }: { sheet: AttendanceSheet; onSave: (body: unknown) => Promise<void> }) {
  // Only students who are not present are kept here, so everyone starts as present.
  const [away, setAway] = useState<Record<string, AttendanceStatus>>(() =>
    Object.fromEntries(
      sheet.students.flatMap(({ id, status }) => (status && status !== "present" ? [[id, status]] : [])),
    ),
  );
  const [reason, setReason] = useState("");
  const { busy, error, run } = useAction();
  const count = (status: AttendanceStatus) => sheet.students.filter(({ id }) => away[id] === status).length;
  const absent = count("absent");
  const late = count("late");

  return (
    <>
      <ul className="list sheet">
        {sheet.students.map((student) => (
          <li key={student.id}>
            <div>
              <strong>{student.full_name}</strong>
              <span className="muted">{student.admission_number}</span>
            </div>
            {sheet.can_edit ? (
              <div className="actions">
                {(["absent", "late"] as const).map((status) => (
                  <button
                    key={status}
                    type="button"
                    className={`secondary mark ${status}`}
                    aria-pressed={away[student.id] === status}
                    aria-label={`${student.full_name}: ${status}`}
                    disabled={busy}
                    onClick={() =>
                      setAway({ ...away, [student.id]: away[student.id] === status ? "present" : status })
                    }
                  >
                    {status === "absent" ? "Absent" : "Late"}
                  </button>
                ))}
              </div>
            ) : (
              <span>{student.status ?? "not marked"}</span>
            )}
          </li>
        ))}
      </ul>
      {sheet.can_edit && (
        <div className="save-bar">
          {error && <Alert>{error}</Alert>}
          {sheet.needs_reason && (
            <Field
              label="Reason for changing an earlier day"
              hint="Kept in the activity log. Do not name the student."
              value={reason}
              maxLength={300}
              onChange={(event) => setReason(event.target.value)}
            />
          )}
          <p role="status">
            Present {sheet.students.length - absent - late}, absent {absent}, late {late}
          </p>
          <button
            disabled={busy || (sheet.needs_reason && !reason.trim())}
            onClick={() =>
              void run(() =>
                onSave({
                  day: sheet.day,
                  marks: sheet.students.map(({ id }) => ({ student_id: id, status: away[id] ?? "present" })),
                  reason,
                }),
              )
            }
          >
            {sheet.saved_at ? "Save changes" : "Save attendance"}
          </button>
        </div>
      )}
    </>
  );
}

export function DayPage({ back }: { back: string }) {
  const { id } = useParams();
  const [search, setSearch] = useSearchParams();
  const day = search.get("day");
  const path = `/attendance/sections/${id}/day`;
  const { data: sheet, error, reload } = useLoad<AttendanceSheet>(day ? `${path}?day=${day}` : path);
  const [saved, setSaved] = useState(false);

  return (
    <>
      <p>
        <Link to={back}>Back</Link>
      </p>
      <h1>{sheet ? `Attendance, ${sheet.section}` : "Attendance"}</h1>
      {error && <Alert>{error}</Alert>}
      {sheet && (
        <>
          <Field
            label="Day"
            type="date"
            value={sheet.day}
            max={sheet.today}
            onChange={(event) => {
              setSaved(false);
              if (event.target.value) setSearch({ day: event.target.value }, { replace: true });
            }}
          />
          {saved && <Alert kind="success">Attendance saved.</Alert>}
          {sheet.holiday && <Alert>This day is a holiday: {sheet.holiday}. It does not count.</Alert>}
          {!sheet.holiday && !sheet.can_edit && (
            <p>
              {sheet.day < sheet.today
                ? "Only a school admin can change this day."
                : "This day is outside the academic year."}
            </p>
          )}
          <p className="muted">
            {sheet.saved_at
              ? `Saved by ${sheet.saved_by_email} on ${new Date(sheet.saved_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}.`
              : `Not saved yet for ${formatDate(sheet.day)}.`}
          </p>
          {sheet.students.length === 0 ? (
            <p>No students to mark in this section.</p>
          ) : (
            <Marks
              key={`${sheet.day} ${sheet.saved_at}`}
              sheet={sheet}
              onSave={async (body) => {
                setSaved(false);
                await request("PUT", path, body);
                await reload();
                setSaved(true);
              }}
            />
          )}
        </>
      )}
    </>
  );
}

export function MonthPage({ back }: { back: string }) {
  const { id } = useParams();
  const [month, setMonth] = useState<string | null>(null);
  const path = `/attendance/sections/${id}/month`;
  const { data, error } = useLoad<SectionMonth>(month ? `${path}?month=${month}` : path);
  const exporting = useAction();
  const shown = month ?? data?.month;

  return (
    <>
      <p>
        <Link to={back}>Back</Link>
      </p>
      <h1>{data ? `Monthly attendance, ${data.section}` : "Monthly attendance"}</h1>
      {(error ?? exporting.error) && <Alert>{error ?? exporting.error}</Alert>}
      {shown && <MonthPicker month={shown} onChange={setMonth} />}
      {data && (
        <>
          <p className="muted">
            Late counts as attended. Students below {data.threshold}% are highlighted. Holidays and unmarked days are
            left out.
          </p>
          <div className="table">
            <table>
              <thead>
                <tr>
                  <th scope="col">Student</th>
                  <th scope="col">Present</th>
                  <th scope="col">Absent</th>
                  <th scope="col">Late</th>
                  <th scope="col">%</th>
                </tr>
              </thead>
              <tbody>
                {data.students.map((student) => (
                  <tr key={student.id} className={student.below_threshold ? "low" : undefined}>
                    <th scope="row">
                      {student.full_name}
                      {student.below_threshold && <small className="low-note">Low attendance</small>}
                    </th>
                    <td>{student.present}</td>
                    <td>{student.absent}</td>
                    <td>{student.late}</td>
                    <td>{student.percentage ?? "none"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button
            className="secondary"
            disabled={exporting.busy}
            onClick={() =>
              void exporting.run(() =>
                download(`${path}/export?month=${data.month}`, `attendance-${data.section}-${data.month}.csv`),
              )
            }
          >
            Export to CSV
          </button>
        </>
      )}
    </>
  );
}
