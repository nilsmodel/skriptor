import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, API_BASE, ApiError, errorMessage, errorText, reauthLoginUrl, SERVER_LANG, uploadToStorage } from "./api";
import { json, POLICY } from "./test/retentionFixtures";

interface Sent {
  url: string;
  method: string;
  headers: Headers;
  body: unknown;
  credentials: RequestCredentials | undefined;
}

let sent: Sent[];
let reply: () => Response;

// The CSRF cookies are __Host- cookies (Secure), which jsdom does not store for its
// http:// test origin; the cookie string is stubbed instead.
function setCookies(value: string | null) {
  if (value === null) {
    delete (document as unknown as Record<string, unknown>).cookie;
    return;
  }
  Object.defineProperty(document, "cookie", { configurable: true, get: () => value });
}

beforeEach(() => {
  sent = [];
  reply = () => json({ ok: true });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      sent.push({
        url,
        method: init.method as string,
        headers: init.headers as Headers,
        body: init.body === undefined ? undefined : JSON.parse(init.body as string),
        credentials: init.credentials,
      });
      return reply();
    }),
  );
});

afterEach(() => {
  setCookies(null);
  vi.unstubAllGlobals();
});

describe("requests", () => {
  it("live under the deploy base and carry the session cookie", async () => {
    expect(API_BASE).toBe("/api");
    reply = () => json({ id: "u1" });
    await expect(api.me()).resolves.toEqual({ id: "u1" });
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toBe("/api/auth/me");
    expect(sent[0].method).toBe("GET");
    expect(sent[0].credentials).toBe("include");
  });

  it("send no CSRF token and no content type with a read", async () => {
    setCookies("__Host-csrftoken=tok-a; wx_csrf=tok-b");
    await api.capabilities();
    expect(sent[0].headers.has("X-CSRF-Token")).toBe(false);
    expect(sent[0].headers.has("Content-Type")).toBe(false);
  });

  it("echo the __Host- CSRF cookie with a change, before the subpath cookie", async () => {
    setCookies("wx_csrf=tok-b; __Host-csrftoken=tok-a");
    await api.login("a@example.com", "pw");
    expect(sent[0].method).toBe("POST");
    expect(sent[0].headers.get("X-CSRF-Token")).toBe("tok-a");
    expect(sent[0].headers.get("Content-Type")).toBe("application/json");
    expect(sent[0].body).toEqual({ email: "a@example.com", password: "pw" });
  });

  it("fall back to the subpath CSRF cookie and decode it", async () => {
    // A cookie that only ends in the name is not the one.
    setCookies("my_wx_csrf=wrong; wx_csrf=tok%20b");
    await api.cancelJob("job-1");
    expect(sent[0].headers.get("X-CSRF-Token")).toBe("tok b");
    // No body: no content type either.
    expect(sent[0].headers.has("Content-Type")).toBe(false);
  });

  // Every method that changes state needs the token, or the API answers 403.
  it.each([
    ["DELETE", () => api.deleteJob("job-1")],
    ["PUT", () => api.savePilotMode(true)],
    ["PATCH", () => api.updatePreferences({ notify_on_completion: true })],
  ] as const)("echo the CSRF cookie with a %s as well", async (method, call) => {
    setCookies("__Host-csrftoken=tok-a");
    await call();
    expect(sent[0].method).toBe(method);
    expect(sent[0].headers.get("X-CSRF-Token")).toBe("tok-a");
  });

  it("send a change without a token when there is no CSRF cookie", async () => {
    setCookies("other=1");
    await api.deleteJob("job-1");
    expect(sent[0].method).toBe("DELETE");
    expect(sent[0].headers.has("X-CSRF-Token")).toBe(false);
  });
});

describe("responses", () => {
  it("are undefined for 204 No Content", async () => {
    reply = () => new Response(null, { status: 204 });
    await expect(api.adminDeleteUser("u1")).resolves.toBeUndefined();
  });

  it("are null for an empty body and the text for a body that is not JSON", async () => {
    reply = () => new Response("", { status: 200 });
    await expect(api.csrf()).resolves.toBeNull();
    reply = () => new Response("plain words", { status: 200 });
    await expect(api.csrf()).resolves.toBe("plain words");
  });

  it("turn an error's string detail into the message, with status and X-Reason", async () => {
    reply = () =>
      new Response(JSON.stringify({ detail: "Zu viele Versuche" }), {
        status: 429,
        headers: { "X-Reason": "rate_limited" },
      });
    const err = await api.login("a@example.com", "pw").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({
      status: 429,
      message: "Zu viele Versuche",
      detail: "Zu viele Versuche",
      reason: "rate_limited",
      serverDetail: true,
    });
  });

  it("keep a structured detail and name the status in the message", async () => {
    const detail = [{ loc: ["body", "retention"], msg: "Value error, too short" }];
    reply = () => json({ detail }, 422);
    await expect(api.saveRetention(POLICY)).rejects.toMatchObject({
      status: 422,
      message: "Fehler 422",
      detail,
      reason: null,
      serverDetail: true,
    });
  });

  // Such a body is not one of the server's own (German) texts.
  it("use the whole body as detail when it has no detail field", async () => {
    reply = () => json({ error: "boom" }, 500);
    await expect(api.adminUsers()).rejects.toMatchObject({
      message: "Fehler 500",
      detail: { error: "boom" },
      serverDetail: false,
    });
    reply = () => new Response("Bad Gateway", { status: 502 });
    await expect(api.adminUsers()).rejects.toMatchObject({
      message: "Bad Gateway",
      detail: "Bad Gateway",
      serverDetail: false,
    });
    reply = () => new Response("", { status: 503 });
    await expect(api.adminUsers()).rejects.toMatchObject({
      status: 503,
      message: "Fehler 503",
      detail: null,
      serverDetail: false,
    });
  });
});

describe("endpoints", () => {
  // [name, method, path, call, JSON body sent]
  const calls: [string, string, string, () => Promise<unknown>, unknown?][] = [
    ["branding", "GET", "/branding", () => api.branding()],
    ["authConfig", "GET", "/auth/config", () => api.authConfig()],
    ["login with code", "POST", "/auth/login", () => api.login("a@example.com", "pw", "123456"),
      { email: "a@example.com", password: "pw", totp_code: "123456" }],
    ["logout", "POST", "/auth/logout", () => api.logout()],
    ["csrf", "GET", "/auth/csrf", () => api.csrf()],
    ["changePassword", "POST", "/auth/change-password", () => api.changePassword("old", "new"),
      { current_password: "old", new_password: "new" }],
    ["totpSetup", "POST", "/auth/totp/setup", () => api.totpSetup()],
    ["totpEnable", "POST", "/auth/totp/enable", () => api.totpEnable("pw", "111111"),
      { password: "pw", code: "111111" }],
    ["totpDisable", "POST", "/auth/totp/disable", () => api.totpDisable("pw", "222222"),
      { password: "pw", code: "222222" }],
    ["exportMyData", "POST", "/account/export", () => api.exportMyData()],
    ["deleteAccount", "DELETE", "/account", () => api.deleteAccount({ email: "a@example.com" }),
      { email: "a@example.com" }],
    ["updatePreferences", "PATCH", "/account/preferences",
      () => api.updatePreferences({ notify_on_completion: true }), { notify_on_completion: true }],
    ["capabilities", "GET", "/jobs/capabilities", () => api.capabilities()],
    ["createUpload", "POST", "/uploads", () => api.createUpload("talk.wav"), { filename: "talk.wav" }],
    ["createJob", "POST", "/jobs", () => api.createJob({ object_key: "k", model: "base" }),
      { object_key: "k", model: "base" }],
    ["listJobs default", "GET", "/jobs?scope=own", () => api.listJobs()],
    ["listJobs filtered", "GET", "/jobs?scope=all&status=failed&limit=0&offset=40",
      () => api.listJobs({ scope: "all", status: "failed", limit: 0, offset: 40 })],
    ["getJob", "GET", "/jobs/job-1", () => api.getJob("job-1")],
    ["download", "GET", "/jobs/job-1/download/srt", () => api.download("job-1", "srt")],
    ["adminUpdateUser", "PATCH", "/admin/users/u1", () => api.adminUpdateUser("u1", { role: "admin" }),
      { role: "admin" }],
    ["adminExportUser", "POST", "/admin/users/u1/export", () => api.adminExportUser("u1")],
    ["adminApproveUser", "POST", "/admin/users/u1/approve", () => api.adminApproveUser("u1")],
    ["adminRejectUser", "POST", "/admin/users/u1/reject", () => api.adminRejectUser("u1")],
    ["adminPendingCount", "GET", "/admin/users/pending-count", () => api.adminPendingCount()],
    ["adminSettings", "GET", "/admin/settings", () => api.adminSettings()],
    ["saveRetention", "PUT", "/admin/settings", () => api.saveRetention(POLICY), { retention: POLICY }],
    ["savePilotMode", "PUT", "/admin/settings", () => api.savePilotMode(true), { pilot_mode: true }],
    ["activateRetention", "POST", "/admin/settings/retention/activate", () => api.activateRetention()],
    ["resetRetention", "POST", "/admin/settings/retention/reset", () => api.resetRetention()],
    ["previewRetention configured", "POST", "/admin/settings/retention/preview", () => api.previewRetention(),
      {}],
    ["previewRetention draft", "POST", "/admin/settings/retention/preview", () => api.previewRetention(POLICY),
      { retention: POLICY }],
    ["requestRetentionRun", "POST", "/admin/settings/retention/run", () => api.requestRetentionRun()],
    ["retentionRuns default", "GET", "/admin/settings/retention/runs?limit=20", () => api.retentionRuns()],
    ["retentionRuns limit", "GET", "/admin/settings/retention/runs?limit=5", () => api.retentionRuns(5)],
    ["retentionLifecycle", "GET", "/admin/settings/retention/lifecycle", () => api.retentionLifecycle()],
    ["privacyPolicy", "GET", "/privacy/policy", () => api.privacyPolicy()],
  ];

  it.each(calls)("%s: %s %s", async (_name, method, path, call, body) => {
    await call();
    expect(sent).toHaveLength(1);
    expect(sent[0].method).toBe(method);
    expect(sent[0].url).toBe(`/api${path}`);
    expect(sent[0].body).toEqual(body);
  });
});

describe("reauthLoginUrl", () => {
  it("asks the identity provider for a fresh sign-in and returns to the page", () => {
    const url = new URL(reauthLoginUrl("/account?tab=privacy"), "http://app.test");
    expect(url.pathname).toBe("/api/auth/oidc/login");
    expect(url.searchParams.get("reauth")).toBe("1");
    expect(url.searchParams.get("return_to")).toBe("/account?tab=privacy");
  });
});

describe("errorText", () => {
  const apiError = (detail: unknown) => new ApiError(422, "Fehler 422", detail, null);

  it("falls back for errors that did not come from the API", () => {
    expect(errorText(new Error("network down"), "fallback")).toBe("fallback");
    expect(errorText("nope", "fallback")).toBe("fallback");
  });

  it("joins the messages of a validation error without pydantic's prefix", () => {
    const detail = [{ msg: "Value error, too short" }, null, { loc: ["x"] }, { msg: "not a number" }];
    expect(errorText(apiError(detail), "fallback")).toBe("too short not a number");
  });

  it("joins a list of plain messages (the password rules)", () => {
    expect(errorText(apiError(["Too short.", "", "Found in a data breach."]), "fallback")).toBe(
      "Too short. Found in a data breach.",
    );
  });

  it("falls back for a validation error without messages", () => {
    expect(errorText(apiError([{ loc: ["x"] }, { msg: "" }]), "fallback")).toBe("fallback");
  });

  it("uses a string detail and falls back for any other detail", () => {
    expect(errorText(apiError("Konto gesperrt"), "fallback")).toBe("Konto gesperrt");
    expect(errorText(apiError({ code: 1 }), "fallback")).toBe("fallback");
    expect(errorText(apiError(null), "fallback")).toBe("fallback");
  });
});

// The server's messages are German in an English interface too: they carry
// their language, so screen readers do not read them with an English voice.
describe("errorMessage", () => {
  const apiError = (detail: unknown) => new ApiError(400, "Fehler 400", detail, null, true);

  it("marks the server's own words as German", () => {
    expect(SERVER_LANG).toBe("de");
    expect(errorMessage(apiError("Passwort ist falsch"), "Unexpected error")).toEqual({
      text: "Passwort ist falsch",
      lang: "de",
    });
    // The password rules.
    expect(errorMessage(apiError(["Passwort zu kurz.", "Passwort geleakt."]), "Unexpected error")).toEqual({
      text: "Passwort zu kurz. Passwort geleakt.",
      lang: "de",
    });
  });

  // Request validation mixes Pydantic's English messages with German rules.
  it("leaves the messages of a validation error unmarked", () => {
    const detail = [{ type: "string_too_short", msg: "String should have at least 6 characters" }];
    expect(errorMessage(apiError(detail), "Unexpected error")).toEqual({
      text: "String should have at least 6 characters",
    });
    expect(errorMessage(apiError(["Zu kurz.", { msg: "Field required" }]), "Unexpected error")).toEqual({
      text: "Zu kurz. Field required",
    });
  });

  // Starlette answers an unhandled exception in English plain text.
  it("leaves a body without the API's detail unmarked", async () => {
    reply = () => new Response("Internal Server Error", { status: 500 });
    const err = await api.adminUsers().catch((e: unknown) => e);
    expect(errorMessage(err, "Unexpected error")).toEqual({ text: "Internal Server Error" });
  });

  it("leaves the translated fallback in the page's language", () => {
    expect(errorMessage(new Error("network down"), "Unexpected error")).toEqual({ text: "Unexpected error" });
    expect(errorMessage(apiError({ code: 1 }), "Unexpected error")).toEqual({ text: "Unexpected error" });
    expect(errorMessage(apiError(null), "Unexpected error")).toEqual({ text: "Unexpected error" });
    expect(errorMessage(apiError([""]), "Unexpected error")).toEqual({ text: "Unexpected error" });
  });
});

class FakeXhr {
  static last: FakeXhr;
  opened: unknown[] = [];
  headers: Record<string, string> = {};
  withCredentials = false;
  status = 0;
  sentBody: unknown = undefined;
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = {
    onprogress: null,
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeXhr.last = this;
  }
  open(...args: unknown[]) {
    this.opened = args;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send(body: unknown) {
    this.sentBody = body;
  }
  finish(status: number) {
    this.status = status;
    this.onload?.();
  }
}

describe("uploadToStorage", () => {
  const file = new File(["RIFF"], "talk.wav", { type: "audio/wav" });

  beforeEach(() => vi.stubGlobal("XMLHttpRequest", FakeXhr));

  it("PUTs the file to a presigned URL without credentials and reports progress", async () => {
    setCookies("__Host-csrftoken=tok-a");
    const progress: number[] = [];
    const done = uploadToStorage("https://storage.example.com/up?sig=x", file, (p) => progress.push(p));
    const xhr = FakeXhr.last;
    expect(xhr.opened).toEqual(["PUT", "https://storage.example.com/up?sig=x", true]);
    expect(xhr.withCredentials).toBe(false);
    expect(xhr.headers).toEqual({});
    expect(xhr.sentBody).toBe(file);

    xhr.upload.onprogress!({ lengthComputable: true, loaded: 1, total: 3 });
    xhr.upload.onprogress!({ lengthComputable: false, loaded: 2, total: 0 });
    xhr.upload.onprogress!({ lengthComputable: true, loaded: 3, total: 3 });
    expect(progress).toEqual([33, 100]);

    xhr.finish(200);
    await expect(done).resolves.toBeUndefined();
  });

  it("sends the session cookie and the CSRF token through the API proxy", async () => {
    setCookies("wx_csrf=tok-b");
    const done = uploadToStorage("/api/uploads/k", file, undefined, true);
    const xhr = FakeXhr.last;
    expect(xhr.withCredentials).toBe(true);
    expect(xhr.headers).toEqual({ "X-CSRF-Token": "tok-b" });
    // Progress without a listener is ignored.
    xhr.upload.onprogress!({ lengthComputable: true, loaded: 1, total: 2 });
    xhr.finish(204);
    await expect(done).resolves.toBeUndefined();
  });

  it("prefers the __Host- CSRF cookie to the subpath one through the proxy", async () => {
    setCookies("wx_csrf=tok-b; __Host-csrftoken=tok-a");
    const done = uploadToStorage("/api/uploads/k", file, undefined, true);
    expect(FakeXhr.last.headers).toEqual({ "X-CSRF-Token": "tok-a" });
    FakeXhr.last.finish(204);
    await expect(done).resolves.toBeUndefined();
  });

  it("sends no CSRF header through the proxy without a CSRF cookie", async () => {
    const done = uploadToStorage("/api/uploads/k", file, undefined, true);
    expect(FakeXhr.last.withCredentials).toBe(true);
    expect(FakeXhr.last.headers).toEqual({});
    FakeXhr.last.finish(201);
    await expect(done).resolves.toBeUndefined();
  });

  it("fails on a status outside 2xx, naming it", async () => {
    const forbidden = uploadToStorage("/u", file);
    FakeXhr.last.finish(403);
    await expect(forbidden).rejects.toThrow("Upload fehlgeschlagen (403)");
    const lastSuccess = uploadToStorage("/u", file);
    FakeXhr.last.finish(299);
    await expect(lastSuccess).resolves.toBeUndefined();
    const firstRedirect = uploadToStorage("/u", file);
    FakeXhr.last.finish(300);
    await expect(firstRedirect).rejects.toThrow("Upload fehlgeschlagen (300)");
    const redirected = uploadToStorage("/u", file);
    FakeXhr.last.finish(301);
    await expect(redirected).rejects.toThrow("Upload fehlgeschlagen (301)");
    const informational = uploadToStorage("/u", file);
    FakeXhr.last.finish(199);
    await expect(informational).rejects.toThrow("Upload fehlgeschlagen (199)");
  });

  it("fails on a network error", async () => {
    const done = uploadToStorage("/u", file);
    FakeXhr.last.onerror!();
    await expect(done).rejects.toThrow("Upload-Netzwerkfehler");
  });
});
