import { useCallback, useEffect, useState } from "react";
import { errorText, formatDollars, request } from "../api";
import type { School } from "../api";
import { ActionForm, Alert, Field, FormPanel } from "../ui";

const NOT_SENT = "The invite email could not be sent. Invite the admin again in a few minutes.";

export function Schools() {
  const [schools, setSchools] = useState<School[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [inviting, setInviting] = useState<School | null>(null);

  const load = useCallback(async () => {
    try {
      setSchools(await request<School[]>("GET", "/platform/schools"));
    } catch (caught) {
      setError(errorText(caught));
    }
  }, []);
  useEffect(() => void load(), [load]);

  function report(emailSent: boolean, success: string) {
    setNotice(emailSent ? success : null);
    setError(emailSent ? null : NOT_SENT);
  }

  return (
    <>
      <h1>Schools</h1>
      {error && <Alert>{error}</Alert>}
      {notice && <Alert kind="success">{notice}</Alert>}
      {schools?.length === 0 && <p>No schools yet. Add the first one below.</p>}
      {schools && schools.length > 0 && (
        <ul className="list">
          {schools.map((school) => (
            <li key={school.id}>
              <div>
                <strong>{school.name}</strong>
                <span className="muted">
                  {school.board}, {school.timezone}
                </span>
              </div>
              {school.has_admin ? (
                <span className="muted">Admin active</span>
              ) : (
                <button className="secondary" onClick={() => setInviting(school)}>
                  Invite admin again
                </button>
              )}
              <FormPanel
                title={`AI limit: ${formatDollars(school.ai_monthly_limit)} a month`}
                submit="Save limit"
                onSubmit={async (values) => {
                  await request("PUT", `/platform/schools/${school.id}/ai-limit`, values);
                  setNotice(`The AI limit of ${school.name} was saved.`);
                  await load();
                }}
              >
                <Field
                  label="US dollars a month"
                  name="ai_monthly_limit"
                  type="number"
                  min={0}
                  max={100000}
                  step={0.01}
                  required
                  defaultValue={Number(school.ai_monthly_limit)}
                  hint="Zero turns AI off for this school."
                />
              </FormPanel>
            </li>
          ))}
        </ul>
      )}
      {inviting && (
        <section>
          <h2>Invite the admin of {inviting.name}</h2>
          <ActionForm
            key={inviting.id}
            submit="Send invite"
            onSubmit={async (values) => {
              const result = await request<{ email_sent: boolean }>(
                "POST",
                `/platform/schools/${inviting.id}/admin-invites`,
                values,
              );
              report(result.email_sent, `Invite sent to ${values.email}.`);
              setInviting(null);
            }}
          >
            <Field label="Admin's name" name="full_name" required maxLength={200} />
            <Field label="Admin's email" name="email" type="email" required />
          </ActionForm>
        </section>
      )}
      <section>
        <h2>Add a school</h2>
        <ActionForm
          submit="Add school and invite admin"
          onSubmit={async (values, form) => {
            const result = await request<{ email_sent: boolean }>("POST", "/platform/schools", values);
            form.reset();
            report(result.email_sent, `${values.name} was added. Invite sent to ${values.admin_email}.`);
            await load();
          }}
        >
          <Field label="School name" name="name" required maxLength={200} />
          <Field label="Board" name="board" defaultValue="CBSE" required maxLength={200} />
          <Field label="Timezone" name="timezone" defaultValue="Asia/Kolkata" required />
          <Field label="First admin's name" name="admin_name" required maxLength={200} />
          <Field label="First admin's email" name="admin_email" type="email" required />
        </ActionForm>
      </section>
    </>
  );
}
