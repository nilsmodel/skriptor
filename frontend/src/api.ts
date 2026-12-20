// Typed API client. Same-origin (BFF); credentials are the opaque session cookie.
// CSRF: echo the readable __Host-csrftoken cookie in the X-CSRF-Token header.

export type Role = "user" | "admin";

// Pilot mode: "pending" accounts wait for an admin and see only the waiting page;
// "rejected" ones are disabled.
export type ApprovalStatus = "pending" | "approved" | "rejected";

export interface Me {
  id: string;
  email: string;
  display_name: string | null;
  role: Role;
  auth_method: string;
  must_change_password: boolean;
  totp_enabled: boolean;
  notify_on_completion?: boolean;
  // Without a sign-in until then, retention erases the account (null: nothing scheduled).
  inactive_deletion_after?: string | null;
  // SSO: until when the last sign-in at the identity provider is recent enough to
  // delete the account (null: sign in again first; always null for local accounts).
  reauth_until?: string | null;
  // Absent from older APIs: treated as approved.
  approval_status?: ApprovalStatus;
}

export interface AuthConfig {
  oidc_enabled: boolean;
  oidc_display_name: string;
  local_login_enabled: boolean;
}

export type JobStatus =
  | "pending"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "canceled";

export interface Artifact {
  kind: string;
  bytes: number;
}

export interface Job {
  id: string;
  status: JobStatus;
  progress: number;
  stage: string | null;
  original_filename: string | null;
  detected_language: string | null;
  params: Record<string, unknown>;
  error: string | null;
  artifacts: Artifact[];
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  // Retention: when the source media / the results were deleted, and from when on
  // the results / the whole entry will be (null: nothing scheduled).
  media_purged_at?: string | null;
  artifacts_purged_at?: string | null;
  artifacts_expire_at?: string | null;
  expires_at?: string | null;
}

export interface AdminUser {
  id: string;
  email: string;
  display_name: string | null;
  role: Role;
  identity_provider: string;
  disabled: boolean;
  totp_enabled: boolean;
  created_at: string;
  last_login_at: string | null;
  last_activity_at: string | null;
  // Erasure requested but not finished yet (a job was still running, or storage failed).
  deletion_pending: boolean;
  deletion_requested_at: string | null;
  // Retention erases the account from then on unless it signs in.
  inactive_deletion_at?: string | null;
  approval_status?: ApprovalStatus;
}

// The counter of open approval requests (pilot mode).
export interface PendingCount {
  pending: number;
  pilot_mode: boolean;
}

// GET /admin/system: the running version and, with UPDATE_CHECK=true, the newest
// release (admins only; the public pages carry no version).
export type UpdateState = "current" | "available" | "error";

export interface UpdateStatus {
  state: UpdateState;
  latest: string | null; // newest release tag (null: none found, or the check failed)
  checked_at: string;
  release_url: string | null;
}

export interface SystemInfo {
  version: string;
  // Full commit SHA of a release archive; null in a git checkout.
  revision: string | null;
  releases_url: string;
  update_check: boolean;
  update: UpdateStatus | null; // null while UPDATE_CHECK is off
}

// ---- Retention (admin settings, runs) and the public summary ----------------------
export type RetentionMode = "off" | "dry_run" | "on";

export interface RetentionPolicy {
  mode: RetentionMode;
  media_delete_on_completion: boolean;
  media_max_days: number;
  transcript_days: number;
  job_days: number;
  failed_job_days: number;
  audit_days: number;
  audit_network_days: number;
  inactive_account_days: number;
}

export interface RetentionSettings {
  policy: RetentionPolicy;
  effective_mode: RetentionMode;
  locked: boolean;
  preview_required: boolean;
  env: RetentionPolicy;
  env_mode_set: boolean;
  run_requested_at: string | null;
}

// The backups of the backup service as configured (BACKUP_KEEP x interval),
// and how long the erasure journal remembers a deletion.
export interface BackupInfo {
  keep: number;
  interval_seconds: number;
  window_days: number;
  journal_days: number;
}

export interface AdminSettings {
  retention: RetentionSettings;
  backup?: BackupInfo;
  pilot_mode: boolean;
  pilot_mode_env: boolean;
  // The operator's privacy notice and imprint as linked now ("" = no link): the
  // stored ones, or PRIVACY_URL / IMPRINT_URL while legal_links_locked.
  privacy_url: string;
  imprint_url: string;
  // The .env values (initial values, binding while locked).
  privacy_url_env: string;
  imprint_url_env: string;
  legal_links_locked: boolean;
  updated_at: string;
  updated_by: string | null;
}

export interface LegalLinksUpdate {
  privacy_url: string;
  imprint_url: string;
}

export interface RetentionPreview {
  computed_at: string;
  counts: Record<string, number>;
  deletions: number;
  inactive_accounts: { id: string; email: string; last_activity_at: string }[];
  inactive_accounts_truncated: boolean;
}

export interface RetentionRun {
  id: string;
  started_at: string;
  finished_at: string | null;
  trigger: "schedule" | "manual" | "cli";
  mode: RetentionMode;
  counts: Record<string, unknown>;
  errors: number;
  error_summary: string | null;
}

export interface RetentionRuns {
  runs: RetentionRun[];
  run_requested_at: string | null;
  erasures_pending: number;
}

export interface LifecycleStatus {
  effective_mode: RetentionMode;
  areas: { area: "uploads" | "transcripts"; bucket: string; days: number | null; state: string }[];
}

export interface PrivacyPolicy {
  retention: Omit<RetentionPolicy, "mode"> & { active: boolean; mode: RetentionMode };
  notifications_enabled: boolean;
  // Completion e-mails name the recording (otherwise status and link only).
  notifications_include_filename?: boolean;
}

export interface Preferences {
  notify_on_completion: boolean;
}

// 202 of DELETE /admin/users/{id}: the account is locked out, the rest follows.
export interface DeletionPending {
  status: "pending";
  reason: "active_jobs" | "storage" | "last_admin" | "busy" | null;
}

// DELETE /account: 200 "deleted" or 202 "pending" (locked out, finished later).
export interface AccountDeleted {
  status: "deleted" | "pending";
  reason: DeletionPending["reason"];
  // SSO: end the session at the identity provider too.
  logout_url: string | null;
}

// Single-use link to a data export (ZIP); follow it within expires_in seconds.
export interface ExportLink {
  url: string;
  expires_in: number;
}

export interface Capabilities {
  models: string[];
  default_model: string;
  formats: string[];
  diarization_available: boolean;
  max_upload_bytes: number;
  max_audio_seconds: number;
  accepted_media: string[];
}

export class ApiError extends Error {
  status: number;
  reason: string | null;
  detail: unknown;
  // detail is the API's own JSON {"detail": …}, not a whole body without one
  // (such as the plain-text "Internal Server Error" of an unhandled exception).
  serverDetail: boolean;
  constructor(status: number, message: string, detail: unknown, reason: string | null, serverDetail = false) {
    super(message);
    this.status = status;
    this.detail = detail;
    this.reason = reason;
    this.serverDetail = serverDetail;
  }
}

function getCookie(name: string): string | null {
  const m = document.cookie.match(
    new RegExp("(?:^|; )" + name.replace(/([.$?*|{}()[\]\\/+^])/g, "\\$1") + "=([^;]*)"),
  );
  return m ? decodeURIComponent(m[1]) : null;
}

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

// API lives under the same base path as the SPA (e.g. "/" or "/whisperx/").
export const API_BASE = `${import.meta.env.BASE_URL.replace(/\/$/, "")}/api`;

async function req<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const method = (opts.method || "GET").toUpperCase();
  const headers = new Headers(opts.headers);
  if (opts.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (MUTATING.has(method)) {
    // __Host-csrftoken (multihost) or wx_csrf (subpath) depending on deploy mode.
    const token = getCookie("__Host-csrftoken") || getCookie("wx_csrf");
    if (token) headers.set("X-CSRF-Token", token);
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...opts,
    method,
    headers,
    credentials: "include",
  });

  if (resp.status === 204) return undefined as T;

  let data: unknown = null;
  const text = await resp.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!resp.ok) {
    const own = !!data && typeof data === "object" && "detail" in (data as object);
    const detail = own ? (data as { detail: unknown }).detail : data;
    // German like every text of the server (SERVER_LANG).
    const message =
      typeof detail === "string" ? detail : `Fehler ${resp.status}`;
    throw new ApiError(resp.status, message, detail, resp.headers.get("X-Reason"), own);
  }
  return data as T;
}

export const api = {
  branding: () => req<import("./branding").Branding>("/branding"),
  authConfig: () => req<AuthConfig>("/auth/config"),
  me: () => req<Me>("/auth/me"),
  login: (email: string, password: string, totp_code?: string) =>
    req<Me>("/auth/login", { method: "POST", body: JSON.stringify({ email, password, totp_code }) }),
  logout: () => req<{ logout_url: string | null }>("/auth/logout", { method: "POST" }),
  csrf: () => req<{ csrf_token: string }>("/auth/csrf"),
  changePassword: (current_password: string, new_password: string) =>
    req<Me>("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),
  totpSetup: () => req<{ secret: string; provisioning_uri: string }>("/auth/totp/setup", { method: "POST" }),
  totpEnable: (password: string, code: string) =>
    req<Me>("/auth/totp/enable", { method: "POST", body: JSON.stringify({ password, code }) }),
  totpDisable: (password: string, code: string) =>
    req<Me>("/auth/totp/disable", { method: "POST", body: JSON.stringify({ password, code }) }),

  // Own data (Art. 15/20): POST issues the link, the browser downloads from it.
  exportMyData: () => req<ExportLink>("/account/export", { method: "POST" }),
  deleteAccount: (body: { email: string; password?: string; totp_code?: string }) =>
    req<AccountDeleted>("/account", { method: "DELETE", body: JSON.stringify(body) }),
  updatePreferences: (prefs: Partial<Preferences>) =>
    req<Preferences>("/account/preferences", { method: "PATCH", body: JSON.stringify(prefs) }),

  capabilities: () => req<Capabilities>("/jobs/capabilities"),
  createUpload: (filename: string) =>
    req<{ upload_url: string; object_key: string; expires_in: number; proxy: boolean }>("/uploads", {
      method: "POST",
      body: JSON.stringify({ filename }),
    }),
  createJob: (payload: Record<string, unknown>) =>
    req<Job>("/jobs", { method: "POST", body: JSON.stringify(payload) }),
  listJobs: (
    opts: { scope?: "own" | "all"; status?: string; limit?: number; offset?: number } = {},
  ) => {
    const p = new URLSearchParams({ scope: opts.scope ?? "own" });
    if (opts.status) p.set("status", opts.status);
    if (opts.limit != null) p.set("limit", String(opts.limit));
    if (opts.offset != null) p.set("offset", String(opts.offset));
    return req<{ jobs: Job[]; total: number }>(`/jobs?${p.toString()}`);
  },
  getJob: (id: string) => req<Job>(`/jobs/${id}`),
  download: (id: string, kind: string) => req<{ url: string }>(`/jobs/${id}/download/${kind}`),
  cancelJob: (id: string) => req<Job>(`/jobs/${id}/cancel`, { method: "POST" }),
  deleteJob: (id: string) => req<void>(`/jobs/${id}`, { method: "DELETE" }),

  adminUsers: () => req<AdminUser[]>("/admin/users"),
  adminUpdateUser: (id: string, patch: { role?: Role; disabled?: boolean }) =>
    req<AdminUser>(`/admin/users/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  // undefined (204) when the account is erased, DeletionPending (202) otherwise.
  adminDeleteUser: (id: string) =>
    req<DeletionPending | undefined>(`/admin/users/${id}`, { method: "DELETE" }),
  adminExportUser: (id: string) => req<ExportLink>(`/admin/users/${id}/export`, { method: "POST" }),
  adminApproveUser: (id: string) => req<AdminUser>(`/admin/users/${id}/approve`, { method: "POST" }),
  adminRejectUser: (id: string) => req<AdminUser>(`/admin/users/${id}/reject`, { method: "POST" }),
  adminPendingCount: () => req<PendingCount>("/admin/users/pending-count"),

  adminSystem: () => req<SystemInfo>("/admin/system"),
  adminSettings: () => req<AdminSettings>("/admin/settings"),
  saveRetention: (retention: RetentionPolicy) =>
    req<AdminSettings>("/admin/settings", { method: "PUT", body: JSON.stringify({ retention }) }),
  savePilotMode: (pilot_mode: boolean) =>
    req<AdminSettings>("/admin/settings", { method: "PUT", body: JSON.stringify({ pilot_mode }) }),
  saveLegalLinks: (links: LegalLinksUpdate) =>
    req<AdminSettings>("/admin/settings", { method: "PUT", body: JSON.stringify(links) }),
  activateRetention: () => req<AdminSettings>("/admin/settings/retention/activate", { method: "POST" }),
  resetRetention: () => req<AdminSettings>("/admin/settings/retention/reset", { method: "POST" }),
  // Read-only: what a run would delete now with these (or the configured) periods.
  previewRetention: (retention?: RetentionPolicy) =>
    req<RetentionPreview>("/admin/settings/retention/preview", {
      method: "POST",
      body: JSON.stringify(retention ? { retention } : {}),
    }),
  requestRetentionRun: () =>
    req<{ run_requested_at: string; effective_mode: RetentionMode }>("/admin/settings/retention/run", {
      method: "POST",
    }),
  retentionRuns: (limit = 20) => req<RetentionRuns>(`/admin/settings/retention/runs?limit=${limit}`),
  retentionLifecycle: () => req<LifecycleStatus>("/admin/settings/retention/lifecycle"),

  privacyPolicy: () => req<PrivacyPolicy>("/privacy/policy"),
};

// Where the SPA sends the browser for an SSO re-authentication (fresh IdP login).
export function reauthLoginUrl(returnTo: string): string {
  const p = new URLSearchParams({ reauth: "1", return_to: returnTo });
  return `${API_BASE}/auth/oidc/login?${p.toString()}`;
}

// A readable message for an API error: FastAPI validation errors (422) carry a
// list of {msg}; the retention rules put their German text there. The password
// rules answer with a list of plain strings.
export function errorText(e: unknown, fallback: string): string {
  if (!(e instanceof ApiError)) return fallback;
  if (Array.isArray(e.detail)) {
    const msgs = e.detail
      .map((d) =>
        typeof d === "string"
          ? d
          : d && typeof d === "object" && "msg" in d
            ? String((d as { msg: unknown }).msg)
            : "",
      )
      .filter(Boolean)
      .map((m) => m.replace(/^Value error, /, ""));
    if (msgs.length) return msgs.join(" ");
  }
  return typeof e.detail === "string" ? e.detail : fallback;
}

// The server writes its messages in German, whatever the interface language
// (ApiError.message included). Where one is shown as is, the element carries
// lang={SERVER_LANG}, so screen readers read it with a German voice and not
// with the English page's (WCAG 3.1.2 Language of Parts).
export const SERVER_LANG = "de";

export interface Message {
  text: string;
  // The text's language when it differs from the page's (undefined: the page's).
  lang?: string;
}

// errorText() with the language of its text. SERVER_LANG only for the server's
// own words: a string detail, or a list of strings (the password rules), of the
// API's JSON {"detail": …}. The {msg} list of a request validation error (422)
// is mostly Pydantic's English ("Field required") with a German rule of ours
// here and there, and a body without a detail is not the server's text (the
// plain-text "Internal Server Error" of an unhandled exception): like the
// fallback, which is in the interface's language, they stay unmarked. Render as
// <div className="alert error" role="alert" lang={m.lang}>{m.text}</div>.
export function errorMessage(e: unknown, fallback: string): Message {
  const text = errorText(e, fallback);
  const detail = e instanceof ApiError && e.serverDetail ? e.detail : null;
  const own =
    typeof detail === "string" || (Array.isArray(detail) && detail.every((d) => typeof d === "string"));
  return own && text !== fallback ? { text, lang: SERVER_LANG } : { text };
}

// PUT the file to object storage. Presigned mode: raw PUT to MinIO (no creds).
// Proxy mode: PUT to the same-origin API (cookie + CSRF header).
export async function uploadToStorage(
  url: string,
  file: File,
  onProgress?: (pct: number) => void,
  proxy = false,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url, true);
    if (proxy) {
      xhr.withCredentials = true;
      const token = getCookie("__Host-csrftoken") || getCookie("wx_csrf");
      if (token) xhr.setRequestHeader("X-CSRF-Token", token);
    }
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300
        ? resolve()
        : reject(new Error(`Upload fehlgeschlagen (${xhr.status})`));
    xhr.onerror = () => reject(new Error("Upload-Netzwerkfehler"));
    xhr.send(file);
  });
}
