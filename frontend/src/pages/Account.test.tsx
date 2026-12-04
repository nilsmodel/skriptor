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
  privacy = { retention: { ...POLICY, active: false, mode: "dry_run" }, notifications_enabled: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      if (path === "/privacy/policy") return json(privacy);
      requests.push({ path, body: init.body ? JSON.parse(String(init.body)) : null });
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
    const password = await screen.findByPlaceholderText("Passwort");
    expect(password).toHaveAttribute("type", "password");
    fireEvent.change(password, { target: { value: "my-account-password" } });
    fireEvent.change(screen.getByPlaceholderText("6-stelliger Code"), { target: { value: "123456" } });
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
    expect(screen.getByText("kurz nach Ende des Auftrags, spätestens 3 Tage nach dem Start")).toBeInTheDocument();
    expect(screen.getByText("90 Tage · IP-Adressen darin 30 Tage")).toBeInTheDocument();
    const date = new Date("2027-06-01T08:00:00Z").toLocaleDateString();
    expect(screen.getByText(`ohne Anmeldung bis dahin ab ${date} gelöscht`)).toBeInTheDocument();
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
