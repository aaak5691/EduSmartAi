import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { GuideProgress } from "../api";
import { Alert, useLoad } from "../ui";

interface Step {
  key: keyof GuideProgress;
  title: string;
  text: ReactNode;
}

const FIRST: Step[] = [
  {
    key: "year",
    title: "Add the school year",
    text: (
      <>
        Under <Link to="/setup">Setup</Link>, add this year with its first and last day. The first year you add becomes
        the current one. Everything after this belongs to the current year.
      </>
    ),
  },
  {
    key: "classes",
    title: "Add classes, sections and subjects",
    text: (
      <>
        Also under <Link to="/setup">Setup</Link>. Add your classes, such as Class 5, and your subjects. Then add the
        sections of each class. A class with only one group of students still needs a section, for example A.
      </>
    ),
  },
  {
    key: "staff",
    title: "Invite your staff and choose their roles",
    text: (
      <>
        <p>
          Under <Link to="/staff">Staff</Link>. Each person gets an email with a link that works for 7 days. Choose the
          role by what they do:
        </p>
        <ul>
          <li>
            <strong>Teacher:</strong> marks attendance and writes question papers, only for the classes you assign.
          </li>
          <li>
            <strong>Accountant:</strong> sets fees and records payments. Sees students, but cannot change them.
          </li>
          <li>
            <strong>School admin:</strong> can do and see everything in the school. Give it to as few people as you can,
            but to at least two, so that one lost phone does not lock the school out.
          </li>
        </ul>
      </>
    ),
  },
  {
    key: "teachers",
    title: "Assign teachers to sections",
    text: (
      <>
        Under <Link to="/setup">Setup</Link>, open the teachers of each section and assign at least one. A teacher sees
        nothing until this is done.
      </>
    ),
  },
  {
    key: "students",
    title: "Add your students",
    text: (
      <>
        <p>
          For many students, use <Link to="/students/import">Import from a file</Link>:
        </p>
        <ol>
          <li>Download the template and open it in Excel or Google Sheets.</li>
          <li>Fill in one row per student. Write the class and section exactly as under Setup.</li>
          <li>Save it as CSV. In Excel, choose CSV UTF-8 (Comma delimited).</li>
          <li>Choose the file. Every row is checked, and nothing is saved while there are errors.</li>
        </ol>
        <p>
          For a few, use <Link to="/students/new">Add a student</Link>.
        </p>
      </>
    ),
  },
  {
    key: "attendance",
    title: "Mark the first attendance",
    text: (
      <>
        <p>
          Ask one teacher to sign in on their phone, open My classes and choose Mark attendance. Every student starts as
          present, so they only tap those who are absent or late, then save.
        </p>
        <p>
          <Link to="/attendance">Attendance</Link> shows you which sections are not marked yet today. Add your holidays
          there too, so that nobody is asked to mark them.
        </p>
      </>
    ),
  },
];

const THEN: Step[] = [
  {
    key: "parents",
    title: "Invite parents",
    text: (
      <>
        Open a student under <Link to="/students">Students</Link> and choose Invite as parent next to a guardian with an
        email. Parents see only their own children. When a child is marked absent, their parents are told 15 minutes
        after the attendance is saved.
      </>
    ),
  },
  {
    key: "fees",
    title: "Set up fees",
    text: (
      <>
        Under <Link to="/fees">Fees</Link>, add the fees of each class with their due dates, then create the dues.
        Parents get a reminder before a fee is due and one after.
      </>
    ),
  },
  {
    key: "notices",
    title: "Post your first notice",
    text: (
      <>
        <Link to="/notices">Notices</Link> go to the whole school, a class or a section, in the app and by email. A
        notice cannot be taken back, so try it with one section first.
      </>
    ),
  },
];

function Steps({ steps, progress, start }: { steps: Step[]; progress: GuideProgress; start: number }) {
  return (
    <ol className="steps" start={start}>
      {steps.map((step) => (
        <li key={step.key}>
          <h3>
            {step.title}
            {progress[step.key] && <span className="done">Done</span>}
          </h3>
          <div>{step.text}</div>
        </li>
      ))}
    </ol>
  );
}

export function Guide() {
  const { data, error } = useLoad<GuideProgress>("/guide");
  const left = data ? FIRST.filter((step) => !data[step.key]).length : 0;
  return (
    <>
      <h1>Setup guide</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <p role="status">
            {left === 0
              ? "Your school is ready. This guide stays here if you need it again."
              : `${FIRST.length - left} of ${FIRST.length} steps done. Follow them in this order, because each needs the one before.`}
          </p>
          <Steps steps={FIRST} progress={data} start={1} />
          <h2 className="after">When attendance is running</h2>
          <Steps steps={THEN} progress={data} start={FIRST.length + 1} />
          <h2 className="after">Good to know</h2>
          <ul>
            <li>
              Admins need a code from an authenticator app each time they sign in. Keep the recovery codes on paper, away
              from the phone.
            </li>
            <li>
              After 5 wrong passwords an account is locked for 15 minutes. Anyone can choose Forgot password on the sign-in
              page.
            </li>
            <li>
              When someone leaves, remove them under <Link to="/staff">Staff</Link>. They lose access at once.
            </li>
            <li>
              The <Link to="/activity">Activity log</Link> shows who changed what.
            </li>
            <li>
              You can download everything your school has at any time, at the end of <Link to="/setup">Setup</Link>.
            </li>
          </ul>
        </>
      )}
    </>
  );
}
