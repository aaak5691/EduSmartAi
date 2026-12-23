import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { download, METHOD_NAMES, request } from "../api";
import type { Due, FeeAccount, PaymentEntry, PaymentMethod, StaffFeeAccount, StaffPaymentEntry } from "../api";
import { ActionForm, Alert, Field, FormPanel, formatDate, formatMoney, Select, useAction, useLoad } from "../ui";

function Balance({ account }: { account: FeeAccount<unknown> }) {
  const overdue = Number(account.overdue) > 0;
  return (
    <p>
      Left to pay: <strong>{formatMoney(account.balance)}</strong>
      {overdue && <span className="low-note">Past the due date: {formatMoney(account.overdue)}</span>}
    </p>
  );
}

function Dues({ dues }: { dues: Due[] }) {
  if (dues.length === 0) return <p>No fees have been charged yet.</p>;
  return (
    <ul className="list">
      {dues.map((due) => (
        <li key={due.id}>
          <div>
            <strong>
              {due.instalment}, {due.year}
            </strong>
            <span className="muted">{due.class_name}</span>
            <span className={due.overdue ? "low-note" : undefined}>
              {due.overdue ? "Was due" : "Due"} {formatDate(due.due_on)}
            </span>
          </div>
          <dl className="sums">
            <dt>Fee</dt>
            <dd>{formatMoney(due.amount)}</dd>
            {Number(due.concession) > 0 && (
              <>
                <dt>Concession</dt>
                <dd>-{formatMoney(due.concession)}</dd>
              </>
            )}
            <dt>Paid</dt>
            <dd>{formatMoney(due.paid)}</dd>
            <dt>Balance</dt>
            <dd>
              <strong>{formatMoney(due.balance)}</strong>
            </dd>
          </dl>
        </li>
      ))}
    </ul>
  );
}

function ReceiptButton({ path, receipt }: { path: string; receipt: string }) {
  const { busy, error, run } = useAction();
  return (
    <>
      <button
        type="button"
        className="secondary"
        disabled={busy}
        aria-label={`Download receipt ${receipt}`}
        onClick={() => void run(() => download(path, `receipt-${receipt.replace(/[^A-Za-z0-9-]/g, "-")}.pdf`))}
      >
        Download receipt
      </button>
      {error && <Alert>{error}</Alert>}
    </>
  );
}

export function PaymentTitle({ entry }: { entry: PaymentEntry }) {
  return (
    <>
      <strong>
        {formatMoney(entry.amount)}, {METHOD_NAMES[entry.method]}
      </strong>
      <span>
        {entry.kind === "reversal" ? "Reversal of receipt" : "Receipt"} {entry.receipt}, {formatDate(entry.received_on)}
      </span>
      {entry.reference && <span className="muted">Reference {entry.reference}</span>}
      {entry.reversed && <span className="low-note">Reversed</span>}
    </>
  );
}

function PaymentForm({ path, account, onSaved }: { path: string; account: StaffFeeAccount; onSaved: () => Promise<unknown> }) {
  // The key goes with every attempt of this form, so sending it twice saves one payment.
  const [requestKey, setRequestKey] = useState(() => crypto.randomUUID());
  const [saved, setSaved] = useState<{ id: string; receipt: string } | null>(null);
  const [method, setMethod] = useState<PaymentMethod>("cash");

  const isReversed = account.payments.some((entry) => entry.id === saved?.id && entry.reversed);

  return (
    <section>
      <h2>Record a payment</h2>
      {saved && !isReversed && (
        <>
          <Alert kind="success">Payment saved. Receipt {saved.receipt}.</Alert>
          <div className="toolbar">
            <ReceiptButton path={`/fees/payments/${saved.id}/receipt`} receipt={saved.receipt} />
          </div>
        </>
      )}
      {Number(account.balance) > 0 ? (
        <ActionForm
          submit="Save payment"
          onSubmit={async (values, form) => {
            setSaved(null);
            const result = await request<{ id: string; receipt: string }>("POST", `${path}/payments`, {
              ...values,
              request_key: requestKey,
            });
            setRequestKey(crypto.randomUUID());
            setSaved(result);
            form.reset();
            setMethod("cash");
            await onSaved();
          }}
        >
          <div className="row">
            <Field
              label="Amount received"
              name="amount"
              type="number"
              inputMode="decimal"
              min="0.01"
              max={account.balance}
              step="0.01"
              required
              hint={`Up to ${formatMoney(account.balance)}. The oldest dues are paid first.`}
            />
            <Select
              label="Paid by"
              name="method"
              value={method}
              onChange={(event) => setMethod(event.target.value as PaymentMethod)}
            >
              {Object.entries(METHOD_NAMES).map(([value, name]) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </Select>
          </div>
          {method !== "cash" && (
            <Field
              label={method === "cheque" ? "Cheque number" : "Transaction reference"}
              name="reference"
              maxLength={100}
              hint="Printed on the receipt."
            />
          )}
        </ActionForm>
      ) : (
        <p>Nothing is left to pay.</p>
      )}
    </section>
  );
}

function Payments({
  entries,
  canCollect,
  reload,
}: {
  entries: StaffPaymentEntry[];
  canCollect: boolean;
  reload: () => Promise<unknown>;
}) {
  return (
    <section>
      <h2>Payments</h2>
      {entries.length === 0 && <p>No payments yet.</p>}
      <ul className="list">
        {entries.map((entry) => (
          <li key={entry.id}>
            <div>
              <PaymentTitle entry={entry} />
              {entry.reason && <span>Reason: {entry.reason}</span>}
              <span className="muted">Recorded by {entry.recorded_by_email}</span>
            </div>
            {entry.kind === "payment" && (
              <ReceiptButton path={`/fees/payments/${entry.id}/receipt`} receipt={entry.receipt} />
            )}
            {canCollect && entry.kind === "payment" && !entry.reversed && (
              <FormPanel
                title={`Reverse receipt ${entry.receipt}`}
                submit="Reverse this payment"
                onSubmit={async (values) => {
                  await request("POST", `/fees/payments/${entry.id}/reverse`, values);
                  await reload();
                }}
              >
                <p className="muted">
                  {formatMoney(entry.amount)} becomes due again and is taken off today's collection. The receipt stays
                  on record as reversed. This cannot be undone.
                </p>
                <Field label="Reason" name="reason" required maxLength={300} />
              </FormPanel>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Concessions({
  account,
  path,
  canConcede,
  reload,
}: {
  account: StaffFeeAccount;
  path: string;
  canConcede: boolean;
  reload: () => Promise<unknown>;
}) {
  const open = account.dues.filter((due) => Number(due.balance) > 0);
  return (
    <section>
      <h2>Concessions</h2>
      {account.concessions.length === 0 && <p>No concessions given.</p>}
      <ul className="list">
        {account.concessions.map((item) => (
          <li key={item.id}>
            <div>
              <strong>
                {item.kind === "percentage" ? `${Number(item.value)}%` : formatMoney(item.value)} off{" "}
                {item.instalment ?? "every instalment"}, {item.year}
              </strong>
              <span>Reason: {item.reason}</span>
              {item.withdrawn_at ? (
                <span className="low-note">Withdrawn. Reason: {item.withdrawn_reason}</span>
              ) : (
                <span>Taken off so far: {formatMoney(item.total)}</span>
              )}
              <span className="muted">Given by {item.created_by_email}</span>
            </div>
            {canConcede && !item.withdrawn_at && (
              <FormPanel
                title="Withdraw this concession"
                submit="Withdraw concession"
                onSubmit={async (values) => {
                  await request("POST", `/fees/concessions/${item.id}/withdraw`, values);
                  await reload();
                }}
              >
                <p className="muted">{formatMoney(item.total)} becomes due again.</p>
                <Field label="Reason" name="reason" required maxLength={300} />
              </FormPanel>
            )}
          </li>
        ))}
      </ul>
      {canConcede && (
        <FormPanel
          title="Give a concession"
          submit="Save concession"
          onSubmit={async ({ invoice_id, ...values }) => {
            await request("POST", `${path}/concessions`, { ...values, invoice_id: invoice_id || null });
            await reload();
          }}
        >
          <p className="muted">
            It reduces what is still to be paid. Money already received is not given back.
          </p>
          <Select label="Applies to" name="invoice_id">
            <option value="">Every instalment this year, including later ones</option>
            {open.map((due) => (
              <option key={due.id} value={due.id}>
                Only {due.instalment}, {due.year} ({formatMoney(due.balance)} left)
              </option>
            ))}
          </Select>
          <div className="row">
            <Select label="Type" name="kind">
              <option value="percentage">Percentage of the fee</option>
              <option value="amount">Amount off each instalment</option>
            </Select>
            <Field
              label="Percentage or amount"
              name="value"
              type="number"
              inputMode="decimal"
              min="0.01"
              step="0.01"
              required
            />
          </div>
          <Field label="Reason" name="reason" placeholder="Sibling in Class 3" required maxLength={300} />
        </FormPanel>
      )}
    </section>
  );
}

export function StudentFees({ canCollect, canConcede }: { canCollect: boolean; canConcede: boolean }) {
  const { id } = useParams();
  const path = `/fees/students/${id}`;
  const { data, error, reload } = useLoad<StaffFeeAccount>(path);
  return (
    <>
      <p>
        <Link to="/fees">All fees</Link> <Link to={`/students/${id}`}>Student record</Link>
      </p>
      <h1>{data ? `Fees of ${data.full_name}` : "Fees"}</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <p className="muted">Admission number {data.admission_number}</p>
          <Balance account={data} />
          <Dues dues={data.dues} />
          {canCollect && <PaymentForm path={path} account={data} onSaved={reload} />}
          <Payments entries={data.payments} canCollect={canCollect} reload={reload} />
          <Concessions account={data} path={path} canConcede={canConcede} reload={reload} />
        </>
      )}
    </>
  );
}

export function ChildFees() {
  const { id } = useParams();
  const { data, error } = useLoad<FeeAccount>(`/my/children/${id}/fees`);
  return (
    <>
      <p>
        <Link to="/my-children">All my children</Link>
      </p>
      <h1>{data ? `Fees of ${data.full_name}` : "Fees"}</h1>
      {error && <Alert>{error}</Alert>}
      {data && (
        <>
          <Balance account={data} />
          <Dues dues={data.dues} />
          <section>
            <h2>Payments</h2>
            {data.payments.length === 0 && <p>No payments yet.</p>}
            <ul className="list">
              {data.payments.map((entry) => (
                <li key={entry.id}>
                  <div>
                    <PaymentTitle entry={entry} />
                  </div>
                  {entry.kind === "payment" && (
                    <ReceiptButton path={`/my/children/${id}/receipts/${entry.id}`} receipt={entry.receipt} />
                  )}
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </>
  );
}
