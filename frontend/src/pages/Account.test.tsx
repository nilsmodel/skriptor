import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me, PrivacyPolicy } from "../api";
import { I18nProvider } from "../i18n";
import { json, POLICY } from "../test/retentionFixtures";
import Account from "./Account";

const { me, setMe } = vi.hoisted(() => ({
  me: {
    id: "u1",
    email: "user@example.com",
    display_name: null,
    role: "user",
    auth_method: "local",
    must_change_password: false,
    totp_enabled: false,
  } as Me,
  setMe: vi.fn(),
}));

vi.mock("../auth", () => ({ useAuth: () => ({ me, setMe }) }));

const requests: { path: string; body: unknown }[] = [];
let privacy: PrivacyPolicy;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  requests.length = 0;
  me.inactive_deletion_after = null;
  me.notify_on_completion = true;
  setMe.mockClear();
  privacy = { retention: { ...POLICY, active: false, mode: "dry_run" }, notifications_enabled: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      if (path === "/privacy/policy") return json(privacy);
      const body = init.body ? JSON.parse(String(init.body)) : null;
      requests.push({ path, body });
      if (path === "/account/preferences") return json({ notify_on_completion: body.notify_on_completion });
      const payload =
        path === "/auth/totp/setup"
          ? { secret: "JBSWY3DPEHPK3PXP", provisioning_uri: "otpauth://totp/example" }
          : { ...me, totp_enabled: true };
      return new Response(JSON.stringify(payload), { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Account: enabling 2FA", () => {
  it("re-authenticates with the password together with the code", async () => {
    render(
      <I18nProvider>
        <MemoryRouter>
          <Account />
        </MemoryRouter>
      </I18nProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Zwei-Faktor-Anmeldung einrichten" }));
    const password = await screen.findByLabelText("Passwort");
    expect(password).toHaveAttribute("type", "password");
    fireEvent.change(password, { target: { value: "my-account-password" } });
    fireEvent.change(screen.getByLabelText("6-stelliger Code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Aktivieren" }));

    await waitFor(() => expect(setMe).toHaveBeenCalled());
    expect(requests.at(-1)).toEqual({
      path: "/auth/totp/enable",
      body: { password: "my-account-password", code: "123456" },
    });
  });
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

describe("Account: retention of my data", () => {
  it("says that nothing is deleted by period while retention is not active", async () => {
    renderAccount();
    expect(await screen.findByText(/nicht automatisch nach Fristen gelöscht/)).toBeInTheDocument();
  });

  it("lists the periods and the account's own inactivity date", async () => {
    privacy = {
      retention: { ...POLICY, active: true, mode: "on", inactive_account_days: 365, transcript_days: 1, job_days: 1 },
      notifications_enabled: true,
    };
    me.inactive_deletion_after = "2027-06-01T08:00:00Z";
    renderAccount();
    expect(await screen.findByText("Aufbewahrung deiner Daten")).toBeInTheDocument();
    expect(screen.getAllByText("1 Tag nach Ende des Auftrags")).toHaveLength(2);
    expect(screen.getByText("kurz nach Ende des Auftrags, spätestens 3 Tage nach seinem Anlegen; läuft er länger, mit seinem Ende")).toBeInTheDocument();
    expect(screen.getByText("90 Tage · IP-Adressen: 30 Tage")).toBeInTheDocument();
    const date = new Date("2027-06-01T08:00:00Z").toLocaleDateString("de");
    expect(screen.getByText(`wird ab ${date} gelöscht, wenn du dich bis dahin nicht anmeldest`)).toBeInTheDocument();
  });
});

describe("Account: my data and deletion", () => {
  it("offers the export and the deletion", async () => {
    renderAccount();
    expect(await screen.findByRole("heading", { name: "Meine Daten" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Daten exportieren" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Konto löschen …" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Konto endgültig löschen" })).toBeNull();
  });

  it("opens the deletion form when coming back from the re-authentication", async () => {
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={["/account?delete=1"]}>
          <Account />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(await screen.findByRole("button", { name: "Konto endgültig löschen" })).toBeInTheDocument();
  });
});

describe("Account: notifications", () => {
  it("shows no switch while the server cannot send e-mails", async () => {
    renderAccount();
    expect(await screen.findByText(/nicht automatisch nach Fristen gelöscht/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Benachrichtigungen" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("switches the completion e-mail off and says what it contains", async () => {
    privacy = { ...privacy, notifications_enabled: true };
    renderAccount();
    const box = await screen.findByRole("checkbox", { name: "E-Mail, wenn eine Transkription fertig ist" });
    expect(box).toBeChecked();
    expect(screen.getByText(/nur den Status und einen Link, keinen Dateinamen/)).toBeInTheDocument();
    // The privacy note belongs to the switch for screen readers, too.
    expect(box).toHaveAccessibleDescription(/nur den Status und einen Link, keinen Dateinamen/);

    fireEvent.click(box);
    await waitFor(() => expect(setMe).toHaveBeenCalled());
    expect(requests.at(-1)).toEqual({ path: "/account/preferences", body: { notify_on_completion: false } });
    expect(setMe.mock.calls.at(-1)?.[0]).toMatchObject({ notify_on_completion: false });
  });

  it("names the file name in the hint when the operator includes it", async () => {
    privacy = { ...privacy, notifications_enabled: true, notifications_include_filename: true };
    renderAccount();
    expect(await screen.findByText(/den Dateinamen der Aufnahme und einen Link/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox")).toHaveAccessibleDescription(/den Dateinamen der Aufnahme und einen Link/);
  });
});
