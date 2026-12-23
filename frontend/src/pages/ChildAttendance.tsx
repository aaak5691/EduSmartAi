import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import type { ChildMonth } from "../api";
import { Alert, formatDate, MonthPicker, useLoad } from "../ui";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SHORT = { present: "Present", absent: "Absent", late: "Late", holiday: "Holiday" };

/** Weeks from Monday to Sunday, with null outside the month. */
function weeksOf(month: string): (string | null)[][] {
  const [year, number] = month.split("-").map(Number);
  const blanks = (new Date(year, number - 1, 1).getDay() + 6) % 7;
  const length = new Date(year, number, 0).getDate();
  const cells = Array.from({ length: Math.ceil((blanks + length) / 7) * 7 }, (_, index) => {
    const day = index - blanks + 1;
    return day >= 1 && day <= length ? `${month}-${String(day).padStart(2, "0")}` : null;
  });
  return Array.from({ length: cells.length / 7 }, (_, week) => cells.slice(week * 7, week * 7 + 7));
}

export function ChildAttendance() {
  const { id } = useParams();
  const [month, setMonth] = useState<string | null>(null);
  const path = `/my/children/${id}/attendance`;
  const { data, error } = useLoad<ChildMonth>(month ? `${path}?month=${month}` : path);
  const shown = month ?? data?.month;
  const days = new Map(data?.days.map((day) => [day.day, day]));
  // One line per holiday, however many days it lasts.
  const holidays = new Map<string, string>();
  for (const day of data?.days ?? []) if (day.holiday && !holidays.has(day.holiday)) holidays.set(day.holiday, day.day);

  return (
    <>
      <p>
        <Link to="/my-children">All my children</Link>
      </p>
      <h1>{data ? `Attendance of ${data.full_name}` : "Attendance"}</h1>
      {error && <Alert>{error}</Alert>}
      {shown && <MonthPicker month={shown} onChange={setMonth} />}
      {data && (
        <>
          <div className="table">
            <table className="calendar">
              <thead>
                <tr>
                  {WEEKDAYS.map((name) => (
                    <th key={name} scope="col">
                      {name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {weeksOf(data.month).map((week, index) => (
                  <tr key={index}>
                    {week.map((date, weekday) => {
                      const day = date ? days.get(date) : undefined;
                      return (
                        <td key={weekday} className={day?.status}>
                          {date && Number(date.slice(-2))}
                          {day && <small>{SHORT[day.status]}</small>}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            Present {data.present}, absent {data.absent}, late {data.late}.
            {data.percentage !== null && ` Attended ${data.percentage}%, with late days counted as attended.`}
          </p>
          {data.days.length === 0 && <p className="muted">Nothing is marked for this month.</p>}
          {[...holidays].map(([name, first]) => (
            <p key={name} className="muted">
              Holiday from {formatDate(first)}: {name}
            </p>
          ))}
        </>
      )}
    </>
  );
}
