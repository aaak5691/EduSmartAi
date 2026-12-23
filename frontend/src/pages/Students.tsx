import { useState } from "react";
import { Link, Route, Routes, useNavigate } from "react-router-dom";
import { ApiError, request } from "../api";
import type { Academics, Guardian, Section, StudentPage } from "../api";
import { ActionForm, Alert, Field, Select, useAction, useLoad } from "../ui";
import { ImportStudents } from "./ImportStudents";
import { MoveUp } from "./MoveUp";
import { StudentRecord } from "./StudentRecord";

const PAGE_SIZE = 50;

export function useCurrentSections() {
  const academics = useLoad<Academics>("/academics");
  const year = academics.data?.years.find((item) => item.is_current);
  const sections = useLoad<Section[]>(year ? `/academics/years/${year.id}/sections` : null);
  return {
    academics: academics.data,
    year,
    sections: academics.data && !year ? [] : sections.data,
    error: academics.error ?? sections.error,
  };
}

export function SectionOptions({ sections }: { sections: Section[] }) {
  return sections.map((section) => (
    <option key={section.id} value={section.id}>
      {section.class_name} {section.name}
    </option>
  ));
}

export function GuardianFields({ prefix = "", guardian }: { prefix?: string; guardian?: Guardian }) {
  return (
    <>
      <div className="row">
        <Field
          label="Guardian's name"
          name={`${prefix}full_name`}
          required
          maxLength={200}
          defaultValue={guardian?.full_name}
        />
        <Field
          label="Relationship"
          name={`${prefix}relationship`}
          placeholder="Mother"
          required
          maxLength={100}
          defaultValue={guardian?.relationship}
        />
      </div>
      <div className="row">
        <Field label="Phone" name={`${prefix}phone`} type="tel" defaultValue={guardian?.phone ?? ""} />
        <Field
          label="Email"
          name={`${prefix}email`}
          type="email"
          hint="Needed for parent access"
          defaultValue={guardian?.email ?? ""}
        />
      </div>
    </>
  );
}

export function StudentFields({
  student,
}: {
  student?: { full_name: string; admission_number: string; date_of_birth: string };
}) {
  return (
    <>
      <Field label="Student's name" name="full_name" required maxLength={200} defaultValue={student?.full_name} />
      <div className="row">
        <Field
          label="Admission number"
          name="admission_number"
          required
          maxLength={100}
          defaultValue={student?.admission_number}
        />
        <Field
          label="Date of birth"
          name="date_of_birth"
          type="date"
          required
          defaultValue={student?.date_of_birth}
        />
      </div>
    </>
  );
}

function StudentList({ canEdit }: { canEdit: boolean }) {
  const [search, setSearch] = useState("");
  const [sectionId, setSectionId] = useState("");
  const [offset, setOffset] = useState(0);
  const { sections, error: setupError } = useCurrentSections();
  const query = new URLSearchParams({ search, offset: String(offset), limit: String(PAGE_SIZE) });
  if (sectionId) query.set("section_id", sectionId);
  const { data, error } = useLoad<StudentPage>(`/students?${query}`);

  return (
    <>
      <h1>Students</h1>
      {canEdit && sections?.length === 0 && (
        <Alert kind="success">
          Before you add students, add a year, classes and sections under <Link to="/setup">Setup</Link>.
        </Alert>
      )}
      {canEdit && (
        <div className="toolbar">
          <Link className="button" to="new">
            Add a student
          </Link>
          <Link className="button" to="import">
            Import from a file
          </Link>
          <Link className="button" to="move-up">
            Move to next year
          </Link>
        </div>
      )}
      <div className="row">
        <Field
          label="Search"
          type="search"
          placeholder="Name or admission number"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
        <Select
          label="Section"
          value={sectionId}
          onChange={(event) => {
            setSectionId(event.target.value);
            setOffset(0);
          }}
        >
          <option value="">All students</option>
          <SectionOptions sections={sections ?? []} />
        </Select>
      </div>
      {(error ?? setupError) && <Alert>{error ?? setupError}</Alert>}
      {data && <p className="muted">{data.total === 0 ? "No students found." : `Students: ${data.total}`}</p>}
      <ul className="list">
        {data?.students.map((student) => (
          <li key={student.id}>
            <div>
              <Link to={student.id}>{student.full_name}</Link>
              <span className="muted">{student.admission_number}</span>
            </div>
            <span className="muted">
              {student.class_name ? `${student.class_name} ${student.section_name}` : "No class this year"}
            </span>
          </li>
        ))}
      </ul>
      {data && data.total > PAGE_SIZE && (
        <div className="toolbar">
          <button className="secondary" disabled={offset === 0} onClick={() => setOffset(offset - PAGE_SIZE)}>
            Previous
          </button>
          <button
            className="secondary"
            disabled={offset + PAGE_SIZE >= data.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Next
          </button>
        </div>
      )}
    </>
  );
}

function guardianFrom(values: Record<string, string>, prefix: string) {
  return Object.fromEntries(
    ["full_name", "relationship", "phone", "email"].map((field) => [field, values[prefix + field]]),
  );
}

function AddStudent() {
  const navigate = useNavigate();
  const { sections, error } = useCurrentSections();
  const [secondGuardian, setSecondGuardian] = useState(false);
  const [duplicate, setDuplicate] = useState<string | null>(null);
  const { error: saveError, run } = useAction();

  return (
    <>
      <p>
        <Link to="/students">All students</Link>
      </p>
      <h1>Add a student</h1>
      {(error ?? saveError) && <Alert>{error ?? saveError}</Alert>}
      {sections?.length === 0 && (
        <p>
          Add a section under <Link to="/setup">Setup</Link> first.
        </p>
      )}
      {sections && sections.length > 0 && (
        // Any change to the form asks for the duplicate check again.
        <div onChange={() => setDuplicate(null)}>
          <ActionForm
            submit={duplicate ? "Add anyway" : "Add student"}
            onSubmit={(values) =>
              run(async () => {
                const prefixes = secondGuardian ? ["g1_", "g2_"] : ["g1_"];
                try {
                  const { id } = await request<{ id: string }>("POST", "/students", {
                    full_name: values.full_name,
                    admission_number: values.admission_number,
                    date_of_birth: values.date_of_birth,
                    section_id: values.section_id,
                    guardians: prefixes.map((prefix) => guardianFrom(values, prefix)),
                    allow_duplicate: duplicate !== null,
                  });
                  navigate(`/students/${id}`);
                } catch (caught) {
                  if (!(caught instanceof ApiError && caught.code === "possible_duplicate")) throw caught;
                  setDuplicate(caught.message);
                }
              })
            }
          >
            <StudentFields />
            <Select label="Section" name="section_id">
              <SectionOptions sections={sections} />
            </Select>
            <fieldset>
              <legend>Guardian</legend>
              <GuardianFields prefix="g1_" />
            </fieldset>
            {secondGuardian ? (
              <fieldset>
                <legend>Second guardian</legend>
                <GuardianFields prefix="g2_" />
              </fieldset>
            ) : (
              <p>
                <button type="button" className="secondary" onClick={() => setSecondGuardian(true)}>
                  Add a second guardian
                </button>
              </p>
            )}
            {duplicate && <Alert>{duplicate} Check that this is a different student.</Alert>}
          </ActionForm>
        </div>
      )}
    </>
  );
}

export function Students({ canEdit }: { canEdit: boolean }) {
  return (
    <Routes>
      <Route index element={<StudentList canEdit={canEdit} />} />
      {canEdit && (
        <>
          <Route path="new" element={<AddStudent />} />
          <Route path="import" element={<ImportStudents />} />
          <Route path="move-up" element={<MoveUp />} />
        </>
      )}
      <Route path=":id" element={<StudentRecord canEdit={canEdit} />} />
    </Routes>
  );
}
