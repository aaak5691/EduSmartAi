import { QRCodeSVG } from "qrcode.react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, publicPost, setAccessToken } from "../api";
import type { SignInResult } from "../api";
import { ActionForm, Alert, Card, Field, useAction } from "../ui";

type Step =
  | { kind: "password"; notice?: string }
  | { kind: "code"; challenge: string }
  | { kind: "setup"; challenge: string; secret: string; uri: string }
  | { kind: "recovery"; codes: string[] };

export function SignIn({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [step, setStep] = useState<Step>({ kind: "password" });
  const finish = useAction();

  async function submitCode<T extends { access_token: string }>(path: string, challenge: string, code: string) {
    try {
      const result = await publicPost<T>(path, { challenge, code });
      setAccessToken(result.access_token);
      return result;
    } catch (error) {
      if (error instanceof ApiError && error.message.includes("Start again")) {
        setStep({ kind: "password", notice: error.message });
      }
      throw error;
    }
  }

  if (step.kind === "recovery")
    return (
      <Card title="Save your recovery codes">
        <p>
          Each code signs you in once if you lose your authenticator app. <strong>They are shown only now.</strong>
        </p>
        <ul className="codes">
          {step.codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
        {finish.error && <Alert>{finish.error}</Alert>}
        <button disabled={finish.busy} onClick={() => finish.run(onSignedIn)}>
          I have saved them
        </button>
      </Card>
    );

  if (step.kind === "setup")
    return (
      <Card title="Set up your second step">
        <p>Admins confirm each sign-in with a code. Scan this with an authenticator app, then enter the code it shows.</p>
        <div className="qr">
          <QRCodeSVG value={step.uri} size={176} marginSize={4} title="QR code for your authenticator app" />
        </div>
        <p className="muted">
          Cannot scan? Enter this key: <code>{step.secret}</code>
        </p>
        <ActionForm
          key="setup"
          submit="Confirm"
          onSubmit={async ({ code }) => {
            const result = await submitCode<{ access_token: string; recovery_codes: string[] }>(
              "/auth/second-step/confirm",
              step.challenge,
              code,
            );
            setStep({ kind: "recovery", codes: result.recovery_codes });
          }}
        >
          <Field
            label="6-digit code"
            name="code"
            inputMode="numeric"
            autoComplete="one-time-code"
            required
            minLength={6}
            autoFocus
          />
        </ActionForm>
      </Card>
    );

  if (step.kind === "code")
    return (
      <Card title="Enter your code">
        <ActionForm
          key="code"
          submit="Sign in"
          onSubmit={async ({ code }) => {
            await submitCode("/auth/second-step/verify", step.challenge, code);
            await onSignedIn();
          }}
        >
          <Field
            label="Code"
            hint="From your authenticator app, or one of your recovery codes."
            name="code"
            autoComplete="one-time-code"
            required
            minLength={6}
            autoFocus
          />
        </ActionForm>
      </Card>
    );

  return (
    <Card title="Sign in">
      {step.notice && <Alert>{step.notice}</Alert>}
      <ActionForm
        key="password"
        submit="Sign in"
        onSubmit={async ({ email, password }) => {
          const result = await publicPost<SignInResult>("/auth/sign-in", { email, password });
          if (result.status === "signed_in") {
            setAccessToken(result.access_token);
            await onSignedIn();
          } else if (result.status === "code_required") {
            setStep({ kind: "code", challenge: result.challenge });
          } else {
            const setup = await publicPost<{ secret: string; uri: string }>("/auth/second-step/setup", {
              challenge: result.challenge,
            });
            setStep({ kind: "setup", challenge: result.challenge, ...setup });
          }
        }}
      >
        <Field label="Email" name="email" type="email" autoComplete="username" required />
        <Field label="Password" name="password" type="password" autoComplete="current-password" required />
      </ActionForm>
      <Link to="/forgot-password">Forgot your password?</Link>
    </Card>
  );
}
