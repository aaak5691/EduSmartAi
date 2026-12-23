import { useState } from "react";
import { Link, Route, Routes, useNavigate } from "react-router-dom";
import { ApiError, request } from "../api";
import type { Academics, Holiday, TodayOverview } from "../api";
import { ActionForm, Alert, ConfirmButton, Field, formatDate, Select, useAction, useLoad } from "../ui";
import { DayPage, MonthPage } from "./SectionAttendance";
import { SectionOptions, useCurrentSections } from "./Students";

function Overview() {
  const { data, error } = useLoad<TodayOverview>("/attendance/today");
  const { sections, error: sectionsError } = useCurrentSections();
  const [sectionId, setSectionId] = useState("");
  const navigate = useNavigate();
  const chosen = sectionId || sections?.[0]?.id;

  return (
    <>
      <h1>Attendance</h1>
      {(error ?? sectionsError) && <Alert>{error ?? sectionsError}</Alert>}
      <div className="toolbar">
        <Link className="button" to="holidays">
          Holidays and limit
        </Link>
      </div>
      {data && (
        <section>
          <h2>Not marked today, {formatDate(data.day)}</h2>
          <p className="muted">
            Marked: {data.marked}. Not marked: {data.unmarked.length}. On holiday: {data.on_holiday}.
          </p>
          <ul className="list">
            {data.unmarked.map((section) => (
              <li key={section.id}>
                <div>
                  <Link to={`sections/${section.id}`}>{section.section}</Link>
                  <span className="muted">{section.teachers.join(", ") || "No teacher assigned"}</span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h2>Open a section</h2>
        {chosen ? (
          <>
            <Select label="Section" value={chosen} onChange={(event) => setSectionId(event.target.value)}>
              <SectionOptions sections={sections ?? []} />
            </Select>
            <div className="toolbar">
              <button onClick={() => navigate(`sections/${chosen}`)}>Daily attendance</button>
              <button onClick={() => navigate(`sections/${chosen}/month`)}>Monthly summary</button>
            </div>
          </>
        ) : (
          sections && (
            <p>
              Add sections under <Link to="/setup">Setup</Link> first.
            </p>
          )
        )}
      </section>
    </>
  );
}

function Holidays() {
  const holidays = useLoad<Holiday[]>("/attendance/holidays");
  const academics = useLoad<Academics>("/academics");
  const settings = useLoad<{ threshold: number }>("/attendance/settings");
  const [wholeSchool, setWholeSchool] = useState(true);
  const [classIds, setClassIds] = useState<string[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const problem = error ?? holidays.error ?? academics.error ?? settings.error;

  return (
    <>
      <p>
        <Link to="/attendance">Back</Link>
      </p>
      <h1>Holidays and limit</h1>
      {problem && <Alert>{problem}</Alert>}
      <section>
        <h2>Holidays</h2>
        <p className="muted">Attendance cannot be marked on a holiday, and marks already saved for it do not count.</p>
        <ul className="list">
          {holidays.data?.map((holiday) => (
            <li key={holiday.id}>
              <div>
                <strong>{holiday.name}</strong>
                <span>
                  {formatDate(holiday.starts_on)}
                  {holiday.ends_on !== holiday.starts_on && ` to ${formatDate(holiday.ends_on)}`}
                </span>
                <span className="muted">{holiday.whole_school ? "Whole school" : holiday.classes.join(", ")}</span>
              </div>
              <div className="actions">
                <ConfirmButton
                  name="Delete"
                  confirm={`Delete ${holiday.name}`}
                  busy={busy}
                  onConfirm={() =>
                    void run(async () => {
                      await request("DELETE", `/attendance/holidays/${holiday.id}`);
                      await holidays.reload();
                    })
                  }
                />
              </div>
            </li>
          ))}
        </ul>
        <ActionForm
          submit="Add holiday"
          onSubmit={async (values, form) => {
            if (!wholeSchool && classIds.length === 0) throw new ApiError(0, "Choose at least one class.");
            await request("POST", "/attendance/holidays", {
              name: values.name,
              starts_on: values.starts_on,
              ends_on: values.ends_on || values.starts_on,
              class_ids: wholeSchool ? [] : classIds,
            });
            form.reset();
            setWholeSchool(true);
            setClassIds([]);
            await holidays.reload();
          }}
        >
          <Field label="Name" name="name" placeholder="Diwali" required maxLength={100} />
          <div className="row">
            <Field label="First day" name="starts_on" type="date" required />
            <Field label="Last day" name="ends_on" type="date" hint="Leave empty for one day" />
          </div>
          <label className="check">
            <input type="checkbox" checked={wholeSchool} onChange={(event) => setWholeSchool(event.target.checked)} />
            Whole school
          </label>
          {!wholeSchool && (
            <fieldset>
              <legend>Classes</legend>
              {academics.data?.classes.map((item) => (
                <label className="check" key={item.id}>
                  <input
                    type="checkbox"
                    checked={classIds.includes(item.id)}
                    onChange={(event) =>
                      setClassIds(
                        event.target.checked ? [...classIds, item.id] : classIds.filter((id) => id !== item.id),
                      )
                    }
                  />
                  {item.name}
                </label>
              ))}
            </fieldset>
          )}
        </ActionForm>
      </section>
      <section>
        <h2>Attendance limit</h2>
        {notice && <Alert kind="success">{notice}</Alert>}
        {settings.data && (
          <ActionForm
            submit="Save limit"
            onSubmit={async (values) => {
              setNotice(null);
              await request("PUT", "/attendance/settings", { threshold: Number(values.threshold) });
              setNotice("Limit saved.");
            }}
          >
            <Field
              label="Highlight students below this percentage"
              name="threshold"
              type="number"
              min={0}
              max={100}
              step={1}
              required
              defaultValue={settings.data.threshold}
            />
          </ActionForm>
        )}
      </section>
    </>
  );
}

export function Attendance() {
  return (
    <Routes>
      <Route index element={<Overview />} />
      <Route path="holidays" element={<Holidays />} />
      <Route path="sections/:id" element={<DayPage back="/attendance" />} />
      <Route path="sections/:id/month" element={<MonthPage back="/attendance" />} />
    </Routes>
  );
}
