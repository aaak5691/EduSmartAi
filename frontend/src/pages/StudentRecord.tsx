import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError, request } from "../api";
import type { Guardian, Student } from "../api";
import { Alert, ConfirmButton, Field, FormPanel, formatDate, Select, useAction, useLoad } from "../ui";
import { GuardianFields, SectionOptions, StudentFields, useCurrentSections } from "./Students";

const ACCESS = { none: "No parent access", invited: "Invited", active: "Has parent access" };

/** Today by this device's clock, in the form date inputs use. */
function today() {
  return new Date().toLocaleDateString("en-CA");
}

type Change = (action: () => Promise<unknown>, done?: string) => void;

function GuardianItem({
  guardian,
  path,
  canEdit,
  busy,
  change,
  reload,
  invite,
}: {
  guardian: Guardian;
  path: string;
  canEdit: boolean;
  busy: boolean;
  change: Change;
  reload: () => Promise<unknown>;
  invite: () => void;
}) {
  return (
    <li>
      <div>
        <strong>
          {guardian.full_name}, {guardian.relationship}
        </strong>
        {guardian.phone && <span>{guardian.phone}</span>}
        {guardian.email && <span>{guardian.email}</span>}
        <span className="muted">{ACCESS[guardian.access]}</span>
      </div>
      {canEdit && (
        <>
          <div className="actions">
            {guardian.email && guardian.access !== "active" && (
              <button className="secondary" disabled={busy} onClick={invite}>
                {guardian.access === "invited" ? "Send a new link" : "Invite as parent"}
              </button>
            )}
            {guardian.access !== "none" && (
              <ConfirmButton
                name="Stop access"
                confirm={`Stop access for ${guardian.full_name}`}
                busy={busy}
                onConfirm={() => change(() => request("DELETE", `${path}/access`), "Parent access has stopped.")}
              />
            )}
            <ConfirmButton
              name="Remove"
              confirm={`Remove ${guardian.full_name}`}
              busy={busy}
              onConfirm={() => change(() => request("DELETE", path))}
            />
          </div>
          <FormPanel
            title={`Edit ${guardian.full_name}`}
            submit="Save guardian"
            onSubmit={async (values) => {
              await request("PUT", path, values);
              await reload();
            }}
          >
            <p className="muted">
              Contact details are shared with this guardian's other children. A new email stops the old parent access.
            </p>
            <GuardianFields guardian={guardian} />
          </FormPanel>
        </>
      )}
    </li>
  );
}

function SectionPanel({ path, reload }: { path: string; reload: () => Promise<unknown> }) {
  const { sections, error } = useCurrentSections();
  return (
    <>
      {error && <Alert>{error}</Alert>}
      {sections && sections.length > 0 && (
        <FormPanel
          title="Change section this year"
          submit="Save section"
          onSubmit={async (values) => {
            await request("PUT", `${path}/section`, values);
            await reload();
          }}
        >
          <Select label="Section" name="section_id">
            <SectionOptions sections={sections} />
          </Select>
        </FormPanel>
      )}
    </>
  );
}

export function StudentRecord({ canEdit }: { canEdit: boolean }) {
  const { id } = useParams();
  const path = `/students/${id}`;
  const { data: student, error: loadError, reload } = useLoad<Student>(path);
  const [notice, setNotice] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  const change: Change = (action, done) => {
    setNotice(null);
    void run(async () => {
      await action();
      await reload();
      setNotice(done ?? null);
    });
  };

  function invite(guardian: Guardian) {
    setNotice(null);
    void run(async () => {
      const result = await request<{ email_sent: boolean }>("POST", `${path}/guardians/${guardian.id}/invite`);
      const saved = (await reload())?.guardians.find((item) => item.id === guardian.id);
      if (!result.email_sent)
        throw new ApiError(0, "The invite email could not be sent. Send a new link in a few minutes.");
      setNotice(
        saved?.access === "active"
          ? `${guardian.email} already has an account and can see this child now.`
          : `Invite sent to ${guardian.email}.`,
      );
    });
  }

  return (
    <>
      <p>
        <Link to="/students">All students</Link>
      </p>
      {(error ?? loadError) && <Alert>{error ?? loadError}</Alert>}
      {notice && <Alert kind="success">{notice}</Alert>}
      {student && (
        <>
          <h1>{student.full_name}</h1>
          <p>
            Admission number {student.admission_number}. Born {formatDate(student.date_of_birth)}.{" "}
            <Link to={`/fees/students/${student.id}`}>Fees</Link>
          </p>
          {canEdit && (
            <FormPanel
              title="Edit details"
              submit="Save details"
              onSubmit={async (values) => {
                await request("PUT", path, values);
                await reload();
              }}
            >
              <StudentFields student={student} />
            </FormPanel>
          )}

          <section>
            <h2>Classes</h2>
            {student.enrolments.length === 0 && <p>Not in a class yet.</p>}
            <ul className="list">
              {student.enrolments.map((enrolment) => (
                <li key={enrolment.year}>
                  <div>
                    <strong>
                      {enrolment.class_name} {enrolment.section_name}
                    </strong>
                  </div>
                  <span className="muted">
                    {enrolment.year}
                    {enrolment.is_current && ", current year"}
                  </span>
                </li>
              ))}
            </ul>
            {canEdit && <SectionPanel path={path} reload={reload} />}
          </section>

          <section>
            <h2>Guardians</h2>
            <ul className="list">
              {student.guardians.map((guardian) => (
                <GuardianItem
                  key={guardian.id}
                  guardian={guardian}
                  path={`${path}/guardians/${guardian.id}`}
                  canEdit={canEdit}
                  busy={busy}
                  change={change}
                  reload={reload}
                  invite={() => invite(guardian)}
                />
              ))}
            </ul>
            {canEdit && (
              <FormPanel
                title="Add a guardian"
                submit="Add guardian"
                onSubmit={async (values) => {
                  await request("POST", `${path}/guardians`, values);
                  await reload();
                }}
              >
                <GuardianFields />
              </FormPanel>
            )}
          </section>

          <section>
            <h2>Consent</h2>
            <p className="muted">Entries are never edited. A withdrawal is added as a new entry.</p>
            {student.consents.length === 0 && <p>No consent recorded.</p>}
            <ul className="list">
              {student.consents.map((consent) => (
                <li key={consent.id}>
                  <div>
                    <strong>
                      {consent.purpose}, version {consent.version}: {consent.action}
                    </strong>
                    <span>
                      {consent.guardian_name}, {formatDate(consent.decided_on)}
                    </span>
                    <span className="muted">Recorded by {consent.recorded_by_email}</span>
                  </div>
                  {canEdit && consent.can_withdraw && (
                    <FormPanel
                      title="Record a withdrawal"
                      submit="Save withdrawal"
                      onSubmit={async (values) => {
                        await request("POST", `${path}/consents/${consent.id}/withdraw`, values);
                        await reload();
                      }}
                    >
                      <Field
                        label="Date withdrawn"
                        name="decided_on"
                        type="date"
                        required
                        min={consent.decided_on}
                        max={today()}
                        defaultValue={today()}
                      />
                    </FormPanel>
                  )}
                </li>
              ))}
            </ul>
            {canEdit && (
              <FormPanel
                title="Record consent"
                submit="Save consent"
                onSubmit={async (values) => {
                  await request("POST", `${path}/consents`, values);
                  await reload();
                }}
              >
                <Select label="Guardian" name="guardian_id">
                  {student.guardians.map((guardian) => (
                    <option key={guardian.id} value={guardian.id}>
                      {guardian.full_name}
                    </option>
                  ))}
                </Select>
                <div className="row">
                  <Field label="Purpose" name="purpose" placeholder="Class photos" required maxLength={100} />
                  <Field
                    label="Version of the consent form"
                    name="version"
                    placeholder="2026-1"
                    required
                    maxLength={100}
                  />
                </div>
                <Field
                  label="Date given"
                  name="decided_on"
                  type="date"
                  required
                  max={today()}
                  defaultValue={today()}
                />
              </FormPanel>
            )}
          </section>
        </>
      )}
    </>
  );
}
