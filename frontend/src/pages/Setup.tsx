import { useState } from "react";
import { download, request } from "../api";
import type { Academics, Named, Section, Staff, Year } from "../api";
import { ActionForm, Alert, ConfirmButton, Field, FormPanel, formatDate, Select, useAction, useLoad } from "../ui";

type Reload = () => Promise<unknown>;

function YearFields({ year }: { year?: Year }) {
  return (
    <>
      <Field label="Name" name="name" placeholder="2026-27" required maxLength={100} defaultValue={year?.name} />
      <div className="row">
        <Field label="First day" name="starts_on" type="date" required defaultValue={year?.starts_on} />
        <Field label="Last day" name="ends_on" type="date" required defaultValue={year?.ends_on} />
      </div>
    </>
  );
}

function Years({ years, reload }: { years: Year[]; reload: Reload }) {
  const { busy, error, run } = useAction();
  return (
    <section>
      <h2>Academic years</h2>
      {error && <Alert>{error}</Alert>}
      <ul className="list">
        {years.map((year) => (
          <li key={year.id}>
            <div>
              <strong>{year.name}</strong>
              <span className="muted">
                {formatDate(year.starts_on)} to {formatDate(year.ends_on)}
              </span>
            </div>
            {year.is_current ? (
              <span className="muted">Current year</span>
            ) : (
              <div className="actions">
                <ConfirmButton
                  name="Make current"
                  confirm={`Make ${year.name} the current year`}
                  busy={busy}
                  onConfirm={() =>
                    void run(async () => {
                      await request("POST", `/academics/years/${year.id}/make-current`);
                      await reload();
                    })
                  }
                />
              </div>
            )}
            <FormPanel
              title={`Edit ${year.name}`}
              submit="Save year"
              onSubmit={async (values) => {
                await request("PUT", `/academics/years/${year.id}`, values);
                await reload();
              }}
            >
              <YearFields year={year} />
            </FormPanel>
          </li>
        ))}
      </ul>
      <FormPanel
        title="Add a year"
        submit="Add year"
        onSubmit={async ({ copy_sections_from, ...values }) => {
          await request("POST", "/academics/years", { ...values, copy_sections_from: copy_sections_from || null });
          await reload();
        }}
      >
        <YearFields />
        {years.length > 0 && (
          <Select label="Copy sections from" name="copy_sections_from">
            {years.map((year) => (
              <option key={year.id} value={year.id}>
                {year.name}
              </option>
            ))}
            <option value="">Do not copy</option>
          </Select>
        )}
      </FormPanel>
    </section>
  );
}

function RenameAndDelete({ item, path, reload }: { item: Named; path: string; reload: Reload }) {
  const { busy, error, run } = useAction();
  return (
    <>
      <div className="actions">
        <ConfirmButton
          name="Delete"
          confirm={`Delete ${item.name}`}
          busy={busy}
          onConfirm={() =>
            void run(async () => {
              await request("DELETE", path);
              await reload();
            })
          }
        />
      </div>
      {error && <Alert>{error}</Alert>}
      <FormPanel
        title={`Rename ${item.name}`}
        submit="Save name"
        onSubmit={async (values) => {
          await request("PATCH", path, values);
          await reload();
        }}
      >
        <Field label="Name" name="name" required maxLength={100} defaultValue={item.name} />
      </FormPanel>
    </>
  );
}

function NamedList({
  title,
  kind,
  example,
  items,
  reload,
}: {
  title: string;
  kind: "classes" | "subjects";
  example: string;
  items: Named[];
  reload: Reload;
}) {
  return (
    <section>
      <h2>{title}</h2>
      <ul className="list">
        {items.map((item) => (
          <li key={item.id}>
            <div>
              <strong>{item.name}</strong>
            </div>
            <RenameAndDelete item={item} path={`/academics/${kind}/${item.id}`} reload={reload} />
          </li>
        ))}
      </ul>
      <ActionForm
        submit={kind === "classes" ? "Add class" : "Add subject"}
        onSubmit={async (values, form) => {
          await request("POST", `/academics/${kind}`, values);
          form.reset();
          await reload();
        }}
      >
        <Field
          label={kind === "classes" ? "New class" : "New subject"}
          name="name"
          placeholder={example}
          required
          maxLength={100}
        />
      </ActionForm>
    </section>
  );
}

function SectionItem({
  section,
  subjects,
  teachers,
  reload,
}: {
  section: Section;
  subjects: Named[];
  teachers: Staff[];
  reload: Reload;
}) {
  const { busy, error, run } = useAction();
  const name = `${section.class_name} ${section.name}`;
  return (
    <li>
      <div>
        <strong>{name}</strong>
        <span className="muted">Students: {section.student_count}</span>
      </div>
      <RenameAndDelete item={section} path={`/academics/sections/${section.id}`} reload={reload} />
      <details>
        <summary>
          Teachers of {name}: {section.assignments.length}
        </summary>
        {error && <Alert>{error}</Alert>}
        <ul className="list">
          {section.assignments.map((assignment) => (
            <li key={assignment.id}>
              <div>
                <strong>{assignment.subject}</strong>
                <span className="muted">{assignment.teacher}</span>
              </div>
              <div className="actions">
                <ConfirmButton
                  name="Take off"
                  confirm={`Take ${assignment.teacher} off`}
                  busy={busy}
                  onConfirm={() =>
                    void run(async () => {
                      await request("DELETE", `/academics/assignments/${assignment.id}`);
                      await reload();
                    })
                  }
                />
              </div>
            </li>
          ))}
        </ul>
        {subjects.length === 0 || teachers.length === 0 ? (
          <p className="muted">Add a subject here and invite a teacher under Staff first.</p>
        ) : (
          <ActionForm
            submit="Assign teacher"
            onSubmit={async (values) => {
              await request("POST", `/academics/sections/${section.id}/assignments`, values);
              await reload();
            }}
          >
            <div className="row">
              <Select label="Subject" name="subject_id">
                {subjects.map((subject) => (
                  <option key={subject.id} value={subject.id}>
                    {subject.name}
                  </option>
                ))}
              </Select>
              <Select label="Teacher" name="staff_id">
                {teachers.map((teacher) => (
                  <option key={teacher.id} value={teacher.id}>
                    {teacher.full_name}
                  </option>
                ))}
              </Select>
            </div>
          </ActionForm>
        )}
      </details>
    </li>
  );
}

function Sections({ academics }: { academics: Academics }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const yearId = chosen ?? academics.years.find((year) => year.is_current)?.id ?? null;
  const sections = useLoad<Section[]>(yearId && `/academics/years/${yearId}/sections`);
  const staff = useLoad<Staff[]>("/staff");
  const teachers = staff.data?.filter((member) => member.role === "teacher") ?? [];
  const error = sections.error ?? staff.error;

  return (
    <section>
      <h2>Sections and teachers</h2>
      {error && <Alert>{error}</Alert>}
      {!yearId || academics.classes.length === 0 ? (
        <p className="muted">Add an academic year and a class first.</p>
      ) : (
        <>
          <Select label="Year" value={yearId} onChange={(event) => setChosen(event.target.value)}>
            {academics.years.map((year) => (
              <option key={year.id} value={year.id}>
                {year.name}
              </option>
            ))}
          </Select>
          <ul className="list">
            {sections.data?.map((section) => (
              <SectionItem
                key={section.id}
                section={section}
                subjects={academics.subjects}
                teachers={teachers}
                reload={sections.reload}
              />
            ))}
          </ul>
          <ActionForm
            submit="Add section"
            onSubmit={async (values) => {
              await request("POST", "/academics/sections", { ...values, academic_year_id: yearId });
              await sections.reload();
            }}
          >
            <div className="row">
              <Select label="Class" name="class_id">
                {academics.classes.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
              <Field label="New section" name="name" placeholder="A" required maxLength={100} />
            </div>
          </ActionForm>
        </>
      )}
    </section>
  );
}

function Export() {
  const { busy, error, run } = useAction();
  return (
    <section>
      <h2>Download everything</h2>
      <p>
        One ZIP file with your school's records as CSV files, which open in any spreadsheet: students, guardians,
        attendance, fees, payments, notices with their attachments, staff and the activity log. Question papers stay
        with their teachers.
      </p>
      <p>It holds personal details of every child, so keep it somewhere safe. Each download is in the activity log.</p>
      {error && <Alert>{error}</Alert>}
      <button
        className="secondary"
        disabled={busy}
        onClick={() => void run(() => download("/export", `school-${new Date().toLocaleDateString("en-CA")}.zip`))}
      >
        {busy ? "Preparing the file" : "Download all data"}
      </button>
    </section>
  );
}

export function Setup() {
  const { data, error, reload } = useLoad<Academics>("/academics");
  return (
    <>
      <h1>Setup</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <Years years={data.years} reload={reload} />
          <NamedList title="Classes" kind="classes" example="Class 5" items={data.classes} reload={reload} />
          <NamedList title="Subjects" kind="subjects" example="Mathematics" items={data.subjects} reload={reload} />
          {/* The key loads the sections again after a class is renamed. */}
          <Sections key={JSON.stringify(data.classes)} academics={data} />
          <Export />
        </>
      )}
    </>
  );
}
