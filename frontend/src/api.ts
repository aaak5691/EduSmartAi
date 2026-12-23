export type StaffRole = "school_admin" | "accountant" | "teacher";
export type Role = StaffRole | "parent";

export const STAFF_ROLE_NAMES: Record<StaffRole, string> = {
  school_admin: "School admin",
  accountant: "Accountant",
  teacher: "Teacher",
};
export const ROLE_NAMES: Record<Role, string> = { ...STAFF_ROLE_NAMES, parent: "Parent" };

export interface SchoolSummary {
  id: string;
  name: string;
}

export interface Me {
  email: string;
  is_platform_admin: boolean;
  school: SchoolSummary | null;
  role: Role | null;
  permissions: string[];
  schools: SchoolSummary[];
  has_children: boolean;
  unread_messages: number;
  is_new_school: boolean;
}

export interface School extends SchoolSummary {
  board: string;
  timezone: string;
  has_admin: boolean;
  /** US dollars a month. */
  ai_monthly_limit: string;
}

export interface GuideProgress {
  year: boolean;
  classes: boolean;
  staff: boolean;
  teachers: boolean;
  students: boolean;
  attendance: boolean;
  parents: boolean;
  fees: boolean;
  notices: boolean;
}

export interface MaintenanceRun {
  kind: "backup" | "restore_test";
  finished_at: string;
  seconds: number;
  details: Record<string, string | number>;
}

export interface SystemStatus {
  database: boolean;
  background_work: boolean;
  email: boolean;
  alert_email: string | null;
  backup_overdue: boolean;
  restore_test_overdue: boolean;
  runs: MaintenanceRun[];
}

export type QuestionKind = "mcq" | "true_false" | "fill_blank" | "short" | "long";
export type Difficulty = "easy" | "medium" | "hard";

export const KIND_NAMES: Record<QuestionKind, string> = {
  mcq: "Multiple choice questions",
  true_false: "True or false",
  fill_blank: "Fill in the blanks",
  short: "Short answer questions",
  long: "Long answer questions",
};

export interface PaperOptions {
  classes: (Named & { subjects: Named[] })[];
  problem: string | null;
}

export interface PaperRequest {
  class_id: string;
  subject_id: string;
  title: string;
  language: string;
  topics: string;
  notes: string;
  duration_minutes: number;
  total_marks: string;
  parts: { kind: QuestionKind; count: number; marks: string }[];
  mix: Record<Difficulty, number>;
}

export interface PaperQuestion {
  id: string;
  text: string;
  options: string[];
  answer: string;
  marks: string;
  difficulty: Difficulty;
}

export interface PaperContent {
  title: string;
  duration_minutes: number;
  instructions: string;
  parts: { kind: QuestionKind; questions: PaperQuestion[] }[];
}

export type JobStatus = "queued" | "running" | "done" | "failed";

export interface PaperListItem {
  id: string;
  title: string;
  class_name: string;
  subject_name: string;
  created_at: string;
  approved_at: string | null;
  job_status: JobStatus;
  has_draft: boolean;
}

export interface Paper {
  id: string;
  title: string;
  class_name: string;
  subject_name: string;
  request: PaperRequest;
  approved_at: string | null;
  job: {
    kind: "paper" | "question";
    status: JobStatus;
    problem: string | null;
    next_attempt_at: string;
    question_id: string | null;
  };
  versions: { number: number; created_at: string; by_ai: boolean }[];
  content: PaperContent | null;
}

export interface AiUse {
  month: string;
  monthly_limit: string;
  cost: string;
  teachers: { name: string; papers: number; replaced_questions: number; cost: string }[];
}

const DOLLARS = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

export function formatDollars(amount: string) {
  return DOLLARS.format(Number(amount));
}

export interface Staff {
  id: string;
  full_name: string;
  email: string;
  role: StaffRole;
  status: "invited" | "active";
}

export interface AuditEvent {
  id: number;
  actor_email: string;
  action: string;
  details: Record<string, string>;
  created_at: string;
}

export interface Named {
  id: string;
  name: string;
}

export interface Year extends Named {
  starts_on: string;
  ends_on: string;
  is_current: boolean;
}

export interface Academics {
  years: Year[];
  classes: Named[];
  subjects: Named[];
}

export interface Section extends Named {
  class_name: string;
  student_count: number;
  assignments: { id: string; subject: string; teacher: string }[];
}

export interface StudentSummary {
  id: string;
  admission_number: string;
  full_name: string;
  date_of_birth: string;
  class_name: string | null;
  section_name: string | null;
}

export interface StudentPage {
  total: number;
  students: StudentSummary[];
}

export interface Guardian {
  id: string;
  full_name: string;
  relationship: string;
  phone: string | null;
  email: string | null;
  access: "none" | "invited" | "active";
}

export interface Consent {
  id: number;
  guardian_name: string;
  purpose: string;
  version: string;
  action: "given" | "withdrawn";
  decided_on: string;
  recorded_by_email: string;
  can_withdraw: boolean;
}

export interface Student extends StudentSummary {
  guardians: Guardian[];
  enrolments: { year: string; is_current: boolean; class_name: string; section_name: string }[];
  consents: Consent[];
}

export interface ImportIssue {
  row: number;
  message: string;
}

export interface ImportReport {
  student_count: number;
  errors: ImportIssue[];
  warnings: ImportIssue[];
}

export interface AssignedSection {
  id: string;
  class_name: string;
  section_name: string;
  subjects: string[];
  student_count: number;
}

export interface Child {
  id: string;
  full_name: string;
  admission_number: string;
  year: string | null;
  class_name: string | null;
  section_name: string | null;
}

export type AttendanceStatus = "present" | "absent" | "late";

export interface AttendanceSheet {
  section: string;
  day: string;
  today: string;
  holiday: string | null;
  can_edit: boolean;
  needs_reason: boolean;
  saved_at: string | null;
  saved_by_email: string | null;
  students: { id: string; admission_number: string; full_name: string; status: AttendanceStatus | null }[];
}

export interface AttendanceTotals {
  present: number;
  absent: number;
  late: number;
  percentage: number | null;
}

export interface SectionMonth {
  section: string;
  month: string;
  threshold: number;
  students: (AttendanceTotals & {
    id: string;
    admission_number: string;
    full_name: string;
    below_threshold: boolean;
  })[];
}

export interface TodayOverview {
  day: string;
  marked: number;
  on_holiday: number;
  unmarked: { id: string; section: string; teachers: string[] }[];
}

export interface Holiday extends Named {
  starts_on: string;
  ends_on: string;
  whole_school: boolean;
  classes: string[];
}

export interface ChildMonth extends AttendanceTotals {
  full_name: string;
  month: string;
  days: { day: string; status: AttendanceStatus | "holiday"; holiday: string | null }[];
}

/** Rupees as text, such as "1200.50", so nothing is rounded on the way. */
export type Money = string;

export type PaymentMethod = "cash" | "upi" | "cheque" | "bank_transfer";

export const METHOD_NAMES: Record<PaymentMethod, string> = {
  cash: "Cash",
  upi: "UPI",
  cheque: "Cheque",
  bank_transfer: "Bank transfer",
};

export interface FeeStructure {
  id: string;
  class_id: string;
  class_name: string;
  in_use: boolean;
  replaced_at: string | null;
  total: Money;
  instalments: {
    id: string;
    name: string;
    due_on: string;
    total: Money;
    items: { name: string; amount: Money }[];
    not_charged: number;
  }[];
}

export interface Due {
  id: string;
  year: string;
  class_name: string;
  instalment: string;
  due_on: string;
  amount: Money;
  concession: Money;
  paid: Money;
  balance: Money;
  overdue: boolean;
}

export interface PaymentEntry {
  id: string;
  kind: "payment" | "reversal";
  receipt: string;
  method: PaymentMethod;
  amount: Money;
  reference: string | null;
  received_on: string;
  reversed: boolean;
}

export interface StaffPaymentEntry extends PaymentEntry {
  reason: string | null;
  recorded_by_email: string;
}

export interface FeeAccount<Entry = PaymentEntry> {
  full_name: string;
  admission_number: string;
  balance: Money;
  overdue: Money;
  dues: Due[];
  payments: Entry[];
}

export interface StaffFeeAccount extends FeeAccount<StaffPaymentEntry> {
  concessions: {
    id: string;
    year: string;
    instalment: string | null;
    kind: "amount" | "percentage";
    value: Money;
    total: Money;
    reason: string;
    created_by_email: string;
    created_at: string;
    withdrawn_at: string | null;
    withdrawn_reason: string | null;
  }[];
}

export interface DayCollection {
  day: string;
  today: string;
  totals: { method: PaymentMethod; received: Money; reversed: Money; net: Money }[];
  net: Money;
  entries: (StaffPaymentEntry & { student_id: string; full_name: string; admission_number: string })[];
}

export interface Outstanding {
  balance: Money;
  overdue: Money;
  classes: {
    class_name: string | null;
    balance: Money;
    overdue: Money;
    students: {
      student_id: string;
      full_name: string;
      admission_number: string;
      section: string | null;
      balance: Money;
      overdue: Money;
    }[];
  }[];
}

export interface NoticeFile extends Named {
  size: number;
}

export type EmailStatus = "queued" | "sent" | "failed" | "off" | "cancelled";

export interface Notice {
  id: string;
  title: string;
  body: string;
  audience: string;
  is_important: boolean;
  publish_at: string;
  published_at: string | null;
  created_by_email: string;
  files: NoticeFile[];
  recipients: number;
  emails: Partial<Record<EmailStatus, number>>;
}

export type MessageKind = "notice" | "absence" | "fee_due" | "fee_overdue";

export interface Delivery {
  id: string;
  kind: MessageKind;
  title: string;
  full_name: string;
  email: string;
  status: EmailStatus;
  attempts: number;
  created_at: string;
  emailed_at: string | null;
  read: boolean;
}

export interface Message {
  id: string;
  kind: MessageKind;
  title: string;
  body: string;
  is_important: boolean;
  created_at: string;
  read: boolean;
  files: NoticeFile[];
}

export interface MessagePage {
  total: number;
  unread: number;
  email_alerts: boolean;
  messages: Message[];
}

export type SignInResult =
  | { status: "signed_in"; access_token: string }
  | { status: "code_required" | "setup_required"; challenge: string };

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

let accessToken: string | null = null;
let onSessionEnd: () => void = () => {};
let refreshing: Promise<boolean> | null = null;

export function setAccessToken(token: string | null) {
  accessToken = token;
}

export function whenSessionEnds(callback: () => void) {
  onSessionEnd = callback;
}

async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const headers: Record<string, string> = {};
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  const isFile = body instanceof Blob;
  if (body !== undefined) headers["Content-Type"] = isFile ? "application/octet-stream" : "application/json";
  try {
    return await fetch(`/api/v1${path}`, {
      method,
      headers,
      body: body === undefined || isFile ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Cannot reach EduSmart AI. Check your connection and try again.");
  }
}

async function read<T>(response: Response): Promise<T> {
  if (response.ok) return (response.status === 204 ? undefined : await response.json()) as T;
  const detail = (await response.json().catch(() => null))?.detail;
  const message = Array.isArray(detail) ? detail[0]?.msg?.replace("Value error, ", "") : (detail?.message ?? detail);
  throw new ApiError(response.status, message ?? "Something went wrong. Try again.", detail?.code);
}

/** Shared, so requests that expire together use the session cookie only once. */
export function refreshSession(): Promise<boolean> {
  refreshing ??= send("POST", "/auth/refresh")
    .then(async (response) => {
      if (response.status === 401) return false;
      setAccessToken((await read<{ access_token: string }>(response)).access_token);
      return true;
    })
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

/** For the sign-in and link pages, where 401 means the details were wrong. */
export async function publicPost<T>(path: string, body?: unknown): Promise<T> {
  return read<T>(await send("POST", path, body));
}

async function sendSignedIn(method: string, path: string, body?: unknown): Promise<Response> {
  let response = await send(method, path, body);
  if (response.status === 401 && (await refreshSession())) {
    response = await send(method, path, body);
  }
  if (response.status === 401) {
    setAccessToken(null);
    onSessionEnd();
  }
  return response;
}

export async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  return read<T>(await sendSignedIn(method, path, body));
}

export async function download(path: string, fileName: string): Promise<void> {
  const response = await sendSignedIn("GET", path);
  if (!response.ok) await read(response);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.click();
  URL.revokeObjectURL(url);
}

export function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong. Try again.";
}
