import { useCallback, useEffect, useState } from "react";
import { errorText, request, STAFF_ROLE_NAMES } from "../api";
import type { Staff, StaffRole } from "../api";
import { ActionForm, Alert, Field, useAction } from "../ui";

function RoleOptions() {
  return Object.entries(STAFF_ROLE_NAMES).map(([role, name]) => (
    <option key={role} value={role}>
      {name}
    </option>
  ));
}

export function StaffPage({ reloadMe }: { reloadMe: () => Promise<void> }) {
  const [staff, setStaff] = useState<Staff[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const change = useAction();

  const load = useCallback(async () => {
    try {
      setStaff(await request<Staff[]>("GET", "/staff"));
      setError(null);
    } catch (caught) {
      setError(errorText(caught));
    }
  }, []);
  useEffect(() => void load(), [load]);

  function update(action: () => Promise<unknown>) {
    setNotice(null);
    void change.run(async () => {
      await action();
      setRemoving(null);
      await reloadMe();
      await load();
    });
  }

  return (
    <>
      <h1>Staff</h1>
      {(change.error ?? error) && <Alert>{change.error ?? error}</Alert>}
      {notice && <Alert kind="success">{notice}</Alert>}
      <ul className="list">
        {staff?.map((member) => (
          <li key={member.id}>
            <div>
              <strong>{member.full_name}</strong>
              <span className="muted">
                {member.email}
                {member.status === "invited" && " (invited)"}
              </span>
            </div>
            <div className="actions">
              <select
                aria-label={`Role of ${member.full_name}`}
                value={member.role}
                disabled={change.busy}
                onChange={(event) => {
                  const role = event.target.value as StaffRole;
                  update(() => request("PATCH", `/staff/${member.id}`, { role }));
                }}
              >
                <RoleOptions />
              </select>
              {removing === member.id ? (
                <>
                  <button
                    className="danger"
                    disabled={change.busy}
                    onClick={() => update(() => request("DELETE", `/staff/${member.id}`))}
                  >
                    Remove {member.full_name}
                  </button>
                  <button className="secondary" onClick={() => setRemoving(null)}>
                    Keep
                  </button>
                </>
              ) : (
                <button
                  className="secondary"
                  aria-label={`Remove ${member.full_name}`}
                  onClick={() => setRemoving(member.id)}
                >
                  Remove
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
      <section>
        <h2>Invite staff</h2>
        <p className="muted">Invite someone again to send them a new link.</p>
        <ActionForm
          submit="Send invite"
          onSubmit={async (values, form) => {
            setNotice(null);
            const result = await request<{ staff: Staff; email_sent: boolean }>("POST", "/staff", values);
            await load();
            if (result.staff.status === "active") {
              form.reset();
              setNotice(`${values.email} already had a parent account and has joined the staff.`);
            } else if (result.email_sent) {
              form.reset();
              setNotice(`Invite sent to ${values.email}.`);
            } else {
              setError("The invite email could not be sent. Try again in a few minutes.");
            }
          }}
        >
          <Field label="Full name" name="full_name" required maxLength={200} />
          <Field label="Email" name="email" type="email" required />
          <div className="field">
            <label htmlFor="new-role">Role</label>
            <select id="new-role" name="role" defaultValue="teacher">
              <RoleOptions />
            </select>
          </div>
        </ActionForm>
      </section>
    </>
  );
}
