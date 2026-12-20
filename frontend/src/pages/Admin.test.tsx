import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AdminUser, Me } from "../api";
import { I18nProvider } from "../i18n";
import { adminSettings, json, NO_RULES, NO_RUNS } from "../test/retentionFixtures";
import { systemInfo } from "../test/systemFixtures";
import Admin from "./Admin";

const { me } = vi.hoisted(() => ({
  me: {
    id: "admin-1",
    email: "admin@example.com",
    display_name: null,
    role: "admin",
    auth_method: "local",
    must_change_password: false,
    totp_enabled: true,
  } as Me,
}));

vi.mock("../auth", () => ({ useAuth: () => ({ me, setMe: vi.fn() }) }));
const nav = vi.hoisted(() => ({ goTo: vi.fn(), startDownload: vi.fn() }));
vi.mock("../navigation", () => nav);

function user(over: Partial<AdminUser>): AdminUser {
  return {
    id: "u",
    email: "user@example.com",
    display_name: null,
    role: "user",
    identity_provider: "local",
    disabled: false,
    totp_enabled: false,
    created_at: "2026-11-01T10:00:00Z",
    last_login_at: null,
    last_activity_at: "2026-11-01T10:00:00Z",
    deletion_pending: false,
    deletion_requested_at: null,
    ...over,
  };
}

let users: AdminUser[] = [];
let deleteResponse: Response;
const calls: { method: string; path: string }[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  calls.length = 0;
  users = [
    user({ id: "admin-1", email: "admin@example.com", role: "admin" }),
    user({ id: "u-sso", email: "sso@example.com", identity_provider: "keycloak" }),
    user({
      id: "u-pending",
      email: "leaving@example.com",
      disabled: true,
      deletion_pending: true,
      deletion_requested_at: "2026-12-01T10:00:00Z",
    }),
  ];
  deleteResponse = new Response(null, { status: 204 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      calls.push({ method, path });
      if (method === "DELETE") return deleteResponse;
      if (path.endsWith("/export")) return json({ url: `/api${path}/tok`, expires_in: 60 });
      if (path === "/admin/system") return json(systemInfo());
      if (path === "/admin/settings") return json(adminSettings());
      if (path.startsWith("/admin/settings/retention/runs")) return json(NO_RUNS);
      if (path === "/admin/settings/retention/lifecycle") return json(NO_RULES);
      return json(users);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderAdmin() {
  render(
    <I18nProvider>
      <Admin />
    </I18nProvider>,
  );
}

describe("Admin: account deletion", () => {
  it("marks accounts being deleted and offers no way to enable them", async () => {
    renderAdmin();
    const row = (await screen.findByText("leaving@example.com")).closest("tr")!;
    expect(within(row).getByText("Löschung läuft")).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Aktivieren" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Zu Admin" })).toBeNull();
    expect(within(row).getByRole("button", { name: "Löschung erneut versuchen" })).toBeInTheDocument();
  });

  it("warns that an SSO account can come back, and reports a pending deletion", async () => {
    const confirm = vi.fn((_message?: string) => true);
    vi.stubGlobal("confirm", confirm);
    deleteResponse = new Response(JSON.stringify({ status: "pending", reason: "active_jobs" }), {
      status: 202,
    });
    renderAdmin();
    const row = (await screen.findByText("sso@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Löschen" }));

    const text = String(confirm.mock.calls[0]?.[0] ?? "");
    expect(text).toContain("sso@example.com");
    expect(text).toContain("Identitätsanbieter");
    await waitFor(() => expect(screen.getByText(/laufende Aufträge werden abgebrochen/)).toBeInTheDocument());
    expect(calls).toContainEqual({ method: "DELETE", path: "/admin/users/u-sso" });
  });

  it("does not delete without confirmation, and has no SSO note for local accounts", async () => {
    const confirm = vi.fn((_message?: string) => false);
    vi.stubGlobal("confirm", confirm);
    users.push(user({ id: "u-local", email: "local@example.com" }));
    renderAdmin();
    const row = (await screen.findByText("local@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Löschen" }));
    expect(String(confirm.mock.calls[0]?.[0])).not.toContain("Identitätsanbieter");
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  });

  it("asks to retry when storage was unavailable", async () => {
    vi.stubGlobal("confirm", vi.fn(() => true));
    deleteResponse = new Response(JSON.stringify({ status: "pending", reason: "storage" }), { status: 202 });
    renderAdmin();
    const row = (await screen.findByText("leaving@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Löschung erneut versuchen" }));
    await waitFor(() => expect(screen.getByText(/noch nicht abgeschlossen/)).toBeInTheDocument());
  });
});

describe("Admin: retention", () => {
  it("shows when an inactive account would be erased, and the retention card", async () => {
    users.push(
      user({ id: "u-idle", email: "idle@example.com", inactive_deletion_at: "2027-02-01T10:00:00Z" }),
    );
    renderAdmin();
    const row = (await screen.findByText("idle@example.com")).closest("tr")!;
    const date = new Date("2027-02-01T10:00:00Z").toLocaleDateString("de");
    expect(within(row).getByText(`Wird ab ${date} gelöscht, falls keine Anmeldung erfolgt`)).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Aufbewahrung & Löschung" })).toBeInTheDocument();
  });
});

describe("Admin: data export", () => {
  it("downloads the export of any account, also one being deleted", async () => {
    nav.startDownload.mockReset();
    renderAdmin();
    const row = (await screen.findByText("leaving@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Daten exportieren" }));
    await waitFor(() =>
      expect(nav.startDownload).toHaveBeenCalledWith("/api/admin/users/u-pending/export/tok"),
    );
    expect(calls).toContainEqual({ method: "POST", path: "/admin/users/u-pending/export" });
    expect(screen.getByText("Der Export für leaving@example.com wird heruntergeladen.")).toBeInTheDocument();
  });
});

describe("Admin: pilot mode approvals", () => {
  beforeEach(() => {
    users.push(
      user({ id: "u-wait", email: "wait@example.com", identity_provider: "keycloak", approval_status: "pending" }),
      user({ id: "u-wait2", email: "wait2@example.com", identity_provider: "keycloak", approval_status: "pending" }),
      user({
        id: "u-no",
        email: "no@example.com",
        identity_provider: "keycloak",
        approval_status: "rejected",
        disabled: true,
      }),
    );
  });

  it("counts waiting accounts and filters to them", async () => {
    renderAdmin();
    expect(await screen.findByText("2 warten auf Freigabe")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Freigabe ausstehend (2)" }));
    expect(screen.getByText("wait@example.com")).toBeInTheDocument();
    expect(screen.getByText("wait2@example.com")).toBeInTheDocument();
    expect(screen.queryByText("sso@example.com")).toBeNull();
    expect(screen.queryByText("no@example.com")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Alle (6)" }));
    expect(screen.getByText("no@example.com")).toBeInTheDocument();
  });

  it("approves a waiting account", async () => {
    renderAdmin();
    const row = (await screen.findByText("wait@example.com")).closest("tr")!;
    expect(within(row).getByText("Freigabe ausstehend")).toBeInTheDocument();
    // Approve or reject, not enable/disable.
    expect(within(row).queryByRole("button", { name: "Deaktivieren" })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Freigeben" }));
    await waitFor(() => expect(screen.getByText("wait@example.com ist freigegeben.")).toBeInTheDocument());
    expect(calls).toContainEqual({ method: "POST", path: "/admin/users/u-wait/approve" });
  });

  it("rejects only after confirmation", async () => {
    const confirm = vi.fn((_message?: string) => false);
    vi.stubGlobal("confirm", confirm);
    renderAdmin();
    const row = (await screen.findByText("wait2@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Ablehnen" }));
    expect(String(confirm.mock.calls[0]?.[0])).toContain("wait2@example.com");
    expect(calls.some((c) => c.path.endsWith("/reject"))).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(within(row).getByRole("button", { name: "Ablehnen" }));
    await waitFor(() =>
      expect(screen.getByText("wait2@example.com wurde abgelehnt und deaktiviert.")).toBeInTheDocument(),
    );
    expect(calls).toContainEqual({ method: "POST", path: "/admin/users/u-wait2/reject" });
  });

  it("offers a rejected account only approval, not plain activation", async () => {
    renderAdmin();
    const row = (await screen.findByText("no@example.com")).closest("tr")!;
    expect(within(row).getByText("abgelehnt")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Freigeben" })).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Aktivieren" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Ablehnen" })).toBeNull();
  });

  it("shows no counter or filter while nobody waits", async () => {
    users.splice(0, users.length, user({ id: "admin-1", email: "admin@example.com", role: "admin" }));
    renderAdmin();
    await screen.findByText("admin@example.com");
    expect(screen.queryByRole("button", { name: /Freigabe ausstehend/ })).toBeNull();
    expect(screen.queryByText(/warten auf Freigabe/)).toBeNull();
  });

  it("lists the pilot mode card", async () => {
    renderAdmin();
    expect(await screen.findByRole("heading", { name: "Pilotbetrieb" })).toBeInTheDocument();
  });
});

describe("Admin: system", () => {
  it("lists the system card with the running version", async () => {
    renderAdmin();
    expect(await screen.findByRole("heading", { name: "System" })).toBeInTheDocument();
    expect(await screen.findByText("0.3.0")).toBeInTheDocument();
    expect(calls).toContainEqual({ method: "GET", path: "/admin/system" });
  });
});

describe("Admin: legal links", () => {
  it("lists the legal links card between pilot mode and retention", async () => {
    renderAdmin();
    expect(await screen.findByRole("heading", { name: "Rechtliche Links" })).toBeInTheDocument();
    const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(titles.indexOf("Rechtliche Links")).toBe(titles.indexOf("Pilotbetrieb") + 1);
    expect(titles.indexOf("Aufbewahrung & Löschung")).toBe(titles.indexOf("Rechtliche Links") + 1);
  });
});
