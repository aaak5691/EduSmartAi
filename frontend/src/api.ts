export type Role = "school_admin" | "accountant" | "teacher";

export const ROLE_NAMES: Record<Role, string> = {
  school_admin: "School admin",
  accountant: "Accountant",
  teacher: "Teacher",
};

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
}

export interface School extends SchoolSummary {
  board: string;
  timezone: string;
  has_admin: boolean;
}

export interface Staff {
  id: string;
  full_name: string;
  email: string;
  role: Role;
  status: "invited" | "active";
}

export interface AuditEvent {
  id: number;
  actor_email: string;
  action: string;
  details: Record<string, string>;
  created_at: string;
}

export type SignInResult =
  | { status: "signed_in"; access_token: string }
  | { status: "code_required" | "setup_required"; challenge: string };

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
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
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    return await fetch(`/api/v1${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Cannot reach EduSmart AI. Check your connection and try again.");
  }
}

async function read<T>(response: Response): Promise<T> {
  if (response.ok) return (response.status === 204 ? undefined : await response.json()) as T;
  const detail = (await response.json().catch(() => null))?.detail;
  const message = Array.isArray(detail) ? detail[0]?.msg : detail;
  throw new ApiError(response.status, message ?? "Something went wrong. Try again.");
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

export async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response = await send(method, path, body);
  if (response.status === 401 && (await refreshSession())) {
    response = await send(method, path, body);
  }
  if (response.status === 401) {
    setAccessToken(null);
    onSessionEnd();
  }
  return read<T>(response);
}

export function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong. Try again.";
}
