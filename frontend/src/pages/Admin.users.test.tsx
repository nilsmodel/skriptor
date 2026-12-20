import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AdminUser, AuthConfig, Me } from "../api";
import { PENDING_EVENT } from "../approval";
import { I18nProvider } from "../i18n";
import { adminSettings, json, NO_RULES, NO_RUNS } from "../test/retentionFixtures";
import { systemInfo } from "../test/systemFixtures";
import Admin from "./Admin";

const auth = vi.hoisted(() => ({
  me: {
    id: "admin-1",
    email: "admin@example.com",
    display_name: null,
    role: "admin",
    auth_method: "local",
    must_change_password: false,
    totp_enabled: true,
  } as Me,
  config: null as AuthConfig | null,
}));
vi.mock("../auth", () => ({ useAuth: () => ({ me: auth.me, config: auth.config, setMe: vi.fn() }) }));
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

let users: AdminUser[];
const calls: { method: string; path: string; body: unknown }[] = [];
// Answers for /admin/users/... other than the list (PATCH, POST, DELETE).
let action: () => Promise<Response>;
let listAnswer: () => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  calls.length = 0;
  auth.config = null;
  nav.startDownload.mockReset();
  users = [
    user({ id: "admin-1", email: "admin@example.com", role: "admin", totp_enabled: true }),
    user({ id: "u-local", email: "local@example.com" }),
  ];
  action = async () => json(user({}));
  listAnswer = async () => json(users);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      calls.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : null });
      if (path === "/admin/system") return json(systemInfo());
      if (path === "/admin/settings") return json(adminSettings());
      if (path.startsWith("/admin/settings/retention/runs")) return json(NO_RUNS);
      if (path === "/admin/settings/retention/lifecycle") return json(NO_RULES);
      if (path === "/admin/users" && method === "GET") return listAnswer();
      return action();
    }),
  );
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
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

const row = async (email: string) => (await screen.findByText(email)).closest("tr") as HTMLElement;
const listLoads = () => calls.filter((c) => c.method === "GET" && c.path === "/admin/users").length;
const failure = async () => {
  throw new TypeError("Failed to fetch");
};

describe("Admin: user list", () => {
  it("marks the own account, which cannot be deleted, and shows 2FA", async () => {
    renderAdmin();
    const own = await row("admin@example.com");
    expect(within(own).getByText("(you)")).toBeInTheDocument();
    expect(within(own).getByText("Admin", { selector: ".badge" })).toBeInTheDocument();
    expect(within(own).getByText("✓")).toBeInTheDocument();
    expect(within(own).queryByRole("button", { name: "Delete" })).toBeNull();

    const other = await row("local@example.com");
    expect(within(other).getByText("—", { selector: '[data-label="2FA"]' })).toBeInTheDocument();
    expect(within(other).getByText("Local")).toBeInTheDocument();
    expect(within(other).getByRole("button", { name: "Delete" })).toBeInTheDocument();
  });

  it("shows the server's message, in German, when the list cannot be loaded", async () => {
    listAnswer = async () => json({ detail: "Adminrechte erforderlich" }, 403);
    renderAdmin();
    const alert = await screen.findByText("Adminrechte erforderlich");
    expect(alert).toHaveClass("alert", "error");
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
  });

  it("shows a generic error when the list cannot be reached", async () => {
    listAnswer = failure;
    renderAdmin();
    const alert = await screen.findByText("Failed to load.");
    expect(alert).toHaveClass("alert", "error");
    expect(alert).not.toHaveAttribute("lang");
  });

  it("opens the waiting accounts from the admins' mail link, also when none is left", async () => {
    window.history.replaceState(null, "", "/admin?approval=pending");
    renderAdmin();
    expect(await screen.findByText("No account is awaiting approval.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
    // The filter stays reachable to get back to all accounts.
    expect(screen.getByRole("button", { name: "Awaiting approval (0)" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "All (2)" }));
    expect(await screen.findByText("local@example.com")).toBeInTheDocument();
  });

  it("counts a single waiting account in the singular", async () => {
    users.push(user({ id: "u-wait", email: "wait@example.com", identity_provider: "keycloak", approval_status: "pending" }));
    renderAdmin();
    expect(await screen.findByText("1 awaiting approval")).toBeInTheDocument();
  });

  it("tells the pilot mode card whether SSO is set up", async () => {
    auth.config = { oidc_enabled: false, oidc_display_name: "", local_login_enabled: true };
    renderAdmin();
    expect(await screen.findByText(/Single sign-on is not set up/)).toBeInTheDocument();
  });
});

describe("Admin: approval count", () => {
  // What the user management tells the navigation's badge (App.tsx listens).
  const announced: number[] = [];
  const onAnnounce = (e: Event) => announced.push((e as CustomEvent<number>).detail);

  beforeEach(() => {
    announced.length = 0;
    window.addEventListener(PENDING_EVENT, onAnnounce);
    // One waiting account; two the API no longer counts, because they are being deleted.
    users.push(
      user({ id: "u-wait", email: "wait@example.com", approval_status: "pending" }),
      user({ id: "u-going", email: "going@example.com", approval_status: "pending", deletion_pending: true }),
      user({
        id: "u-gone",
        email: "gone@example.com",
        approval_status: "rejected",
        disabled: true,
        deletion_pending: true,
      }),
    );
  });

  afterEach(() => window.removeEventListener(PENDING_EVENT, onAnnounce));

  it("counts and filters only waiting accounts that are not being deleted", async () => {
    renderAdmin();
    expect(await screen.findByText("1 awaiting approval")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Awaiting approval (1)" }));
    expect(screen.getByText("wait@example.com")).toBeInTheDocument();
    expect(screen.queryByText("going@example.com")).toBeNull();
    expect(screen.queryByText("local@example.com")).toBeNull();
  });

  it("offers no approval or rejection for an account being deleted", async () => {
    renderAdmin();
    for (const email of ["going@example.com", "gone@example.com"]) {
      const deleting = await row(email);
      expect(within(deleting).getByText("Deletion in progress")).toBeInTheDocument();
      expect(within(deleting).queryByRole("button", { name: "Approve" })).toBeNull();
      expect(within(deleting).queryByRole("button", { name: "Reject" })).toBeNull();
    }
    expect(within(await row("wait@example.com")).getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  it("announces the waiting count to the navigation after every load", async () => {
    renderAdmin();
    await waitFor(() => expect(announced).toEqual([1]));

    // After the approval the list comes back without a waiting account.
    action = async () => {
      users = users.map((u) => (u.id === "u-wait" ? { ...u, approval_status: "approved" } : u));
      return json(users.find((u) => u.id === "u-wait"));
    };
    fireEvent.click(within(await row("wait@example.com")).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(announced).toEqual([1, 0]));
    expect(listLoads()).toBe(2);
  });
});

describe("Admin: roles and activation", () => {
  it("makes a local user an admin and an admin a user", async () => {
    users.push(user({ id: "u-admin2", email: "admin2@example.com", role: "admin" }));
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "To admin" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ method: "PATCH", path: "/admin/users/u-local", body: { role: "admin" } }),
    );
    fireEvent.click(within(await row("admin2@example.com")).getByRole("button", { name: "To user" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ method: "PATCH", path: "/admin/users/u-admin2", body: { role: "user" } }),
    );
    // Each change reloads the list.
    await waitFor(() => expect(listLoads()).toBe(3));
  });

  it("deactivates an active account and activates a disabled one", async () => {
    users.push(user({ id: "u-off", email: "off@example.com", disabled: true }));
    renderAdmin();
    const off = await row("off@example.com");
    expect(within(off).getByText("disabled")).toHaveClass("badge", "failed");

    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Deactivate" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ method: "PATCH", path: "/admin/users/u-local", body: { disabled: true } }),
    );
    fireEvent.click(within(off).getByRole("button", { name: "Activate" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ method: "PATCH", path: "/admin/users/u-off", body: { disabled: false } }),
    );
  });

  it("shows the server's message when a change is refused", async () => {
    action = async () => json({ detail: "The last admin cannot be demoted" }, 409);
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "To admin" }));
    expect(await screen.findByText("The last admin cannot be demoted")).toHaveClass("alert", "error");
    expect(listLoads()).toBe(1);
  });

  it("shows a generic error when a change cannot be sent", async () => {
    action = failure;
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Deactivate" }));
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
  });
});

describe("Admin: deletion and export errors", () => {
  beforeEach(() => {
    vi.stubGlobal("confirm", vi.fn(() => true));
  });

  it("deletes an account and reloads the list without a notice", async () => {
    action = async () => new Response(null, { status: 204 });
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(listLoads()).toBe(2));
    expect(calls).toContainEqual({ method: "DELETE", path: "/admin/users/u-local", body: null });
    expect(document.querySelector(".alert")).toBeNull();
  });

  it("shows the server's message when a deletion is refused", async () => {
    action = async () => json({ detail: "Deletion already in progress" }, 409);
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Deletion already in progress")).toHaveClass("alert", "error");
  });

  it("shows a generic error when a deletion cannot be sent", async () => {
    action = failure;
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
  });

  it("shows the server's message when an export is refused", async () => {
    action = async () => json({ detail: "Export limit reached" }, 429);
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Export data" }));
    expect(await screen.findByText("Export limit reached")).toHaveClass("alert", "error");
    expect(nav.startDownload).not.toHaveBeenCalled();
  });

  it("shows a generic error when an export cannot be requested", async () => {
    action = failure;
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "Export data" }));
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
    expect(nav.startDownload).not.toHaveBeenCalled();
  });
});

describe("Admin: feedback for keyboard and screen reader users", () => {
  const heading = () => screen.getByRole("heading", { level: 2, name: /^User management/ });
  // The card's own status region: the pilot and retention cards below have
  // theirs, and a loading spinner is a status too.
  const status = () => within(heading().closest(".card") as HTMLElement).getByRole("status");

  beforeEach(() => {
    users.push(user({ id: "u-wait", email: "wait@example.com", identity_provider: "keycloak", approval_status: "pending" }));
  });

  // The button that was used disappears (with its row, under the filter): focus
  // must not fall back to the page, and the result is a status message.
  it("moves focus to the heading after an approval and announces it", async () => {
    renderAdmin();
    fireEvent.click(await screen.findByRole("button", { name: "Awaiting approval (1)" }));
    const approve = within(await row("wait@example.com")).getByRole("button", { name: "Approve" });
    approve.focus();
    action = async () => {
      users = users.map((u) => (u.id === "u-wait" ? { ...u, approval_status: "approved" } : u));
      return json(users.find((u) => u.id === "u-wait"));
    };
    fireEvent.click(approve);
    await waitFor(() => expect(heading()).toHaveFocus());
    expect(heading()).toHaveAttribute("tabindex", "-1");
    expect(status()).toHaveTextContent("wait@example.com has been approved.");
    await waitFor(() => expect(approve).not.toBeInTheDocument());
  });

  it("moves focus to the heading after a rejection, not when it is declined", async () => {
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    renderAdmin();
    const reject = within(await row("wait@example.com")).getByRole("button", { name: "Reject" });
    reject.focus();
    fireEvent.click(reject);
    expect(reject).toHaveFocus();

    confirm.mockReturnValue(true);
    fireEvent.click(reject);
    await waitFor(() => expect(heading()).toHaveFocus());
    expect(status()).toHaveTextContent("wait@example.com has been rejected and disabled.");
  });

  it("moves focus to the heading after a deletion and announces a pending one", async () => {
    vi.stubGlobal("confirm", vi.fn(() => true));
    action = async () => json({ status: "pending", reason: "active_jobs" }, 202);
    renderAdmin();
    const remove = within(await row("local@example.com")).getByRole("button", { name: "Delete" });
    remove.focus();
    fireEvent.click(remove);
    await waitFor(() => expect(heading()).toHaveFocus());
    expect(status()).toHaveTextContent(/^local@example\.com is locked; running jobs/);
  });

  // Moved after the result was shown, focus would cut off its announcement.
  it("moves focus before the result is shown, so that it is read after the heading", async () => {
    let release: (r: Response) => void = () => {};
    action = () => new Promise<Response>((resolve) => (release = resolve));
    renderAdmin();
    const approve = within(await row("wait@example.com")).getByRole("button", { name: "Approve" });
    approve.focus();
    fireEvent.click(approve);
    expect(heading()).toHaveFocus();
    expect(status()).toBeEmptyDOMElement();

    users = users.map((u) => (u.id === "u-wait" ? { ...u, approval_status: "approved" } : u));
    release(json(users.find((u) => u.id === "u-wait")));
    expect(await screen.findByText("wait@example.com has been approved.")).toBeInTheDocument();
    expect(heading()).toHaveFocus();
  });

  it("moves focus before a failed deletion's alert is shown", async () => {
    vi.stubGlobal("confirm", vi.fn(() => true));
    let release: (r: Response) => void = () => {};
    action = () => new Promise<Response>((resolve) => (release = resolve));
    renderAdmin();
    const remove = within(await row("local@example.com")).getByRole("button", { name: "Delete" });
    remove.focus();
    fireEvent.click(remove);
    expect(heading()).toHaveFocus();
    expect(screen.queryByRole("alert")).toBeNull();

    release(json({ detail: "Deletion failed" }, 500));
    expect(await screen.findByRole("alert")).toHaveTextContent("Deletion failed");
    expect(heading()).toHaveFocus();
  });

  it("announces an error as an alert and leaves the status region empty", async () => {
    action = async () => json({ detail: "The last admin cannot be demoted" }, 409);
    renderAdmin();
    fireEvent.click(within(await row("local@example.com")).getByRole("button", { name: "To admin" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The last admin cannot be demoted");
    expect(status()).toBeEmptyDOMElement();
  });
});
