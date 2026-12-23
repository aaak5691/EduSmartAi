import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, download, request } from "../api";
import type { ImportIssue, ImportReport } from "../api";
import { Alert, Field, useAction } from "../ui";

function Issues({ title, issues }: { title: string; issues: ImportIssue[] }) {
  if (issues.length === 0) return null;
  return (
    <section>
      <h2>{title}</h2>
      <ul className="list">
        {issues.map((issue, index) => (
          <li key={index}>
            <div>
              <strong>Row {issue.row}</strong>
              <span>{issue.message}</span>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ImportStudents() {
  const [checked, setChecked] = useState<{ file: File; report: ImportReport } | null>(null);
  const [imported, setImported] = useState<number | null>(null);
  const [inputKey, setInputKey] = useState(0);
  const { busy, error, run } = useAction();

  async function check(file: File) {
    setChecked({ file, report: await request<ImportReport>("POST", "/students/import/check", file) });
  }

  function cancel() {
    setChecked(null);
    setInputKey((key) => key + 1);
  }

  return (
    <>
      <p>
        <Link to="/students">All students</Link>
      </p>
      <h1>Import students</h1>
      <p>
        Fill in the template, one student per row, up to 2,000 rows. Students join the current year, and the class and
        section must already be under Setup. Write dates as day/month/year.
      </p>
      <div className="toolbar">
        <button
          className="secondary"
          disabled={busy}
          onClick={() => void run(() => download("/students/import/template", "students.csv"))}
        >
          Download template
        </button>
      </div>
      <Field
        key={inputKey}
        label="CSV file"
        type="file"
        accept=".csv,text/csv"
        disabled={busy}
        onChange={(event) => {
          const file = event.target.files?.[0];
          setChecked(null);
          setImported(null);
          if (file) void run(() => check(file));
        }}
      />
      {busy && <p role="status">Please wait.</p>}
      {error && <Alert>{error}</Alert>}
      {imported !== null && <Alert kind="success">Students imported: {imported}.</Alert>}
      {checked && (
        <>
          {checked.report.errors.length > 0 ? (
            <Alert>Nothing was saved. Correct these rows in your file, save it and choose it again.</Alert>
          ) : (
            <>
              <Alert kind="success">
                The file is ready. Students to add: {checked.report.student_count}. Nothing is saved yet.
              </Alert>
              <div className="toolbar">
                <button
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      try {
                        const report = await request<ImportReport>("POST", "/students/import", checked.file);
                        setImported(report.student_count);
                        cancel();
                      } catch (caught) {
                        if (!(caught instanceof ApiError && caught.status === 422)) throw caught;
                        // The school's records changed since the check, so show the new problems.
                        await check(checked.file);
                      }
                    })
                  }
                >
                  Import students
                </button>
                <button className="secondary" disabled={busy} onClick={cancel}>
                  Cancel
                </button>
              </div>
            </>
          )}
          <Issues title="Errors" issues={checked.report.errors} />
          <Issues title="Possible duplicates" issues={checked.report.warnings} />
        </>
      )}
    </>
  );
}
