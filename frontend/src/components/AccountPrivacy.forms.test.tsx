import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AuthConfig, Me } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import { DataExportCard, DeleteAccountCard } from "./AccountPrivacy";

const state = vi.hoisted(() => ({ me: null as Me | null, config: null as AuthConfig | null }));
const nav = vi.hoisted(() => ({ goTo: vi.fn(), startDownload: vi.fn() }));
vi.mock("../auth", () => ({ useAuth: () => ({ me: state.me, config: state.config }) }));
vi.mock("../navigation", () => nav);

const LOCAL: Me = {
  id: "u1",
  email: "person@example.com",
  display_name: null,
  role: "user",
  auth_method: "local",
  must_change_password: false,
  totp_enabled: false,
};

const requests: { method: string; path: string }[] = [];
let exportAnswer: () => Promise<Response>;
let deleteAnswer: () => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  nav.goTo.mockReset();
  nav.startDownload.mockReset();
  state.me = { ...LOCAL };
  state.config = null;
  exportAnswer = async () => json({ url: "/api/account/export/tok", expires_in: 60 });
  deleteAnswer = async () => json({ status: "deleted", reason: null, logout_url: null });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      requests.push({ method: (init.method || "GET").toUpperCase(), path });
      return path === "/account/export" ? exportAnswer() : deleteAnswer();
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderCard(node: React.ReactNode) {
  return render(<I18nProvider>{node}</I18nProvider>);
}

const deletions = () => requests.filter((r) => r.method === "DELETE");
// A keyboard or screen reader user activates the button it has focused.
const press = (button: HTMLElement) => {
  button.focus();
  fireEvent.click(button);
};
const failure = async () => {
  throw new TypeError("Failed to fetch");
};

describe("Data export: errors", () => {
  it("shows a generic error when the server cannot be reached", async () => {
    exportAnswer = failure;
    renderCard(<DataExportCard />);
    fireEvent.click(screen.getByRole("button", { name: "Export my data" }));
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
    expect(screen.getByRole("alert")).toHaveTextContent("Action failed.");
    // The translated fallback is in the page's language.
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
    expect(nav.startDownload).not.toHaveBeenCalled();
    expect(screen.queryByText("The download has started.")).toBeNull();
  });
});

describe("Account deletion: form", () => {
  it("renders nothing without an account", () => {
    state.me = null;
    const { container } = renderCard(<DeleteAccountCard openInitially />);
    expect(container).toBeEmptyDOMElement();
  });

  it("closes the form again with Cancel", () => {
    renderCard(<DeleteAccountCard />);
    press(screen.getByRole("button", { name: "Delete account …" }));
    // The button is gone: focus moves to the form that replaced it.
    expect(screen.getByRole("form", { name: "Delete account" })).toHaveFocus();
    // Its fields have their own labels: no description for a local account.
    expect(screen.getByRole("form", { name: "Delete account" })).not.toHaveAttribute("aria-describedby");
    press(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form")).toBeNull();
    // And back to the button that opens it again.
    expect(screen.getByRole("button", { name: "Delete account …" })).toHaveFocus();
  });

  it("leaves focus where it is when the page opens with the form", () => {
    // Back from the SSO sign-in: nothing was pressed, so nothing moves.
    renderCard(<DeleteAccountCard openInitially />);
    expect(screen.getByRole("form", { name: "Delete account" })).not.toHaveFocus();
    expect(document.body).toHaveFocus();
  });

  it("sends nothing when the form is submitted before it is complete", () => {
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/Enter your email address/), { target: { value: "person@example.com" } });
    // Enter in the e-mail field without a password.
    fireEvent.submit(screen.getByRole("form", { name: "Delete account" }));
    expect(deletions()).toEqual([]);
    expect(nav.goTo).not.toHaveBeenCalled();
  });

  it("shows that it is deleting and blocks a second submit", async () => {
    let release: (r: Response) => void = () => {};
    deleteAnswer = () => new Promise<Response>((resolve) => (release = resolve));
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/Enter your email address/), { target: { value: "person@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete account permanently" }));
    expect(await screen.findByRole("button", { name: "Deleting …" })).toBeDisabled();
    release(json({ status: "deleted", reason: null, logout_url: null }));
    await waitFor(() => expect(nav.goTo).toHaveBeenCalledWith("/login?notice=account_deleted"));
  });

  it("shows a generic error when the server cannot be reached, and stays", async () => {
    deleteAnswer = failure;
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/Enter your email address/), { target: { value: "person@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete account permanently" }));
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
    // Announced: focus stays on the button, which only changes back from "Deleting …".
    expect(screen.getByRole("alert")).toHaveTextContent("Action failed.");
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
    expect(screen.getByRole("button", { name: "Delete account permanently" })).toBeEnabled();
    expect(nav.goTo).not.toHaveBeenCalled();
  });
});

describe("Account deletion: export first", () => {
  it("exports from the deletion form and says when the download started", async () => {
    let release: (r: Response) => void = () => {};
    exportAnswer = () => new Promise<Response>((resolve) => (release = resolve));
    renderCard(<DeleteAccountCard openInitially />);
    const form = screen.getByRole("form", { name: "Delete account" });
    const status = within(form).getByRole("status");
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(within(form).getByRole("button", { name: "Export my data" }));
    expect(await within(form).findByRole("button", { name: "Preparing export …" })).toBeDisabled();

    release(json({ url: "/api/account/export/tok", expires_in: 60 }));
    expect(await within(form).findByText("The download has started.")).toBeInTheDocument();
    expect(status).toHaveTextContent("The download has started.");
    expect(nav.startDownload).toHaveBeenCalledWith("/api/account/export/tok");
    expect(deletions()).toEqual([]);
  });

  it("shows the export's error next to its button, in the server's German", async () => {
    exportAnswer = async () => json({ detail: "Stündliches Limit für Datenexporte erreicht." }, 429);
    renderCard(<DeleteAccountCard openInitially />);
    const form = screen.getByRole("form", { name: "Delete account" });
    fireEvent.click(within(form).getByRole("button", { name: "Export my data" }));
    const alert = await within(form).findByRole("alert");
    expect(alert).toHaveTextContent("Stündliches Limit für Datenexporte erreicht.");
    // German on the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(nav.startDownload).not.toHaveBeenCalled();
  });
});

describe("Account deletion: SSO re-authentication", () => {
  it("names a generic provider without an SSO display name, and can be cancelled", () => {
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: null };
    renderCard(<DeleteAccountCard />);
    press(screen.getByRole("button", { name: "Delete account …" }));
    const form = screen.getByRole("form", { name: "Delete account" });
    expect(form).toHaveFocus();
    // Focused, the form says what to do first.
    expect(form).toHaveAccessibleDescription(/^To confirm, sign in at Single Sign-On again\./);
    expect(screen.getByText(/Your account at Single Sign-On remains/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in at Single Sign-On again" })).toBeInTheDocument();

    press(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.getByRole("button", { name: "Delete account …" })).toHaveFocus();
    expect(nav.goTo).not.toHaveBeenCalled();
  });

  it("asks for a new sign-in when the last one runs out within 30 seconds", () => {
    state.config = { oidc_enabled: true, oidc_display_name: "Example SSO", local_login_enabled: false };
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: new Date(Date.now() + 10_000).toISOString() };
    renderCard(<DeleteAccountCard />);
    fireEvent.click(screen.getByRole("button", { name: "Delete account …" }));
    expect(screen.getByRole("button", { name: "Sign in at Example SSO again" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/Enter your email address/)).toBeNull();
  });
});
