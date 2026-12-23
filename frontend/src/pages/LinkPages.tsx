import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { errorText, publicPost } from "../api";
import { ActionForm, Alert, Card, Field } from "../ui";

interface Invite {
  email: string;
  school_name: string | null;
  needs_password: boolean;
}

function NewPassword() {
  return (
    <Field
      label="New password"
      hint="At least 10 characters."
      name="password"
      type="password"
      autoComplete="new-password"
      required
      minLength={10}
      maxLength={128}
    />
  );
}

export function AcceptInvite() {
  const token = useLocation().hash.slice(1);
  const [invite, setInvite] = useState<Invite | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [accepted, setAccepted] = useState(false);

  useEffect(() => {
    let current = true;
    publicPost<Invite>("/auth/invites/lookup", { token }).then(
      (found) => current && setInvite(found),
      (caught) => current && setError(errorText(caught)),
    );
    return () => {
      current = false;
    };
  }, [token]);

  if (accepted)
    return (
      <Card title="You are ready to sign in">
        <Link className="button" to="/">
          Go to sign in
        </Link>
      </Card>
    );
  if (error)
    return (
      <Card title="This invitation cannot be used">
        <Alert>{error}</Alert>
      </Card>
    );
  if (!invite) return <Card title="Opening your invitation">Please wait.</Card>;
  return (
    <Card title={`Join ${invite.school_name ?? "EduSmart AI"}`}>
      <p>
        This invitation is for <strong>{invite.email}</strong>.
      </p>
      <ActionForm
        submit="Accept invitation"
        onSubmit={async ({ password }) => {
          await publicPost("/auth/invites/accept", { token, password });
          setAccepted(true);
        }}
      >
        {invite.needs_password && (
          <>
            <input type="hidden" name="username" autoComplete="username" value={invite.email} readOnly />
            <NewPassword />
          </>
        )}
      </ActionForm>
    </Card>
  );
}

export function ForgotPassword() {
  const [message, setMessage] = useState<string | null>(null);
  return (
    <Card title="Reset your password">
      {message ? (
        <Alert kind="success">{message}</Alert>
      ) : (
        <ActionForm
          submit="Send reset link"
          onSubmit={async ({ email }) => {
            setMessage((await publicPost<{ message: string }>("/auth/forgot-password", { email })).message);
          }}
        >
          <Field label="Email" name="email" type="email" autoComplete="username" required />
        </ActionForm>
      )}
      <Link to="/">Back to sign in</Link>
    </Card>
  );
}

export function ResetPassword() {
  const token = useLocation().hash.slice(1);
  const [message, setMessage] = useState<string | null>(null);
  return (
    <Card title="Choose a new password">
      {message ? (
        <Alert kind="success">{message}</Alert>
      ) : (
        <ActionForm
          submit="Change password"
          onSubmit={async ({ password }) => {
            setMessage((await publicPost<{ message: string }>("/auth/reset-password", { token, password })).message);
          }}
        >
          <NewPassword />
        </ActionForm>
      )}
      <Link to="/">Back to sign in</Link>
    </Card>
  );
}
