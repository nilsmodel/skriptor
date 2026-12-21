import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me, PrivacyPolicy } from "../api";
import { I18nProvider } from "../i18n";
import { json, POLICY } from "../test/retentionFixtures";
import Account from "./Account";

const auth = vi.hoisted(() => ({ me: null as Me | null, setMe: vi.fn() }));
vi.mock("../auth", () => ({ useAuth: () => ({ me: auth.me, setMe: auth.setMe, config: null }) }));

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
let privacy: () => Response;
let answer: (path: string, body: { [k: string]: unknown } | null) => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  auth.me = { ...LOCAL };
  auth.setMe.mockReset();
  privacy = () =>
    json({ retention: { ...POLICY, active: false, mode: "dry_run" }, notifications_enabled: true } as PrivacyPolicy);
  answer = async (path, body) => {
    if (path === "/auth/totp/setup") return json({ secret: "FAKE-KEY", provisioning_uri: "otpauth://totp/example" });
    if (path === "/account/preferences") return json({ notify_on_completion: body?.notify_on_completion });
    return json({ ...auth.me, totp_enabled: path === "/auth/totp/enable" });
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      if (path === "/privacy/policy") return privacy();
      const body = init.body ? JSON.parse(String(init.body)) : null;
      requests.push({ method: (init.method || "GET").toUpperCase(), path, body });
      return answer(path, body);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderAccount() {
  render(
    <I18nProvider>
      <MemoryRouter>
        <Account />
      </MemoryRouter>
    </I18nProvider>,
  );
}

const card = (heading: string) => screen.getByRole("heading", { name: heading }).closest(".card") as HTMLElement;
// A keyboard or screen reader user activates the button it has focused.
const press = (button: HTMLElement) => {
  button.focus();
  fireEvent.click(button);
};
const value = (label: string) => screen.getByText(label, { selector: ".k" }).nextElementSibling!.textContent;

describe("Account: overview", () => {
  it("shows a local account with the link to change the password", async () => {
    renderAccount();
    await screen.findByRole("heading", { name: "Notifications" });
    expect(value("Email")).toBe("person@example.com");
    expect(value("Role")).toBe("User");
    expect(value("Sign-in")).toBe("Local account");
    const change = screen.getByRole("link", { name: "Change password" });
    expect(change).toHaveAttribute("href", "/change-password");
    // It stands alone: a 44px touch target below 1180px (styles.css).
    expect(change).toHaveClass("touch-link");
  });

  it("shows an SSO admin without password and 2FA settings", async () => {
    auth.me = { ...LOCAL, role: "admin", auth_method: "keycloak" };
    renderAccount();
    await screen.findByRole("heading", { name: "Notifications" });
    expect(value("Role")).toBe("Administrator");
    expect(value("Sign-in")).toBe("Single sign-on");
    expect(screen.queryByRole("link", { name: "Change password" })).toBeNull();
    const twofa = card("Two-factor authentication (2FA)");
    expect(within(twofa).getByText("For single sign-on accounts, 2FA is managed centrally.")).toBeInTheDocument();
    expect(within(twofa).queryByRole("button")).toBeNull();
  });

  it("leaves out notifications and retention when the policy cannot be loaded", async () => {
    privacy = () => json({ detail: "boom" }, 500);
    renderAccount();
    // The cards that need no policy are still there.
    expect(await screen.findByRole("heading", { name: "My data" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Delete account" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Retention of your data" })).toBeNull());
    expect(screen.queryByRole("heading", { name: "Notifications" })).toBeNull();
  });
});

describe("Account: two-factor authentication", () => {
  it("shows the key and the app link, and confirms the activation", async () => {
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Set up two-factor authentication" }));
    const twofa = card("Two-factor authentication (2FA)");
    // The live region is there before the confirmation, so it is announced.
    const status = within(twofa).getByRole("status");
    expect(status).toBeEmptyDOMElement();
    expect(await within(twofa).findByText("FAKE-KEY")).toBeInTheDocument();
    const app = within(twofa).getByRole("link", { name: "Open directly in the app on a mobile device" });
    expect(app).toHaveAttribute("href", "otpauth://totp/example");
    expect(app).toHaveClass("touch-link");
    fireEvent.change(within(twofa).getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.change(within(twofa).getByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(within(twofa).getByRole("button", { name: "Activate" }));

    expect(await within(twofa).findByText("Two-factor authentication enabled.")).toHaveClass("alert", "success");
    expect(status).toHaveTextContent("Two-factor authentication enabled.");
    expect(auth.setMe).toHaveBeenCalledWith(expect.objectContaining({ totp_enabled: true }));
    // The key is no longer shown.
    expect(within(twofa).queryByText("FAKE-KEY")).toBeNull();
  });

  it("disables 2FA with the password and a code", async () => {
    auth.me = { ...LOCAL, totp_enabled: true };
    renderAccount();
    const twofa = card("Two-factor authentication (2FA)");
    expect(within(twofa).getByText("Two-factor authentication is active.")).toBeInTheDocument();
    fireEvent.change(within(twofa).getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.change(within(twofa).getByLabelText("6-digit code"), { target: { value: "654321" } });
    fireEvent.click(within(twofa).getByRole("button", { name: "Disable" }));

    expect(await within(twofa).findByText("Two-factor authentication disabled.")).toBeInTheDocument();
    expect(within(twofa).getByRole("status")).toHaveTextContent("Two-factor authentication disabled.");
    expect(requests).toContainEqual({
      method: "POST",
      path: "/auth/totp/disable",
      body: { password: "pw", code: "654321" },
    });
    expect(auth.setMe).toHaveBeenCalledWith(expect.objectContaining({ totp_enabled: false }));
    expect(within(twofa).getByLabelText("Password")).toHaveValue("");
    expect(within(twofa).getByLabelText("6-digit code")).toHaveValue("");
  });

  it.each([
    ["enabling", false],
    ["disabling", true],
  ])("labels the password and code fields when %s, with their input purpose", async (_, enabled) => {
    auth.me = { ...LOCAL, totp_enabled: enabled };
    renderAccount();
    if (!enabled) fireEvent.click(screen.getByRole("button", { name: "Set up two-factor authentication" }));
    const twofa = card("Two-factor authentication (2FA)");
    // Visible labels tied to the inputs, not placeholders that vanish while typing.
    const password = await within(twofa).findByLabelText("Password");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveAttribute("autocomplete", "current-password");
    expect(password).not.toHaveAttribute("placeholder");
    const code = within(twofa).getByLabelText("6-digit code");
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    expect(code).toHaveAttribute("inputmode", "numeric");
    expect(code).not.toHaveAttribute("placeholder");
  });

  it("moves focus to the heading when a step replaces the button just pressed", async () => {
    renderAccount();
    const heading = screen.getByRole("heading", { name: "Two-factor authentication (2FA)" });
    expect(heading).toHaveAttribute("tabindex", "-1");
    const twofa = card("Two-factor authentication (2FA)");

    press(within(twofa).getByRole("button", { name: "Set up two-factor authentication" }));
    expect(await within(twofa).findByText("FAKE-KEY")).toBeInTheDocument();
    expect(heading).toHaveFocus();

    fireEvent.change(within(twofa).getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.change(within(twofa).getByLabelText("6-digit code"), { target: { value: "123456" } });
    press(within(twofa).getByRole("button", { name: "Activate" }));
    expect(await within(twofa).findByRole("status")).toHaveTextContent("Two-factor authentication enabled.");
    expect(heading).toHaveFocus();
  });

  it("leaves focus alone when the user moved on while a step was running", async () => {
    let release!: () => void;
    answer = () =>
      new Promise<Response>(
        (resolve) => (release = () => resolve(json({ secret: "FAKE-KEY", provisioning_uri: "otpauth://totp/example" }))),
      );
    renderAccount();
    const twofa = card("Two-factor authentication (2FA)");
    press(within(twofa).getByRole("button", { name: "Set up two-factor authentication" }));
    await waitFor(() => expect(requests.map((r) => r.path)).toContain("/auth/totp/setup"));
    const elsewhere = screen.getByRole("link", { name: "Change password" });
    elsewhere.focus();

    release();
    expect(await within(twofa).findByText("FAKE-KEY")).toBeInTheDocument();
    expect(elsewhere).toHaveFocus();
  });

  it("moves focus to the heading once 2FA is disabled", async () => {
    auth.me = { ...LOCAL, totp_enabled: true };
    renderAccount();
    const twofa = card("Two-factor authentication (2FA)");
    press(within(twofa).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(within(twofa).getByRole("status")).toHaveTextContent("disabled."));
    expect(screen.getByRole("heading", { name: "Two-factor authentication (2FA)" })).toHaveFocus();
  });

  it("shows the server's refusal, in German, and keeps 2FA on", async () => {
    auth.me = { ...LOCAL, totp_enabled: true };
    answer = async () => json({ detail: "Code ungültig" }, 400);
    renderAccount();
    const twofa = card("Two-factor authentication (2FA)");
    const disable = within(twofa).getByRole("button", { name: "Disable" });
    press(disable);
    expect(await within(twofa).findByText("Code ungültig")).toHaveClass("alert", "error");
    expect(within(twofa).getByRole("alert")).toHaveTextContent("Code ungültig");
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(within(twofa).getByRole("alert")).toHaveAttribute("lang", "de");
    // The button is still there to try again: focus stays on it.
    expect(disable).toHaveFocus();
    expect(auth.setMe).not.toHaveBeenCalled();
    expect(within(twofa).queryByText(/disabled\./)).toBeNull();
  });

  it("shows a generic error when the setup cannot be reached", async () => {
    answer = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Set up two-factor authentication" }));
    const twofa = card("Two-factor authentication (2FA)");
    expect(await within(twofa).findByRole("alert")).toHaveTextContent("Action failed.");
    expect(within(twofa).getByRole("alert")).not.toHaveAttribute("lang");
    expect(within(twofa).getByRole("button", { name: "Set up two-factor authentication" })).toBeInTheDocument();
  });
});

describe("Account: notification preference", () => {
  it("counts a preference never set as on", async () => {
    auth.me = { ...LOCAL, notify_on_completion: undefined };
    renderAccount();
    const box = await screen.findByRole("checkbox", { name: "E-mail me when a transcription has finished" });
    expect(box).toBeChecked();

    fireEvent.click(box);
    await waitFor(() => expect(auth.setMe).toHaveBeenCalled());
    expect(requests).toContainEqual({
      method: "PATCH",
      path: "/account/preferences",
      body: { notify_on_completion: false },
    });
    expect(auth.setMe.mock.calls[0][0]).toMatchObject({ notify_on_completion: false });
  });

  it("blocks the switch while saving", async () => {
    let release: (r: Response) => void = () => {};
    answer = () => new Promise<Response>((resolve) => (release = resolve));
    renderAccount();
    const box = await screen.findByRole("checkbox", { name: "E-mail me when a transcription has finished" });
    fireEvent.click(box);
    await waitFor(() => expect(box).toBeDisabled());
    release(json({ notify_on_completion: false }));
    await waitFor(() => expect(box).toBeEnabled());
  });

  it("shows the server's message when the preference cannot be saved", async () => {
    answer = async () => json({ detail: "Einstellungen sind schreibgeschützt" }, 409);
    renderAccount();
    fireEvent.click(await screen.findByRole("checkbox", { name: "E-mail me when a transcription has finished" }));
    const notify = card("Notifications");
    expect(await within(notify).findByText("Einstellungen sind schreibgeschützt")).toHaveClass("alert", "error");
    // Announced: the switch itself stays as it was.
    expect(within(notify).getByRole("alert")).toHaveTextContent("Einstellungen sind schreibgeschützt");
    expect(within(notify).getByRole("alert")).toHaveAttribute("lang", "de");
    expect(auth.setMe).not.toHaveBeenCalled();
  });

  it("shows a generic error when the server cannot be reached", async () => {
    answer = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderAccount();
    fireEvent.click(await screen.findByRole("checkbox", { name: "E-mail me when a transcription has finished" }));
    const alert = await within(card("Notifications")).findByRole("alert");
    expect(alert).toHaveTextContent("Action failed.");
    expect(alert).not.toHaveAttribute("lang");
  });
});
