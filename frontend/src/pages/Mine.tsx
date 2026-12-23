import { Link, Route, Routes, useParams } from "react-router-dom";
import type { AssignedSection, Child } from "../api";
import { Alert, useLoad } from "../ui";
import { ChildAttendance } from "./ChildAttendance";
import { ChildFees } from "./FeeAccount";
import { DayPage, MonthPage } from "./SectionAttendance";

function ClassList() {
  const { data, error } = useLoad<AssignedSection[]>("/my/sections");
  return (
    <>
      <h1>My classes</h1>
      {error && <Alert>{error}</Alert>}
      {data?.length === 0 && <p>You have no classes this year yet. Your school admin assigns them.</p>}
      <ul className="list">
        {data?.map((section) => (
          <li key={section.id}>
            <div>
              <Link to={section.id}>
                {section.class_name} {section.section_name}
              </Link>
              <span className="muted">
                {section.subjects.join(", ")}. Students: {section.student_count}
              </span>
            </div>
            <Link className="button" to={`${section.id}/attendance`}>
              Take attendance
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function ClassStudents() {
  const { id } = useParams();
  const sections = useLoad<AssignedSection[]>("/my/sections");
  const { data, error } = useLoad<{ id: string; admission_number: string; full_name: string }[]>(
    `/my/sections/${id}/students`,
  );
  const section = sections.data?.find((item) => item.id === id);
  return (
    <>
      <p>
        <Link to="/my-classes">All my classes</Link>
      </p>
      <h1>{section ? `${section.class_name} ${section.section_name}` : "Class"}</h1>
      <div className="toolbar">
        <Link className="button" to="attendance">
          Take attendance
        </Link>
        <Link className="button" to="month">
          Monthly summary
        </Link>
      </div>
      {error && <Alert>{error}</Alert>}
      {data?.length === 0 && <p>No students in this section yet.</p>}
      <ul className="list">
        {data?.map((student) => (
          <li key={student.id}>
            <div>
              <strong>{student.full_name}</strong>
              <span className="muted">{student.admission_number}</span>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

export function MyClasses() {
  return (
    <Routes>
      <Route index element={<ClassList />} />
      <Route path=":id" element={<ClassStudents />} />
      <Route path=":id/attendance" element={<DayPage back="/my-classes" />} />
      <Route path=":id/month" element={<MonthPage back="/my-classes" />} />
    </Routes>
  );
}

function ChildList() {
  const { data, error } = useLoad<Child[]>("/my/children");
  return (
    <>
      <h1>My children</h1>
      {error && <Alert>{error}</Alert>}
      {data?.length === 0 && <p>No children are linked to your account. Ask the school to add you as a guardian.</p>}
      <ul className="list">
        {data?.map((child) => (
          <li key={child.id}>
            <div>
              <strong>{child.full_name}</strong>
              <span>
                {child.class_name ? `${child.class_name} ${child.section_name}, ${child.year}` : "No class this year"}
              </span>
              <span className="muted">Admission number {child.admission_number}</span>
            </div>
            <div className="actions">
              <Link className="button" to={child.id} aria-label={`Attendance of ${child.full_name}`}>
                Attendance
              </Link>
              <Link className="button" to={`${child.id}/fees`} aria-label={`Fees of ${child.full_name}`}>
                Fees
              </Link>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

export function MyChildren() {
  return (
    <Routes>
      <Route index element={<ChildList />} />
      <Route path=":id" element={<ChildAttendance />} />
      <Route path=":id/fees" element={<ChildFees />} />
    </Routes>
  );
}
