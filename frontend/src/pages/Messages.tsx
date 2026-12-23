import { useState } from "react";
import { request } from "../api";
import type { MessagePage } from "../api";
import { Alert, Files, formatTime, Pager, useAction, useLoad } from "../ui";

const PAGE_SIZE = 20;

/** Notices, absence alerts and fee reminders for the person who is signed in. */
export function Messages({ reloadMe }: { reloadMe: () => Promise<void> }) {
  const [offset, setOffset] = useState(0);
  const { data, error: loadError, reload } = useLoad<MessagePage>(`/my/messages?limit=${PAGE_SIZE}&offset=${offset}`);
  const { busy, error, run } = useAction();

  async function markRead(id: string) {
    // If this fails, the message stays unread and opening it again retries.
    try {
      await request("POST", `/my/messages/${id}/read`);
      await Promise.all([reload(), reloadMe()]);
    } catch {
      return;
    }
  }

  return (
    <>
      <h1>Messages</h1>
      {(loadError ?? error) && <Alert>{loadError ?? error}</Alert>}
      {data && (
        <>
          {data.total === 0 && <p>No messages yet.</p>}
          <ul className="list">
            {data.messages.map((message) => (
              <li key={message.id}>
                <details
                  onToggle={(event) => {
                    if (event.currentTarget.open && !message.read) void markRead(message.id);
                  }}
                >
                  <summary className={message.read ? "item" : "item unread"}>
                    {!message.read && "New: "}
                    {message.title}
                    <span className="muted">
                      {formatTime(message.created_at)}
                      {message.is_important && ". Important"}
                    </span>
                  </summary>
                  <p className="message">{message.body}</p>
                  <Files files={message.files} path="/my/messages/files" />
                </details>
              </li>
            ))}
          </ul>
          <Pager offset={offset} size={PAGE_SIZE} total={data.total} onChange={setOffset} />
          <section>
            <h2>Email</h2>
            <label className="check">
              <input
                type="checkbox"
                checked={data.email_alerts}
                disabled={busy}
                onChange={(event) => {
                  const email_alerts = event.target.checked;
                  void run(async () => {
                    await request("PUT", "/my/messages/email", { email_alerts });
                    await reload();
                  });
                }}
              />
              Email me my messages
            </label>
            <p className="muted">
              Messages always show here. Notices that the school marks as important are emailed even when this is off.
            </p>
          </section>
        </>
      )}
    </>
  );
}
