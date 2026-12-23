import { useEffect, useState } from "react";
import { Link, Route, Routes, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ApiError, download, KIND_NAMES, request } from "../api";
import type {
  Difficulty,
  Paper,
  PaperContent,
  PaperListItem,
  PaperOptions,
  PaperQuestion,
  PaperRequest,
  QuestionKind,
} from "../api";
import {
  ActionForm,
  Alert,
  ConfirmButton,
  Field,
  formatTime,
  Pager,
  Select,
  TextArea,
  useAction,
  useLoad,
} from "../ui";

const PAGE_SIZE = 20;
const POLL_MS = 3000;
const LETTERS = "ABCDEF";
const LEVELS: Difficulty[] = ["easy", "medium", "hard"];
const LEVEL_NAMES: Record<Difficulty, string> = { easy: "Easy", medium: "Medium", hard: "Hard" };

const marks = (value: number) => `${value} ${value === 1 ? "mark" : "marks"}`;

const isOpen = (status: string) => status === "queued" || status === "running";

function stateOf(paper: PaperListItem) {
  if (paper.approved_at) return "Approved";
  if (isOpen(paper.job_status)) return "Being written";
  return paper.has_draft ? "Draft" : "Not written";
}

function PaperList() {
  const [offset, setOffset] = useState(0);
  const { data, error } = useLoad<{ papers: PaperListItem[]; total: number }>(`/papers?offset=${offset}`);
  const options = useLoad<PaperOptions>("/papers/options");
  return (
    <>
      <h1>Question papers</h1>
      {error && <Alert>{error}</Alert>}
      {options.data?.problem && <Alert>{options.data.problem} You can still open and print your papers.</Alert>}
      <div className="toolbar">
        <Link className="button" to="new">
          New paper
        </Link>
      </div>
      {data?.total === 0 && <p>No papers yet. Choose the topics and marks, and AI writes a draft for you to check.</p>}
      <ul className="list">
        {data?.papers.map((paper) => (
          <li key={paper.id}>
            <div>
              <Link to={paper.id}>{paper.title}</Link>
              <span className="muted">
                {paper.class_name}, {paper.subject_name}. {formatTime(paper.created_at)}
              </span>
            </div>
            <span className="muted">{stateOf(paper)}</span>
          </li>
        ))}
      </ul>
      {data && <Pager offset={offset} size={PAGE_SIZE} total={data.total} onChange={setOffset} />}
    </>
  );
}

const FIRST_PARTS = [
  { kind: "mcq", count: "10", marks: "1" },
  { kind: "short", count: "5", marks: "2" },
  { kind: "long", count: "4", marks: "5" },
];

function RequestForm({ options, from }: { options: PaperOptions; from: PaperRequest | null }) {
  const navigate = useNavigate();
  const [parts, setParts] = useState(() =>
    from
      ? from.parts.map((part) => ({ kind: part.kind as string, count: String(part.count), marks: String(Number(part.marks)) }))
      : FIRST_PARTS,
  );
  const [total, setTotal] = useState(from ? String(Number(from.total_marks)) : "40");
  const [mix, setMix] = useState(from?.mix ?? { easy: 40, medium: 40, hard: 20 });
  const sum = parts.reduce((all, part) => all + Number(part.count) * Number(part.marks), 0);
  const shares = mix.easy + mix.medium + mix.hard;
  const subjects = options.classes.flatMap((item) =>
    item.subjects.map((subject) => ({ value: `${item.id}:${subject.id}`, name: `${item.name}, ${subject.name}` })),
  );

  const change = (index: number, name: string, value: string) =>
    setParts(parts.map((part, i) => (i === index ? { ...part, [name]: value } : part)));

  return (
    <ActionForm
      submit="Write a draft"
      onSubmit={async (values) => {
        if (sum !== Number(total)) throw new ApiError(0, `The questions add up to ${marks(sum)}, not ${total}.`);
        if (shares !== 100) throw new ApiError(0, "The easy, medium and hard shares must add up to 100.");
        const [class_id, subject_id] = values.subject.split(":");
        const paper = await request<Paper>("POST", "/papers", {
          class_id,
          subject_id,
          title: values.title,
          language: values.language,
          topics: values.topics,
          notes: values.notes,
          duration_minutes: Number(values.duration_minutes),
          total_marks: total,
          parts: parts.map((part) => ({ ...part, count: Number(part.count) })),
          mix,
        });
        navigate(`/papers/${paper.id}`);
      }}
    >
      <Select label="Class and subject" name="subject" defaultValue={from ? `${from.class_id}:${from.subject_id}` : undefined}>
        {subjects.map((subject) => (
          <option key={subject.value} value={subject.value}>
            {subject.name}
          </option>
        ))}
      </Select>
      <Field label="Title of the paper" name="title" required maxLength={200} defaultValue={from?.title} />
      <TextArea
        label="Chapters or topics"
        name="topics"
        required
        rows={3}
        maxLength={2000}
        defaultValue={from?.topics}
      />
      <TextArea label="Your notes (optional)" name="notes" maxLength={20000} defaultValue={from?.notes} />
      <p className="muted">
        Your topics and notes are sent to an AI service. Do not include names or other details of students.
      </p>
      <div className="row">
        <Field label="Total marks" type="number" min={1} max={500} step={0.5} required value={total} onChange={(event) => setTotal(event.target.value)} />
        <Field
          label="Time in minutes"
          name="duration_minutes"
          type="number"
          min={5}
          max={360}
          required
          defaultValue={from?.duration_minutes ?? 90}
        />
        <Field label="Language" name="language" required maxLength={40} defaultValue={from?.language ?? "English"} />
      </div>
      {parts.map((part, index) => (
        <fieldset key={index}>
          <legend>Section {LETTERS[index] ?? index + 1}</legend>
          <div className="row">
            <Select label="Question type" value={part.kind} onChange={(event) => change(index, "kind", event.target.value)}>
              {Object.entries(KIND_NAMES).map(([kind, name]) => (
                <option key={kind} value={kind}>
                  {name}
                </option>
              ))}
            </Select>
            <Field label="Questions" type="number" min={1} max={40} required value={part.count} onChange={(event) => change(index, "count", event.target.value)} />
            <Field label="Marks each" type="number" min={0.5} max={100} step={0.5} required value={part.marks} onChange={(event) => change(index, "marks", event.target.value)} />
          </div>
          {parts.length > 1 && (
            <p>
              <button type="button" className="secondary" onClick={() => setParts(parts.filter((_, i) => i !== index))}>
                Remove section {LETTERS[index] ?? index + 1}
              </button>
            </p>
          )}
        </fieldset>
      ))}
      {parts.length < 8 && (
        <p>
          <button type="button" className="secondary" onClick={() => setParts([...parts, { kind: "short", count: "5", marks: "2" }])}>
            Add a section
          </button>
        </p>
      )}
      <p role="status" className={sum === Number(total) ? "muted" : "low-note"}>
        The questions add up to {sum} of {total || 0} marks.
      </p>
      <fieldset>
        <legend>Difficulty, in percent of the questions</legend>
        <div className="row">
          {LEVELS.map((level) => (
            <Field
              key={level}
              label={LEVEL_NAMES[level]}
              type="number"
              min={0}
              max={100}
              required
              value={mix[level]}
              onChange={(event) => setMix({ ...mix, [level]: Number(event.target.value) })}
            />
          ))}
        </div>
      </fieldset>
      {shares !== 100 && (
        <p role="status" className="low-note">
          The shares add up to {shares}, not 100.
        </p>
      )}
    </ActionForm>
  );
}

function NewPaper() {
  const [search] = useSearchParams();
  const from = search.get("from");
  const options = useLoad<PaperOptions>("/papers/options");
  const earlier = useLoad<Paper>(from && `/papers/${from}`);
  const error = options.error ?? earlier.error;
  return (
    <>
      <p>
        <Link to="/papers">All question papers</Link>
      </p>
      <h1>New question paper</h1>
      {error && <Alert>{error}</Alert>}
      {options.data?.problem && <Alert>{options.data.problem}</Alert>}
      {options.data?.classes.length === 0 && (
        <p>You have no subjects this year yet. Your school admin assigns them.</p>
      )}
      {options.data && !options.data.problem && options.data.classes.length > 0 && (!from || earlier.data) && (
        <RequestForm options={options.data} from={earlier.data?.request ?? null} />
      )}
    </>
  );
}

/** What the AI service is doing for this paper, and what the teacher can do about it. */
function Progress({ paper, onChange }: { paper: Paper; onChange: () => Promise<unknown> }) {
  const { busy, error, run } = useAction();
  const { status, problem, kind, next_attempt_at } = paper.job;
  if (status === "done" || paper.approved_at) return null;
  const down = status === "queued" && problem?.startsWith("The AI service is not answering");
  const what = kind === "paper" ? "your paper" : "a new question";
  const post = (action: string) =>
    run(async () => {
      await request("POST", `/papers/${paper.id}/${action}`);
      await onChange();
    });
  return (
    <section aria-live="polite">
      {status === "failed" && (
        <>
          <h2>{kind === "paper" ? "The paper was not written" : "The question was not replaced"}</h2>
          <p className="message">{problem}</p>
        </>
      )}
      {down && (
        <>
          <h2>The AI service is not answering</h2>
          <p>
            Your request is kept. It is tried again at {formatTime(next_attempt_at)}. Everything else in EduSmart AI
            works as usual.
          </p>
        </>
      )}
      {isOpen(status) && !down && (
        <>
          <h2>Writing {what}</h2>
          <p>
            {problem ? "The first draft did not match your request, so another one is being written." : ""} This can take
            a few minutes. You can leave this page and come back.
          </p>
        </>
      )}
      {error && <Alert>{error}</Alert>}
      <div className="actions">
        {(down || status === "failed") && (
          <button disabled={busy} onClick={() => void post("retry")}>
            {down ? "Try now" : "Try again"}
          </button>
        )}
        {isOpen(status) && (
          <button className="secondary" disabled={busy} onClick={() => void post("stop")}>
            Stop
          </button>
        )}
        {status === "failed" && kind === "paper" && (
          <Link className="button" to={`/papers/new?from=${paper.id}`}>
            Change the request
          </Link>
        )}
      </div>
    </section>
  );
}

function QuestionView({ kind, question }: { kind: QuestionKind; question: PaperQuestion }) {
  return (
    <>
      <p className="message">{question.text}</p>
      {question.options.length > 0 && (
        <ol className="options">
          {question.options.map((option, index) => (
            <li key={index}>{option}</li>
          ))}
        </ol>
      )}
      <p className="message">
        <strong>Answer:</strong> {question.answer}
        {kind === "mcq" && question.options.length > 0 && `, ${question.options[LETTERS.indexOf(question.answer)] ?? ""}`}
      </p>
    </>
  );
}

function QuestionFields({
  kind,
  question,
  onChange,
}: {
  kind: QuestionKind;
  question: PaperQuestion;
  onChange: (question: PaperQuestion) => void;
}) {
  const set = (changes: Partial<PaperQuestion>) => onChange({ ...question, ...changes });
  return (
    <>
      <TextArea label="Question" rows={3} maxLength={4000} value={question.text} onChange={(event) => set({ text: event.target.value })} />
      {question.options.map((option, index) => (
        <Field
          key={index}
          label={`Option ${LETTERS[index]}`}
          maxLength={500}
          value={option}
          onChange={(event) => set({ options: question.options.map((old, i) => (i === index ? event.target.value : old)) })}
        />
      ))}
      {kind === "mcq" || kind === "true_false" ? (
        <Select label="Answer" value={question.answer} onChange={(event) => set({ answer: event.target.value })}>
          {(kind === "mcq" ? LETTERS.slice(0, question.options.length).split("") : ["True", "False"]).map((answer) => (
            <option key={answer}>{answer}</option>
          ))}
        </Select>
      ) : (
        <TextArea label="Answer" rows={3} maxLength={4000} value={question.answer} onChange={(event) => set({ answer: event.target.value })} />
      )}
      <div className="row">
        <Field label="Marks" type="number" min={0.5} max={100} step={0.5} value={question.marks} onChange={(event) => set({ marks: event.target.value })} />
        <Select label="Difficulty" value={question.difficulty} onChange={(event) => set({ difficulty: event.target.value as Difficulty })}>
          {LEVELS.map((level) => (
            <option key={level} value={level}>
              {LEVEL_NAMES[level]}
            </option>
          ))}
        </Select>
      </div>
    </>
  );
}

function emptyQuestion(kind: QuestionKind, like: PaperQuestion): PaperQuestion {
  return {
    id: crypto.randomUUID(),
    text: "",
    options: kind === "mcq" ? ["", "", "", ""] : [],
    answer: kind === "mcq" ? "A" : kind === "true_false" ? "True" : "",
    marks: like.marks,
    difficulty: like.difficulty,
  };
}

/** Holds unsaved changes. It starts again from the server's copy whenever there is a new version. */
function Editor({ paper, onChange }: { paper: Paper; onChange: () => Promise<unknown> }) {
  const version = paper.versions[0].number;
  const [content, setContent] = useState<PaperContent>(paper.content!);
  const [dirty, setDirty] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [replacing, setReplacing] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const path = `/papers/${paper.id}`;
  const approved = paper.approved_at !== null;
  const writing = isOpen(paper.job.status);
  const locked = approved || writing;
  const questions = content.parts.flatMap((part) => part.questions);
  const total = questions.reduce((all, question) => all + Number(question.marks), 0);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function edit(changed: PaperContent) {
    setContent(changed);
    setDirty(true);
  }
  const editPart = (index: number, changed: PaperQuestion[]) =>
    edit({ ...content, parts: content.parts.map((part, i) => (i === index ? { ...part, questions: changed } : part)) });
  const post = (action: string, body?: unknown) =>
    run(async () => {
      await request("POST", `${path}/${action}`, body);
      await onChange();
    });
  const print = (document: string) =>
    run(() => download(`${path}/${document}.pdf`, `${content.title} ${document.replace("-", " ")}.pdf`));

  const save = () =>
    run(async () => {
      const blank = questions.findIndex((item) => [item.text, item.answer, ...item.options].some((text) => !text.trim()));
      if (blank >= 0) throw new ApiError(0, `Question ${blank + 1} is not complete. Fill in every box or remove it.`);
      await request("POST", `${path}/versions`, { version, content });
      await onChange();
    });

  let number = 0;
  return (
    <>
      {approved && <Alert kind="success">Approved on {formatTime(paper.approved_at!)}. It is ready to print.</Alert>}
      <div className="toolbar">
        <button className="secondary" disabled={busy || dirty} onClick={() => void print("paper")}>
          Download paper
        </button>
        <button className="secondary" disabled={busy || dirty} onClick={() => void print("answer-key")}>
          Download answer key
        </button>
        {approved && (
          <ConfirmButton name="Reopen to change" confirm="Reopen this paper" busy={busy} onConfirm={() => void post("reopen")} />
        )}
      </div>
      {!approved && <p className="muted">Check every question and answer. AI can make mistakes. PDFs say DRAFT until you approve.</p>}
      {!locked && (
        <section>
          <Field label="Title" maxLength={200} value={content.title} onChange={(event) => edit({ ...content, title: event.target.value })} />
          <Field
            label="Time in minutes"
            type="number"
            min={5}
            max={360}
            value={content.duration_minutes}
            onChange={(event) => edit({ ...content, duration_minutes: Number(event.target.value) })}
          />
          <TextArea
            label="Instructions for students (optional)"
            rows={2}
            maxLength={2000}
            value={content.instructions}
            onChange={(event) => edit({ ...content, instructions: event.target.value })}
          />
        </section>
      )}
      {content.parts.map((part, index) => (
        <section key={index}>
          <h2>
            Section {LETTERS[index] ?? index + 1}: {KIND_NAMES[part.kind]}
          </h2>
          <ol className="questions">
            {part.questions.map((question) => {
              number += 1;
              const name = `question ${number}`;
              return (
                <li key={question.id}>
                  <h3>
                    Question {number}
                    <span className="muted">
                      {marks(Number(question.marks))}, {LEVEL_NAMES[question.difficulty].toLowerCase()}
                    </span>
                  </h3>
                  {editing === question.id && !locked ? (
                    <QuestionFields
                      kind={part.kind}
                      question={question}
                      onChange={(changed) => editPart(index, part.questions.map((old) => (old.id === question.id ? changed : old)))}
                    />
                  ) : (
                    <QuestionView kind={part.kind} question={question} />
                  )}
                  {paper.job.question_id === question.id && writing && <p role="status">A new question is being written.</p>}
                  {!locked && (
                    <div className="actions">
                      <button
                        className="secondary"
                        aria-label={`${editing === question.id ? "Close" : "Edit"} ${name}`}
                        onClick={() => setEditing(editing === question.id ? null : question.id)}
                      >
                        {editing === question.id ? "Close" : "Edit"}
                      </button>
                      <button
                        className="secondary"
                        aria-label={`Replace ${name}`}
                        aria-expanded={replacing === question.id}
                        onClick={() => setReplacing(replacing === question.id ? null : question.id)}
                      >
                        Replace
                      </button>
                      {part.questions.length > 1 && (
                        <ConfirmButton
                          name="Remove"
                          confirm={`Remove ${name}`}
                          busy={busy}
                          onConfirm={() => editPart(index, part.questions.filter((old) => old.id !== question.id))}
                        />
                      )}
                    </div>
                  )}
                  {replacing === question.id && !locked && (
                    <div className="replace">
                      {dirty ? (
                        <p>Save your changes first. Then AI can replace this question.</p>
                      ) : (
                        <ActionForm
                          submit="Write a new question"
                          onSubmit={async (values) => {
                            await request("POST", `${path}/replace-question`, { question_id: question.id, wish: values.wish });
                            setReplacing(null);
                            await onChange();
                          }}
                        >
                          <Field
                            label="What should the new one be like? (optional)"
                            name="wish"
                            maxLength={500}
                            hint="For example: easier, or about adding fractions. Do not name students."
                          />
                        </ActionForm>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {!locked && (
            <button
              className="secondary"
              onClick={() => {
                const added = emptyQuestion(part.kind, part.questions[0]);
                editPart(index, [...part.questions, added]);
                setEditing(added.id);
              }}
            >
              Add your own question to section {LETTERS[index] ?? index + 1}
            </button>
          )}
        </section>
      ))}
      <details>
        <summary>Versions: {paper.versions.length}</summary>
        <ul className="list">
          {paper.versions.map((item) => (
            <li key={item.number}>
              <div>
                <strong>Version {item.number}</strong>
                <span className="muted">
                  {item.by_ai ? "Written by AI" : "Saved by you"}, {formatTime(item.created_at)}
                </span>
              </div>
              {!locked && item.number !== version && (
                <button
                  className="secondary"
                  disabled={busy || dirty}
                  onClick={() => void run(async () => edit(await request<PaperContent>("GET", `${path}/versions/${item.number}`)))}
                >
                  Go back to version {item.number}
                </button>
              )}
            </li>
          ))}
        </ul>
      </details>
      <div className="save-bar">
        <p role="status">
          {questions.length} questions, {marks(total)}.
          {total !== Number(paper.request.total_marks) && ` You asked for ${marks(Number(paper.request.total_marks))}.`}
          {dirty && " You have unsaved changes."}
        </p>
        {error && <Alert>{error}</Alert>}
        {!locked && (
          <div className="actions">
            {dirty ? (
              <>
                <button disabled={busy} onClick={() => void save()}>
                  Save changes
                </button>
                <ConfirmButton
                  name="Undo changes"
                  confirm="Undo all unsaved changes"
                  busy={busy}
                  onConfirm={() => {
                    setContent(paper.content!);
                    setDirty(false);
                  }}
                />
              </>
            ) : (
              <button disabled={busy} onClick={() => void post("approve", { version })}>
                Approve paper
              </button>
            )}
          </div>
        )}
      </div>
    </>
  );
}

function PaperPage() {
  const { id } = useParams();
  const { data: paper, error, reload } = useLoad<Paper>(`/papers/${id}`);
  const waiting = paper && isOpen(paper.job.status);
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void reload(), POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, reload]);
  return (
    <>
      <p>
        <Link to="/papers">All question papers</Link>
      </p>
      <h1>{paper?.title ?? "Question paper"}</h1>
      {error && <Alert>{error}</Alert>}
      {paper && (
        <>
          <p className="muted">
            {paper.class_name}, {paper.subject_name}
          </p>
          <Progress paper={paper} onChange={reload} />
          {paper.content && <Editor key={paper.versions[0].number} paper={paper} onChange={reload} />}
        </>
      )}
    </>
  );
}

export function Papers() {
  return (
    <Routes>
      <Route index element={<PaperList />} />
      <Route path="new" element={<NewPaper />} />
      <Route path=":id" element={<PaperPage />} />
    </Routes>
  );
}
