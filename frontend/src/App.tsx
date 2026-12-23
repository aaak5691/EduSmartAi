import { useCallback, useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { errorText, publicPost, refreshSession, request, ROLE_NAMES, setAccessToken, whenSessionEnds } from "./api";
import type { Me } from "./api";
import { AcceptInvite, ForgotPassword, ResetPassword } from "./pages/LinkPages";
import { AiUsePage } from "./pages/AiUse";
import { Attendance } from "./pages/Attendance";
import { AuditLog } from "./pages/AuditLog";
import { Fees } from "./pages/Fees";
import { Guide } from "./pages/Guide";
import { Messages } from "./pages/Messages";
import { MyChildren, MyClasses } from "./pages/Mine";
import { Notices } from "./pages/Notices";
import { Papers } from "./pages/Papers";
import { Schools } from "./pages/Schools";
import { Setup } from "./pages/Setup";
import { SignIn } from "./pages/SignIn";
import { StaffPage } from "./pages/StaffPage";
import { Students } from "./pages/Students";
import { System } from "./pages/System";
import { Alert, Card, useAction } from "./ui";

function Shell({ me, reload, onSignedOut }: { me: Me; reload: () => Promise<void>; onSignedOut: () => void }) {
  const { busy, error, run } = useAction();
  const can = (permission: string) => me.permissions.includes(permission);
  const pages = [
    ...(can("platform.manage_schools")
      ? [
          { path: "/schools", name: "Schools", element: <Schools /> },
          { path: "/system", name: "System", element: <System /> },
        ]
      : []),
    ...(can("sections.view_assigned") ? [{ path: "/my-classes", name: "My classes", element: <MyClasses /> }] : []),
    ...(can("papers.write") ? [{ path: "/papers", name: "Question papers", element: <Papers /> }] : []),
    ...(can("students.view")
      ? [{ path: "/students", name: "Students", element: <Students canEdit={can("students.manage")} /> }]
      : []),
    ...(can("attendance.manage") ? [{ path: "/attendance", name: "Attendance", element: <Attendance /> }] : []),
    ...(can("fees.view")
      ? [
          {
            path: "/fees",
            name: "Fees",
            element: (
              <Fees
                canManage={can("fees.manage")}
                canCollect={can("fees.record_payment")}
                canConcede={can("fees.give_concession")}
              />
            ),
          },
        ]
      : []),
    ...(can("notices.manage") ? [{ path: "/notices", name: "Notices", element: <Notices /> }] : []),
    ...(can("ai_usage.view") ? [{ path: "/ai-use", name: "AI use", element: <AiUsePage /> }] : []),
    ...(can("academics.manage") ? [{ path: "/setup", name: "Setup", element: <Setup /> }] : []),
    ...(can("academics.manage") ? [{ path: "/guide", name: "Guide", element: <Guide /> }] : []),
    ...(can("staff.manage") ? [{ path: "/staff", name: "Staff", element: <StaffPage reloadMe={reload} /> }] : []),
    ...(can("audit.view") ? [{ path: "/activity", name: "Activity log", element: <AuditLog /> }] : []),
    ...(me.has_children || me.role === "parent"
      ? [{ path: "/my-children", name: "My children", element: <MyChildren /> }]
      : []),
    ...(me.school
      ? [
          {
            path: "/messages",
            name: me.unread_messages ? `Messages (${me.unread_messages})` : "Messages",
            element: <Messages reloadMe={reload} />,
          },
        ]
      : []),
  ];
  const home = me.is_new_school ? "/guide" : pages[0]?.path;

  return (
    <>
      <header>
        <strong className="brand">EduSmart AI</strong>
        <nav aria-label="Main">
          {pages.map((page) => (
            <NavLink key={page.path} to={page.path}>
              {page.name}
            </NavLink>
          ))}
        </nav>
        <div className="account">
          {me.schools.length > 1 ? (
            <select
              aria-label="School"
              value={me.school?.id}
              disabled={busy}
              onChange={(event) =>
                run(async () => {
                  await request("POST", "/auth/open-school", { school_id: event.target.value });
                  await reload();
                })
              }
            >
              {me.schools.map((school) => (
                <option key={school.id} value={school.id}>
                  {school.name}
                </option>
              ))}
            </select>
          ) : (
            <span>{me.school?.name ?? "Platform"}</span>
          )}
          <button
            className="secondary"
            disabled={busy}
            onClick={() =>
              run(async () => {
                await publicPost("/auth/sign-out");
                onSignedOut();
              })
            }
          >
            Sign out
          </button>
        </div>
      </header>
      {/* The key drops every page's data when another school is opened. */}
      <main className="page" key={me.school?.id}>
        {error && <Alert>{error}</Alert>}
        <Routes>
          {pages.map((page) => (
            <Route key={page.path} path={`${page.path}/*`} element={page.element} />
          ))}
          <Route
            path="*"
            element={
              home ? (
                <Navigate to={home} replace />
              ) : (
                <>
                  <h1>{me.school?.name}</h1>
                  <p>
                    You are signed in as {me.email}
                    {me.role && `, ${ROLE_NAMES[me.role].toLowerCase()}`}. Your screens will appear here when
                    they are ready.
                  </p>
                </>
              )
            }
          />
        </Routes>
      </main>
    </>
  );
}

type SessionState = { kind: "loading" } | { kind: "signed_out" } | { kind: "failed"; error: string } | { kind: "ready"; me: Me };

function Home() {
  const [state, setState] = useState<SessionState>({ kind: "loading" });

  const signedOut = useCallback(() => {
    setAccessToken(null);
    setState({ kind: "signed_out" });
  }, []);
  const load = useCallback(async () => setState({ kind: "ready", me: await request<Me>("GET", "/auth/me") }), []);
  const start = useCallback(async () => {
    try {
      if (await refreshSession()) await load();
      else signedOut();
    } catch (caught) {
      setState((now) => (now.kind === "signed_out" ? now : { kind: "failed", error: errorText(caught) }));
    }
  }, [load, signedOut]);

  useEffect(() => {
    whenSessionEnds(signedOut);
    void start();
  }, [signedOut, start]);

  if (state.kind === "loading") return <Card title="Opening">Please wait.</Card>;
  if (state.kind === "signed_out") return <SignIn onSignedIn={load} />;
  if (state.kind === "failed")
    return (
      <Card title="Could not open EduSmart AI">
        <Alert>{state.error}</Alert>
        <button onClick={() => void start()}>Try again</button>
      </Card>
    );
  return <Shell me={state.me} reload={load} onSignedOut={signedOut} />;
}

export function App() {
  return (
    <Routes>
      <Route path="/accept-invite" element={<AcceptInvite />} />
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route path="*" element={<Home />} />
    </Routes>
  );
}
