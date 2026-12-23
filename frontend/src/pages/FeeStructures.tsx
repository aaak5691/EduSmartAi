import { useState } from "react";
import { Link } from "react-router-dom";
import { request } from "../api";
import type { Academics, FeeStructure, Named } from "../api";
import { ActionForm, Alert, ConfirmButton, Field, formatDate, formatMoney, Select, useAction, useLoad } from "../ui";

interface Draft {
  instalments: { name: string; due_on: string }[];
  // One amount per instalment. An empty amount means the item is not charged then.
  items: { name: string; amounts: string[] }[];
}

const EMPTY: Draft = { instalments: [{ name: "Term 1", due_on: "" }], items: [{ name: "Tuition", amounts: [""] }] };

function draftOf(structure: FeeStructure): Draft {
  const names = [...new Set(structure.instalments.flatMap((part) => part.items.map((item) => item.name)))];
  return {
    instalments: structure.instalments.map(({ name, due_on }) => ({ name, due_on })),
    items: names.map((name) => ({
      name,
      amounts: structure.instalments.map((part) => part.items.find((item) => item.name === name)?.amount ?? ""),
    })),
  };
}

/** Adds in paise, because rupees with decimals do not add up exactly in a browser. */
function columnTotal(draft: Draft, column: number) {
  const paise = draft.items.reduce((sum, item) => sum + Math.round(Number(item.amounts[column] || 0) * 100), 0);
  return formatMoney(String(paise / 100));
}

function changeAt<T>(list: T[], index: number, change: Partial<T>): T[] {
  return list.map((item, at) => (at === index ? { ...item, ...change } : item));
}

function StructureForm({
  classId,
  yearId,
  previous,
  onSaved,
  onCancel,
}: {
  classId: string;
  yearId: string;
  previous?: FeeStructure;
  onSaved: () => Promise<void>;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Draft>(previous ? draftOf(previous) : EMPTY);
  const { instalments, items } = draft;

  return (
    <ActionForm
      submit={previous?.in_use ? "Save as a new version" : "Save fees"}
      onSubmit={async () => {
        await request("POST", "/fees/structures", {
          academic_year_id: yearId,
          class_id: classId,
          replaces_id: previous?.id ?? null,
          instalments: instalments.map((instalment, column) => ({
            ...instalment,
            items: items
              .filter((item) => item.amounts[column])
              .map((item) => ({ name: item.name, amount: item.amounts[column] })),
          })),
        });
        await onSaved();
      }}
    >
      {previous?.in_use && (
        <Alert kind="success">
          These fees are in use. Saving makes a new version for dues you create later. Dues already created keep their
          amounts, and instalments are matched by position: a student who has instalment 1 is not charged instalment 1
          again.
        </Alert>
      )}
      {instalments.map((instalment, column) => (
        <fieldset key={column}>
          <legend>Instalment {column + 1}</legend>
          <div className="row">
            <Field
              label="Name"
              required
              maxLength={100}
              value={instalment.name}
              onChange={(event) =>
                setDraft({ ...draft, instalments: changeAt(instalments, column, { name: event.target.value }) })
              }
            />
            <Field
              label="Due date"
              type="date"
              required
              value={instalment.due_on}
              onChange={(event) =>
                setDraft({ ...draft, instalments: changeAt(instalments, column, { due_on: event.target.value }) })
              }
            />
          </div>
          {items.map((item, row) => (
            <div className="row" key={row}>
              <Field
                label="Item"
                aria-label={`Item ${row + 1}`}
                required
                maxLength={100}
                // The item list is shared, so it is named once, in the first instalment.
                readOnly={column > 0}
                value={item.name}
                onChange={(event) =>
                  setDraft({ ...draft, items: changeAt(items, row, { name: event.target.value }) })
                }
              />
              <Field
                label="Amount"
                aria-label={`${item.name || `Item ${row + 1}`}, instalment ${column + 1}`}
                type="number"
                inputMode="decimal"
                min="0.01"
                step="0.01"
                placeholder="Not charged"
                value={item.amounts[column]}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    items: changeAt(items, row, {
                      amounts: item.amounts.map((amount, at) => (at === column ? event.target.value : amount)),
                    }),
                  })
                }
              />
            </div>
          ))}
          <p>
            Total: <strong>{columnTotal(draft, column)}</strong>
          </p>
        </fieldset>
      ))}
      <div className="toolbar">
        <button
          type="button"
          className="secondary"
          onClick={() =>
            setDraft({ ...draft, items: [...items, { name: "", amounts: instalments.map(() => "") }] })
          }
        >
          Add an item
        </button>
        {items.length > 1 && (
          <button
            type="button"
            className="secondary"
            onClick={() => setDraft({ ...draft, items: items.slice(0, -1) })}
          >
            Remove the last item
          </button>
        )}
        <button
          type="button"
          className="secondary"
          onClick={() =>
            // The new instalment starts with the same amounts as the one before it.
            setDraft({
              instalments: [...instalments, { name: `Term ${instalments.length + 1}`, due_on: "" }],
              items: items.map((item) => ({ ...item, amounts: [...item.amounts, item.amounts.at(-1) ?? ""] })),
            })
          }
        >
          Add an instalment
        </button>
        {instalments.length > 1 && (
          <button
            type="button"
            className="secondary"
            onClick={() =>
              setDraft({
                instalments: instalments.slice(0, -1),
                items: items.map((item) => ({ ...item, amounts: item.amounts.slice(0, -1) })),
              })
            }
          >
            Remove the last instalment
          </button>
        )}
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </ActionForm>
  );
}

function Instalments({
  structure,
  charge,
  busy,
}: {
  structure: FeeStructure;
  charge?: (instalmentId: string) => void;
  busy?: boolean;
}) {
  return (
    <ul className="list">
      {structure.instalments.map((part) => (
        <li key={part.id}>
          <div>
            <strong>
              {part.name}: {formatMoney(part.total)}
            </strong>
            <span>Due {formatDate(part.due_on)}</span>
            <span className="muted">
              {part.items.map((item) => `${item.name} ${formatMoney(item.amount)}`).join(", ")}
            </span>
          </div>
          {charge &&
            (part.not_charged > 0 ? (
              <div className="actions">
                <ConfirmButton
                  name={`Create dues for ${part.name}`}
                  confirm={`Charge ${part.not_charged} ${part.not_charged === 1 ? "student" : "students"}`}
                  busy={busy ?? false}
                  onConfirm={() => charge(part.id)}
                />
              </div>
            ) : (
              <span className="muted">Every student has this due</span>
            ))}
        </li>
      ))}
    </ul>
  );
}

function ClassFees({
  schoolClass,
  yearId,
  versions,
  canManage,
  reload,
}: {
  schoolClass: Named;
  yearId: string;
  versions: FeeStructure[];
  canManage: boolean;
  reload: () => Promise<unknown>;
}) {
  const [editing, setEditing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const active = versions.find((version) => !version.replaced_at);
  const replaced = versions.filter((version) => version.replaced_at);

  return (
    <section>
      <h2>
        {schoolClass.name}
        {active && `: ${formatMoney(active.total)} a year`}
      </h2>
      {notice && <Alert kind="success">{notice}</Alert>}
      {error && <Alert>{error}</Alert>}
      {editing ? (
        <StructureForm
          classId={schoolClass.id}
          yearId={yearId}
          previous={active}
          onCancel={() => setEditing(false)}
          onSaved={async () => {
            await reload();
            setEditing(false);
            setNotice("Fees saved.");
          }}
        />
      ) : (
        <>
          {active ? (
            <Instalments
              structure={active}
              busy={busy}
              charge={
                canManage
                  ? (instalmentId) =>
                      void run(async () => {
                        setNotice(null);
                        const result = await request<{ created: number; already_charged: number }>(
                          "POST",
                          "/fees/dues",
                          { instalment_id: instalmentId },
                        );
                        setNotice(`Dues created: ${result.created}. Already had them: ${result.already_charged}.`);
                        await reload();
                      })
                  : undefined
              }
            />
          ) : (
            <p>No fees set for this class.</p>
          )}
          {canManage && (
            <button
              className="secondary"
              onClick={() => {
                setNotice(null);
                setEditing(true);
              }}
            >
              {active ? `Change fees of ${schoolClass.name}` : `Set fees of ${schoolClass.name}`}
            </button>
          )}
          {replaced.map((version) => (
            <details key={version.id}>
              <summary>
                Older version, replaced {new Date(version.replaced_at ?? "").toLocaleDateString(undefined, { dateStyle: "medium" })}
              </summary>
              <Instalments structure={version} />
            </details>
          ))}
        </>
      )}
    </section>
  );
}

export function FeeStructures({ canManage }: { canManage: boolean }) {
  const academics = useLoad<Academics>("/academics");
  const [chosen, setChosen] = useState<string | null>(null);
  const current = academics.data?.years.find((year) => year.is_current);
  const yearId = chosen ?? current?.id;
  const { data, error, reload } = useLoad<FeeStructure[]>(yearId ? `/fees/structures?year_id=${yearId}` : null);
  const year = academics.data?.years.find((item) => item.id === yearId);
  const isPast = year !== undefined && current !== undefined && year.starts_on < current.starts_on;

  return (
    <>
      <p>
        <Link to="/fees">All fees</Link>
      </p>
      <h1>Fee structures</h1>
      {(academics.error ?? error) && <Alert>{academics.error ?? error}</Alert>}
      {academics.data && !current && <p>A school admin needs to set the current academic year first.</p>}
      {academics.data && academics.data.years.length > 1 && (
        <Select label="Year" value={yearId} onChange={(event) => setChosen(event.target.value)}>
          {academics.data.years.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </Select>
      )}
      <p className="muted">
        Set the fees of a class, then create the dues of each instalment. Creating them again only charges students who
        joined since.
      </p>
      {academics.data?.classes.length === 0 && <p>A school admin needs to add classes first.</p>}
      {data &&
        yearId &&
        academics.data?.classes.map((item) => (
          <ClassFees
            key={`${yearId} ${item.id}`}
            schoolClass={item}
            yearId={yearId}
            versions={data.filter((structure) => structure.class_id === item.id)}
            canManage={canManage && !isPast}
            reload={reload}
          />
        ))}
    </>
  );
}
