// Typed API client. Same-origin (BFF); credentials are the opaque session cookie.
// CSRF: echo the readable __Host-csrftoken cookie in the X-CSRF-Token header.

export type Role = "user" | "admin";

export interface Me {
  id: string;
  email: string;
  display_name: string | null;
  role: Role;
  auth_method: string;
  must_change_password: boolean;
  totp_enabled: boolean;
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
}

// 202 of DELETE /admin/users/{id}: the account is locked out, the rest follows.
export interface DeletionPending {
  status: "pending";
  reason: "active_jobs" | "storage" | "last_admin" | "busy" | null;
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
  constructor(status: number, message: string, detail: unknown, reason: string | null) {
    super(message);
    this.status = status;
    this.detail = detail;
    this.reason = reason;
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
    const detail =
      data && typeof data === "object" && "detail" in (data as object)
        ? (data as { detail: unknown }).detail
        : data;
    const message =
      typeof detail === "string" ? detail : `Fehler ${resp.status}`;
    throw new ApiError(resp.status, message, detail, resp.headers.get("X-Reason"));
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
};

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
