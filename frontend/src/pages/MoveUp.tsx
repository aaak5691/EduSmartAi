import { useState } from "react";
import { Link } from "react-router-dom";
import { request } from "../api";
import type { Academics, Section, StudentPage, Year } from "../api";
import { Alert, Select, useAction, useLoad } from "../ui";
import { SectionOptions } from "./Students";

function YearAndSection({
  label,
  years,
  yearId,
  sectionId,
  onChange,
}: {
  label: string;
  years: Year[];
  yearId: string;
  sectionId: string;
  onChange: (yearId: string, sectionId: string) => void;
}) {
  const { data, error } = useLoad<Section[]>(yearId ? `/academics/years/${yearId}/sections` : null);
  return (
    <fieldset>
      <legend>{label}</legend>
      {error && <Alert>{error}</Alert>}
      <div className="row">
        <Select label={`${label} year`} value={yearId} onChange={(event) => onChange(event.target.value, "")}>
          <option value="">Choose</option>
          {years.map((year) => (
            <option key={year.id} value={year.id}>
              {year.name}
            </option>
          ))}
        </Select>
        <Select label={`${label} section`} value={sectionId} onChange={(event) => onChange(yearId, event.target.value)}>
          <option value="">Choose</option>
          <SectionOptions sections={data ?? []} />
        </Select>
      </div>
    </fieldset>
  );
}

export function MoveUp() {
  const { data: academics, error: loadError } = useLoad<Academics>("/academics");
  const [from, setFrom] = useState<{ year: string; section: string } | null>(null);
  const [to, setTo] = useState({ year: "", section: "" });
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  const years = academics?.years ?? [];
  const source = from ?? { year: years.find((year) => year.is_current)?.id ?? "", section: "" };
  const startsOn = years.find((year) => year.id === source.year)?.starts_on;
  const laterYears = years.filter((year) => startsOn && year.starts_on > startsOn);
  const list = useLoad<StudentPage>(source.section ? `/students?limit=500&section_id=${source.section}` : null);
  const students = list.data?.students ?? [];
  const chosen = students.filter((student) => !left.has(student.id)).map((student) => student.id);
  const problem = error ?? loadError ?? list.error;

  return (
    <>
      <p>
        <Link to="/students">All students</Link>
      </p>
      <h1>Move students to next year</h1>
      <p>This adds a place in the new year. Records of the earlier year stay as they are.</p>
      {problem && <Alert>{problem}</Alert>}
      {notice && <Alert kind="success">{notice}</Alert>}
      {academics && laterYears.length === 0 && (
        <p>
          Add the next year under <Link to="/setup">Setup</Link> first.
        </p>
      )}
      <YearAndSection
        label="From"
        years={years}
        yearId={source.year}
        sectionId={source.section}
        onChange={(year, section) => {
          setFrom({ year, section });
          setLeft(new Set());
          setNotice(null);
          if (year !== source.year) setTo({ year: "", section: "" });
        }}
      />
      <YearAndSection
        label="To"
        years={laterYears}
        yearId={to.year}
        sectionId={to.section}
        onChange={(year, section) => setTo({ year, section })}
      />
      {list.data && students.length === 0 && <p>No students in this section.</p>}
      {students.length > 0 && (
        <>
          <p className="muted">Untick anyone who should not move to this section.</p>
          <ul className="list">
            {students.map((student) => (
              <li key={student.id}>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={!left.has(student.id)}
                    onChange={(event) => {
                      const next = new Set(left);
                      if (event.target.checked) next.delete(student.id);
                      else next.add(student.id);
                      setLeft(next);
                    }}
                  />
                  {student.full_name}, {student.admission_number}
                </label>
              </li>
            ))}
          </ul>
          <button
            disabled={busy || !to.section || chosen.length === 0}
            onClick={() =>
              void run(async () => {
                setNotice(null);
                const result = await request<{ moved: number; already_enrolled: number }>("POST", "/promotions", {
                  from_section_id: source.section,
                  to_section_id: to.section,
                  student_ids: chosen,
                });
                setNotice(
                  `Students moved: ${result.moved}.` +
                    (result.already_enrolled
                      ? ` Already in a section that year and left there: ${result.already_enrolled}.`
                      : ""),
                );
              })
            }
          >
            Move students: {chosen.length}
          </button>
        </>
      )}
    </>
  );
}
