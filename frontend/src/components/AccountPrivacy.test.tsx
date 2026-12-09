import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { AuthConfig, Me } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import { DataExportCard, DeleteAccountCard } from "./AccountPrivacy";

const state = vi.hoisted(() => ({
  me: null as Me | null,
  config: { oidc_enabled: true, oidc_display_name: "Example SSO", local_login_enabled: true } as AuthConfig,
}));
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

const requests: { method: string; path: string; body: unknown }[] = [];
let deleteResponse: () => Response;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  requests.length = 0;
  nav.goTo.mockReset();
  nav.startDownload.mockReset();
  state.me = { ...LOCAL };
  deleteResponse = () => json({ status: "deleted", reason: null, logout_url: null });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      requests.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : null });
      if (path === "/account/export") return json({ url: "/api/account/export/tok123", expires_in: 60 });
      if (path === "/account" && method === "DELETE") return deleteResponse();
      return json({});
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderCard(node: React.ReactNode) {
  render(<I18nProvider>{node}</I18nProvider>);
}

function openDeletion() {
  fireEvent.click(screen.getByRole("button", { name: "Konto löschen …" }));
}

describe("Data export", () => {
  it("asks for a single-use link (POST) and downloads from it", async () => {
    renderCard(<DataExportCard />);
    // The live region is there before the message, so it is announced.
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(screen.getByRole("button", { name: "Daten exportieren" }));
    await waitFor(() => expect(nav.startDownload).toHaveBeenCalledWith("/api/account/export/tok123"));
    expect(requests).toContainEqual({ method: "POST", path: "/account/export", body: null });
    expect(screen.getByText("Der Download wurde gestartet.")).toBeInTheDocument();
    expect(status).toHaveTextContent("Der Download wurde gestartet.");
  });

  it("shows the server's message when the hourly limit is reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json({ detail: "Stündliches Limit für Datenexporte erreicht." }, 429)),
    );
    renderCard(<DataExportCard />);
    fireEvent.click(screen.getByRole("button", { name: "Daten exportieren" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Stündliches Limit für Datenexporte erreicht.");
    // Marked as the server's German, whatever the page's language (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(nav.startDownload).not.toHaveBeenCalled();
  });
});

describe("Account deletion: local account", () => {
  it("needs the e-mail address and the password, then leaves for the login page", async () => {
    renderCard(<DeleteAccountCard />);
    openDeletion();
    // The export hint comes first, with its own button.
    expect(screen.getByText(/Exportiere sie vorher/)).toBeInTheDocument();
    expect(screen.queryByText(/bleibt bestehen/)).toBeNull(); // SSO note only for SSO
    const submit = screen.getByRole("button", { name: "Konto endgültig löschen" });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "other@example.com" } });
    fireEvent.change(screen.getByLabelText("Passwort"), { target: { value: "my-password" } });
    expect(submit).toBeDisabled(); // wrong address
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: " Person@Example.com " } });
    expect(submit).toBeEnabled();
    expect(screen.queryByLabelText("2FA-Code")).toBeNull();

    fireEvent.click(submit);
    await waitFor(() => expect(nav.goTo).toHaveBeenCalledWith("/login?notice=account_deleted"));
    expect(requests).toContainEqual({
      method: "DELETE",
      path: "/account",
      body: { email: "Person@Example.com", password: "my-password" },
    });
  });

  it("asks for the 2FA code when 2FA is on", async () => {
    state.me = { ...LOCAL, totp_enabled: true };
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "person@example.com" } });
    fireEvent.change(screen.getByLabelText("Passwort"), { target: { value: "my-password" } });
    const submit = screen.getByRole("button", { name: "Konto endgültig löschen" });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText("2FA-Code"), { target: { value: "   " } });
    expect(submit).toBeDisabled(); // blanks are no code
    // A pasted code may carry blanks; the server gets the digits only.
    fireEvent.change(screen.getByLabelText("2FA-Code"), { target: { value: " 123456 " } });
    fireEvent.click(submit);
    await waitFor(() => expect(nav.goTo).toHaveBeenCalled());
    expect(requests.at(-1)?.body).toEqual({
      email: "person@example.com",
      password: "my-password",
      totp_code: "123456",
    });
  });

  it("shows a refusal and stays", async () => {
    deleteResponse = () => json({ detail: "Passwort ist falsch" }, 400);
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "person@example.com" } });
    fireEvent.change(screen.getByLabelText("Passwort"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Konto endgültig löschen" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Passwort ist falsch");
    expect(screen.getByRole("alert")).toHaveAttribute("lang", "de");
    expect(nav.goTo).not.toHaveBeenCalled();
  });

  it("explains a pending deletion on the login page", async () => {
    deleteResponse = () => json({ status: "pending", reason: "active_jobs", logout_url: null }, 202);
    renderCard(<DeleteAccountCard openInitially />);
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "person@example.com" } });
    fireEvent.change(screen.getByLabelText("Passwort"), { target: { value: "my-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Konto endgültig löschen" }));
    await waitFor(() => expect(nav.goTo).toHaveBeenCalledWith("/login?notice=account_deletion_pending"));
  });
});

describe("Account deletion: SSO account", () => {
  it("sends the person to a fresh IdP sign-in first", () => {
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: null };
    renderCard(<DeleteAccountCard />);
    openDeletion();
    expect(screen.getByText(/Dein Konto bei Example SSO bleibt bestehen/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/E-Mail-Adresse ein/)).toBeNull();
    expect(screen.queryByText(/nicht bestätigt/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Bei Example SSO erneut anmelden" }));
    const target = new URL(nav.goTo.mock.calls[0][0], "http://x");
    expect(target.pathname).toBe("/api/auth/oidc/login");
    expect(target.searchParams.get("reauth")).toBe("1");
    expect(target.searchParams.get("return_to")).toBe("/account?delete=1");
  });

  it("says so when the IdP did not confirm a new sign-in", () => {
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: "2020-01-01T00:00:00Z" };
    renderCard(<DeleteAccountCard openInitially />);
    expect(screen.getByText(/erneute Anmeldung wurde nicht bestätigt/)).toBeInTheDocument();
  });

  it("deletes with the e-mail address after a recent sign-in and logs out at the IdP", async () => {
    const soon = new Date(Date.now() + 10 * 60_000).toISOString();
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: soon };
    deleteResponse = () =>
      json({ status: "deleted", reason: null, logout_url: "https://sso.example.com/logout?x=1" });
    renderCard(<DeleteAccountCard openInitially />);
    expect(screen.queryByLabelText("Passwort")).toBeNull();
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "person@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Konto endgültig löschen" }));
    await waitFor(() => expect(nav.goTo).toHaveBeenCalledWith("https://sso.example.com/logout?x=1"));
    expect(requests.at(-1)?.body).toEqual({ email: "person@example.com" });
    // The IdP's logout returns to the bare app URL: the login page finds the notice here.
    expect(sessionStorage.getItem("skriptor.login_notice")).toBe("account_deleted");
    sessionStorage.clear();
  });

  it("switches to the re-login when the server asks for it", async () => {
    const soon = new Date(Date.now() + 10 * 60_000).toISOString();
    state.me = { ...LOCAL, auth_method: "keycloak", reauth_until: soon };
    deleteResponse = () =>
      new Response(JSON.stringify({ detail: "Bitte melde dich zur Bestätigung erneut an." }), {
        status: 403,
        headers: { "X-Reason": "reauth-required" },
      });
    renderCard(<DeleteAccountCard />);
    openDeletion();
    fireEvent.change(screen.getByLabelText(/E-Mail-Adresse ein/), { target: { value: "person@example.com" } });
    // The keyboard's way: the submit button has focus when it is activated.
    const submit = screen.getByRole("button", { name: "Konto endgültig löschen" });
    submit.focus();
    fireEvent.click(submit);
    expect(await screen.findByRole("button", { name: "Bei Example SSO erneut anmelden" })).toBeInTheDocument();
    expect(nav.goTo).not.toHaveBeenCalled();
    // The submit button is gone: focus moves to the form, and the form's
    // description says what to do now.
    expect(screen.queryByRole("button", { name: "Konto endgültig löschen" })).toBeNull();
    const form = screen.getByRole("form", { name: "Konto löschen" });
    await waitFor(() => expect(form).toHaveFocus());
    expect(form).toHaveAccessibleDescription(
      "Zur Bestätigung meldest du dich erneut bei Example SSO an. Danach hast du 15 Minuten Zeit, die Löschung abzuschließen.",
    );
  });
});
