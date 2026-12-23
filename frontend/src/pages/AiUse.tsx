import { useState } from "react";
import { formatDollars } from "../api";
import type { AiUse } from "../api";
import { Alert, MonthPicker, useLoad } from "../ui";

export function AiUsePage() {
  const [month, setMonth] = useState<string | null>(null);
  const { data, error } = useLoad<AiUse>(month ? `/ai-usage?month=${month}` : "/ai-usage");
  const share = data && Number(data.monthly_limit) > 0 ? (Number(data.cost) / Number(data.monthly_limit)) * 100 : null;
  return (
    <>
      <h1>AI use</h1>
      <p className="muted">What your teachers' question papers cost. The platform sets the monthly limit.</p>
      {(month ?? data?.month) && <MonthPicker month={month ?? data!.month} onChange={setMonth} />}
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <section>
            <h2>
              {formatDollars(data.cost)} of {formatDollars(data.monthly_limit)}
            </h2>
            {share !== null && (
              <>
                <progress max={100} value={Math.min(share, 100)} aria-label="Share of the monthly limit" />
                <p>
                  {share >= 100
                    ? "The limit is reached. New requests are refused until next month."
                    : `${Math.floor(share)}% of the monthly limit is used.`}
                </p>
              </>
            )}
            {share === null && <p>AI is turned off for your school.</p>}
          </section>
          <h2 className="after">By teacher</h2>
          {data.teachers.length === 0 && <p>No AI use in this month.</p>}
          {data.teachers.length > 0 && (
            <div className="table">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Teacher</th>
                    <th scope="col">Papers</th>
                    <th scope="col">Questions replaced</th>
                    <th scope="col">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {data.teachers.map((teacher, index) => (
                    <tr key={index}>
                      <th scope="row">{teacher.name}</th>
                      <td>{teacher.papers}</td>
                      <td>{teacher.replaced_questions}</td>
                      <td>{formatDollars(teacher.cost)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </>
  );
}
