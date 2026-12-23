import { useState } from "react";
import { Link, Route, Routes, useSearchParams } from "react-router-dom";
import { ApiError, request } from "../api";
import type { Academics, Delivery, EmailStatus, Notice, NoticeFile } from "../api";
import {
  ActionForm,
  Alert,
  ConfirmButton,
  Field,
  Files,
  formatTime,
  Pager,
  Select,
  TextArea,
  useAction,
  useLoad,
} from "../ui";
import { useCurrentSections } from "./Students";

const PAGE_SIZE = 20;
const MAX_FILES = 3;

const STATUS_NAMES: Record<EmailStatus, string> = {
  sent: "Sent",
  queued: "Queued",
  failed: "Failed",
  off: "Email turned off",
  cancelled: "Not needed any more",
};

const people = (count: number) => `${count} ${count === 1 ? "person" : "people"}`;

/** Shown before posting, so the admin knows whom the notice cannot reach. */
function Reach({ query }: { query: string }) {
  const { data } = useLoad<{ people: number; students_without_parent: number }>(`/notices/reach${query}`);
  if (!data) return null;
  return (
    <p className="muted" role="status">
      This reaches {people(data.people)}.
      {data.students_without_parent > 0 &&
        ` Students without a parent who has accepted an invitation: ${data.students_without_parent}.`}
    </p>
  );
}

function NewNotice({ onPosted }: { onPosted: (text: string) => Promise<void> }) {
  const { sections } = useCurrentSections();
  const academics = useLoad<Academics>("/academics");
  // "school", "class:<id>" or "section:<id>"
  const [audience, setAudience] = useState("school");
  const [scheduled, setScheduled] = useState(false);
  const [kind, id] = audience.split(":");
  const chosen = id ? { [`${kind}_id`]: id } : {};

  return (
    <ActionForm
      submit={scheduled ? "Schedule notice" : "Post notice"}
      onSubmit={async (values, form) => {
        const files = Array.from(form.querySelector<HTMLInputElement>("input[type=file]")?.files ?? []);
        if (files.length > MAX_FILES) throw new ApiError(0, `Attach at most ${MAX_FILES} files.`);
        const file_ids = [];
        for (const file of files) {
          const saved = await request<NoticeFile>("POST", `/notices/files?name=${encodeURIComponent(file.name)}`, file);
          file_ids.push(saved.id);
        }
        await request("POST", "/notices", {
          title: values.title,
          body: values.body,
          is_important: values.is_important === "on",
          publish_at: scheduled ? new Date(values.publish_at).toISOString() : null,
          file_ids,
          ...chosen,
        });
        form.reset();
        setAudience("school");
        setScheduled(false);
        await onPosted(scheduled ? "Notice scheduled." : "Notice posted.");
      }}
    >
      <Select label="Send to" value={audience} onChange={(event) => setAudience(event.target.value)}>
        <option value="school">Whole school, parents and staff</option>
        <optgroup label="Class">
          {academics.data?.classes.map((item) => (
            <option key={item.id} value={`class:${item.id}`}>
              {item.name}
            </option>
          ))}
        </optgroup>
        <optgroup label="Section">
          {sections?.map((section) => (
            <option key={section.id} value={`section:${section.id}`}>
              {section.class_name} {section.name}
            </option>
          ))}
        </optgroup>
      </Select>
      <Reach query={id ? `?${kind}_id=${id}` : ""} />
      <Field label="Title" name="title" required maxLength={100} />
      <TextArea label="Message" name="body" required maxLength={5000} />
      <Field
        label="Attachments"
        type="file"
        multiple
        accept=".pdf,.png,.jpg,.jpeg"
        hint="PDF, JPEG or PNG, up to 3 files of 5 MB each"
      />
      <label className="check">
        <input type="checkbox" name="is_important" />
        Important: email it even to people who turned email off
      </label>
      <label className="check">
        <input type="checkbox" checked={scheduled} onChange={(event) => setScheduled(event.target.checked)} />
        Send later
      </label>
      {scheduled && <Field label="Date and time" name="publish_at" type="datetime-local" required />}
    </ActionForm>
  );
}

function emailSummary(notice: Notice) {
  const parts = (Object.keys(STATUS_NAMES) as EmailStatus[])
    .filter((status) => notice.emails[status])
    .map((status) => `${STATUS_NAMES[status].toLowerCase()} ${notice.emails[status]}`);
  return `To ${people(notice.recipients)}. Email: ${parts.join(", ") || "none"}`;
}

function NoticeList() {
  const [offset, setOffset] = useState(0);
  const notices = useLoad<{ total: number; notices: Notice[] }>(`/notices?limit=${PAGE_SIZE}&offset=${offset}`);
  const [saved, setSaved] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  return (
    <>
      <h1>Notices</h1>
      <div className="toolbar">
        <Link className="button" to="deliveries">
          Delivery status
        </Link>
        <Link className="button" to="reminders">
          Fee reminders
        </Link>
      </div>
      {(notices.error ?? error) && <Alert>{notices.error ?? error}</Alert>}
      <section>
        <h2>New notice</h2>
        <NewNotice
          onPosted={async (text) => {
            setSaved(text);
            setOffset(0);
            await notices.reload();
          }}
        />
        {saved && <Alert kind="success">{saved}</Alert>}
      </section>
      <section>
        <h2>All notices</h2>
        {notices.data?.total === 0 && <p>No notices yet.</p>}
        <ul className="list">
          {notices.data?.notices.map((notice) => (
            <li key={notice.id}>
              <details>
                <summary className="item">
                  <strong>{notice.title}</strong>
                  <span className="muted">
                    {notice.audience}
                    {notice.is_important && ". Important"}.{" "}
                    {notice.published_at
                      ? formatTime(notice.published_at)
                      : `Scheduled for ${formatTime(notice.publish_at)}`}
                  </span>
                  {notice.published_at && <span className="muted">{emailSummary(notice)}</span>}
                </summary>
                <p className="message">{notice.body}</p>
                <Files files={notice.files} path="/notices/files" />
                <p className="muted">By {notice.created_by_email}</p>
                {notice.published_at ? (
                  <p>
                    <Link to={`deliveries?notice=${notice.id}`}>Delivery to each person</Link>
                  </p>
                ) : (
                  <div className="actions">
                    <ConfirmButton
                      name="Cancel notice"
                      confirm={`Cancel ${notice.title}`}
                      busy={busy}
                      onConfirm={() =>
                        void run(async () => {
                          await request("DELETE", `/notices/${notice.id}`);
                          setSaved(null);
                          await notices.reload();
                        })
                      }
                    />
                  </div>
                )}
              </details>
            </li>
          ))}
        </ul>
        <Pager offset={offset} size={PAGE_SIZE} total={notices.data?.total ?? 0} onChange={setOffset} />
      </section>
    </>
  );
}

function Deliveries() {
  const [params] = useSearchParams();
  const noticeId = params.get("notice");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (noticeId) query.set("notice_id", noticeId);
  if (status) query.set("status", status);
  const { data, error, reload } = useLoad<{ total: number; deliveries: Delivery[] }>(`/notices/deliveries?${query}`);

  return (
    <>
      <p>
        <Link to="/notices">Back</Link>
      </p>
      <h1>Delivery status</h1>
      <p className="muted">
        {noticeId ? "One notice, person by person." : "Notices, absence alerts and fee reminders, person by person."} A
        failed email is tried 3 more times before it shows as failed. Every message is also in the app.
      </p>
      {error && <Alert>{error}</Alert>}
      <Select
        label="Email status"
        value={status}
        onChange={(event) => {
          setStatus(event.target.value);
          setOffset(0);
        }}
      >
        <option value="">All</option>
        {Object.entries(STATUS_NAMES).map(([value, name]) => (
          <option key={value} value={value}>
            {name}
          </option>
        ))}
      </Select>
      <div className="toolbar">
        <button className="secondary" onClick={() => void reload()}>
          Refresh
        </button>
      </div>
      {data?.total === 0 && <p>Nothing to show.</p>}
      <ul className="list">
        {data?.deliveries.map((delivery) => (
          <li key={delivery.id}>
            <div>
              <strong>{delivery.full_name}</strong>
              <span className="muted">{delivery.email}</span>
              <span>{delivery.title}</span>
            </div>
            <div className="entry">
              <strong>{STATUS_NAMES[delivery.status]}</strong>
              <span className="muted">
                {delivery.emailed_at
                  ? formatTime(delivery.emailed_at)
                  : delivery.attempts > 0 && `Tried ${delivery.attempts} of 4 times`}
              </span>
              {delivery.read && <span className="muted">Read in the app</span>}
            </div>
          </li>
        ))}
      </ul>
      <Pager offset={offset} size={PAGE_SIZE} total={data?.total ?? 0} onChange={setOffset} />
    </>
  );
}

function Reminders() {
  const { data, error } = useLoad<{ fee_reminder_days: number }>("/notices/settings");
  const [saved, setSaved] = useState(false);
  return (
    <>
      <p>
        <Link to="/notices">Back</Link>
      </p>
      <h1>Fee reminders</h1>
      <p>
        Parents get one reminder before a fee is due and one after the due date, if it is not paid by then. Reminders
        go out from 9 in the morning.
      </p>
      {error && <Alert>{error}</Alert>}
      {data && (
        <section>
          <ActionForm
            submit="Save"
            onSubmit={async (values) => {
              setSaved(false);
              await request("PUT", "/notices/settings", { fee_reminder_days: Number(values.days) });
              setSaved(true);
            }}
          >
            <Field
              label="Days before the due date"
              name="days"
              type="number"
              min={0}
              max={60}
              required
              defaultValue={data.fee_reminder_days}
            />
          </ActionForm>
          {saved && <Alert kind="success">Saved.</Alert>}
        </section>
      )}
    </>
  );
}

export function Notices() {
  return (
    <Routes>
      <Route index element={<NoticeList />} />
      <Route path="deliveries" element={<Deliveries />} />
      <Route path="reminders" element={<Reminders />} />
    </Routes>
  );
}
