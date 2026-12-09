import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import PendingApproval from "./PendingApproval";

const WAITING: Me = {
  id: "u-wait",
  email: "new.person@example.com",
  display_name: null,
  role: "user",
  auth_method: "keycloak",
  must_change_password: false,
  totp_enabled: false,
  approval_status: "pending",
};

const auth = vi.hoisted(() => ({ me: null as Me | null, setMe: vi.fn(), logout: vi.fn() }));
vi.mock("../auth", () => ({
  useAuth: () => ({ me: auth.me, setMe: auth.setMe, logout: auth.logout, loading: false, config: null }),
}));
vi.mock("../branding", () => ({
  useBranding: () => ({ branding: { name: "Skriptor", org: "", org_short: "Skriptor", support_email: "" }, logoSrc: () => "" }),
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));

let meResponse: () => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  auth.me = { ...WAITING };
  auth.setMe.mockReset();
  meResponse = async () => json(WAITING);
  vi.stubGlobal("fetch", vi.fn(async () => meResponse()));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderPage() {
  render(
    <I18nProvider>
      <MemoryRouter>
        <PendingApproval />
      </MemoryRouter>
    </I18nProvider>,
  );
}

const check = () => fireEvent.click(screen.getByRole("button", { name: "Check status" }));

describe("Waiting page: checking the status", () => {
  it("shows that it is checking and blocks a second check", async () => {
    let release: (r: Response) => void = () => {};
    meResponse = () => new Promise<Response>((resolve) => (release = resolve));
    renderPage();
    check();
    expect(await screen.findByRole("button", { name: "Checking …" })).toBeDisabled();
    release(json(WAITING));
    expect(await screen.findByRole("status")).toHaveTextContent("Your account has not been approved yet.");
    expect(screen.getByRole("button", { name: "Check status" })).toBeEnabled();
  });

  it("ends the session in the app when the server no longer knows it", async () => {
    meResponse = async () => json({ detail: "Not authenticated" }, 401);
    renderPage();
    check();
    await waitFor(() => expect(auth.setMe).toHaveBeenCalledWith(null));
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByRole("button", { name: "Check status" })).toBeEnabled();
  });

  it("says so when the status cannot be checked, and keeps the account", async () => {
    meResponse = async () => json({ detail: "Service unavailable" }, 503);
    renderPage();
    check();
    expect(await screen.findByRole("status")).toHaveTextContent("Action failed.");
    expect(auth.setMe).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Check status" })).toBeEnabled();
  });

  it("also reports a lost connection as a failed check", async () => {
    meResponse = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderPage();
    check();
    expect(await screen.findByRole("status")).toHaveTextContent("Action failed.");
    expect(auth.setMe).not.toHaveBeenCalled();
  });

  it("explains the wait before the account is known", () => {
    auth.me = null;
    renderPage();
    expect(screen.getByText(/^Your account \(\) has been created/)).toBeInTheDocument();
  });
});
