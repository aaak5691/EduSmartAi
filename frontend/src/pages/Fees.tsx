import { useState } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { download, METHOD_NAMES } from "../api";
import type { DayCollection, Outstanding, StudentPage } from "../api";
import { Alert, Field, formatDate, formatMoney, useAction, useLoad } from "../ui";
import { PaymentTitle, StudentFees } from "./FeeAccount";
import { FeeStructures } from "./FeeStructures";

function Overview() {
  const [search, setSearch] = useState("");
  const query = search.trim();
  const { data, error } = useLoad<StudentPage>(
    query ? `/students?${new URLSearchParams({ search: query, limit: "10" })}` : null,
  );
  return (
    <>
      <h1>Fees</h1>
      <div className="toolbar">
        <Link className="button" to="collection">
          Day's collection
        </Link>
        <Link className="button" to="outstanding">
          Outstanding
        </Link>
        <Link className="button" to="structures">
          Fee structures
        </Link>
      </div>
      <section>
        <h2>Find a student</h2>
        <p className="muted">Open a student to take a payment, print a receipt or see what is due.</p>
        <Field
          label="Name or admission number"
          type="search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        {error && <Alert>{error}</Alert>}
        {data?.total === 0 && <p>No student matches.</p>}
        <ul className="list">
          {data?.students.map((student) => (
            <li key={student.id}>
              <div>
                <Link to={`students/${student.id}`}>{student.full_name}</Link>
                <span className="muted">
                  {student.admission_number}
                  {student.class_name && `, ${student.class_name} ${student.section_name}`}
                </span>
              </div>
            </li>
          ))}
        </ul>
        {data && data.total > data.students.length && (
          <p className="muted">{data.total} students match. Type more to narrow it down.</p>
        )}
      </section>
    </>
  );
}

function ExportButton({ path, fileName }: { path: string; fileName: string }) {
  const { busy, error, run } = useAction();
  return (
    <>
      {error && <Alert>{error}</Alert>}
      <button className="secondary" disabled={busy} onClick={() => void run(() => download(path, fileName))}>
        Export to CSV
      </button>
    </>
  );
}

function Collection() {
  const [day, setDay] = useState<string | null>(null);
  const { data, error } = useLoad<DayCollection>(day ? `/fees/collection?day=${day}` : "/fees/collection");
  return (
    <>
      <p>
        <Link to="/fees">All fees</Link>
      </p>
      <h1>Day's collection</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <Field
            label="Day"
            type="date"
            value={data.day}
            max={data.today}
            onChange={(event) => event.target.value && setDay(event.target.value)}
          />
          <div className="table">
            <table>
              <thead>
                <tr>
                  <th scope="col">Method</th>
                  <th scope="col">Received</th>
                  <th scope="col">Reversed</th>
                  <th scope="col">Total</th>
                </tr>
              </thead>
              <tbody>
                {data.totals.map((item) => (
                  <tr key={item.method}>
                    <th scope="row">{METHOD_NAMES[item.method]}</th>
                    <td>{formatMoney(item.received)}</td>
                    <td>{formatMoney(item.reversed)}</td>
                    <td>{formatMoney(item.net)}</td>
                  </tr>
                ))}
                <tr>
                  <th scope="row">
                    <strong>All</strong>
                  </th>
                  <td />
                  <td />
                  <td>
                    <strong>{formatMoney(data.net)}</strong>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p className="muted">
            A reversal counts on the day it is made. Cash in hand should match the cash total, if reversed cash was
            handed back.
          </p>
          <ExportButton path={`/fees/collection/export?day=${data.day}`} fileName={`collection-${data.day}.csv`} />
          <section>
            <h2>Entries on {formatDate(data.day)}</h2>
            {data.entries.length === 0 && <p>No payments on this day.</p>}
            <ul className="list">
              {data.entries.map((entry) => (
                <li key={entry.id}>
                  <div>
                    <Link to={`/fees/students/${entry.student_id}`}>{entry.full_name}</Link>
                    <span className="muted">{entry.admission_number}</span>
                  </div>
                  <div className="entry">
                    <PaymentTitle entry={entry} />
                    {entry.reason && <span>Reason: {entry.reason}</span>}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </>
  );
}

function OutstandingList() {
  const { data, error } = useLoad<Outstanding>("/fees/outstanding");
  return (
    <>
      <p>
        <Link to="/fees">All fees</Link>
      </p>
      <h1>Outstanding</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <p>
            Left to pay: <strong>{formatMoney(data.balance)}</strong>. Past the due date:{" "}
            <strong>{formatMoney(data.overdue)}</strong>.
          </p>
          {data.classes.length === 0 ? (
            <p>Nobody has fees left to pay.</p>
          ) : (
            <ExportButton path="/fees/outstanding/export" fileName="outstanding.csv" />
          )}
          {data.classes.map((group) => (
            <section key={group.class_name ?? ""}>
              <h2>{group.class_name ?? "No class this year"}</h2>
              <p>
                Left to pay: <strong>{formatMoney(group.balance)}</strong>. Past the due date:{" "}
                <strong>{formatMoney(group.overdue)}</strong>.
              </p>
              <ul className="list">
                {group.students.map((student) => (
                  <li key={student.student_id}>
                    <div>
                      <Link to={`/fees/students/${student.student_id}`}>{student.full_name}</Link>
                      <span className="muted">
                        {student.admission_number}
                        {student.section && `, section ${student.section}`}
                      </span>
                    </div>
                    <dl className="sums">
                      <dt>Left to pay</dt>
                      <dd>{formatMoney(student.balance)}</dd>
                      {Number(student.overdue) > 0 && (
                        <>
                          <dt className="low-note">Past due date</dt>
                          <dd className="low-note">{formatMoney(student.overdue)}</dd>
                        </>
                      )}
                    </dl>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </>
      )}
    </>
  );
}

export function Fees({
  canManage,
  canCollect,
  canConcede,
}: {
  canManage: boolean;
  canCollect: boolean;
  canConcede: boolean;
}) {
  return (
    <Routes>
      <Route index element={<Overview />} />
      <Route path="collection" element={<Collection />} />
      <Route path="outstanding" element={<OutstandingList />} />
      <Route path="structures" element={<FeeStructures canManage={canManage} />} />
      <Route path="students/:id" element={<StudentFees canCollect={canCollect} canConcede={canConcede} />} />
    </Routes>
  );
}
