import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me } from "../api";
import App from "../App";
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

const auth = vi.hoisted(() => ({
  me: null as Me | null,
  setMe: vi.fn(),
  logout: vi.fn(),
}));
const brand = vi.hoisted(() => ({ support_email: "" }));

vi.mock("../auth", () => ({
  useAuth: () => ({ me: auth.me, setMe: auth.setMe, logout: auth.logout, loading: false, config: null }),
}));
vi.mock("../branding", () => ({
  useBranding: () => ({
    branding: { name: "Skriptor", org: "", org_short: "Skriptor", support_email: brand.support_email },
    logoSrc: () => "",
  }),
  // App names each page in the tab title (App.test.tsx covers it).
  usePageTitle: () => {},
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));

let meResponse: () => Response;
const calls: string[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  auth.me = { ...WAITING };
  auth.setMe.mockReset();
  auth.logout.mockReset();
  brand.support_email = "";
  calls.length = 0;
  meResponse = () => json(WAITING);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = url.replace(/^.*\/api/, "");
      calls.push(path);
      if (path === "/auth/me") return meResponse();
      return json({ detail: "pending_approval" }, 403);
    }),
  );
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

describe("Waiting page (pilot mode)", () => {
  it("explains the wait and names the support address from the branding", () => {
    brand.support_email = "help@example.com";
    renderPage();
    expect(screen.getByRole("heading", { name: "Freigabe ausstehend" })).toBeInTheDocument();
    expect(screen.getByText(/Dein Konto \(new\.person@example\.com\) ist angelegt/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "help@example.com" })).toHaveAttribute(
      "href",
      "mailto:help@example.com",
    );
  });

  it("points to the administration without a support address", () => {
    renderPage();
    expect(screen.getByText("Bei Fragen wende dich an die Administration.")).toBeInTheDocument();
    expect(document.querySelector('a[href^="mailto:"]')).toBeNull();
    // The retention periods stay reachable while waiting (decision D15).
    expect(screen.getByRole("link", { name: "Aufbewahrungsfristen" })).toHaveAttribute("href", "/retention");
  });

  it("says so while the account still waits", async () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Status prüfen" }));
    expect(await screen.findByText(/noch nicht freigegeben/)).toBeInTheDocument();
    expect(calls).toEqual(["/auth/me"]);
  });

  it("hands over to the app once approved", async () => {
    meResponse = () => json({ ...WAITING, approval_status: "approved" });
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Status prüfen" }));
    await waitFor(() =>
      expect(auth.setMe).toHaveBeenCalledWith(expect.objectContaining({ approval_status: "approved" })),
    );
    expect(screen.queryByText(/noch nicht freigegeben/)).toBeNull();
  });

  it("signs out", () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Abmelden" }));
    expect(auth.logout).toHaveBeenCalled();
  });
});

describe("App routes for a waiting account", () => {
  it.each(["/", "/account", "/jobs/1", "/admin"])("show only the waiting page at %s", (path) => {
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={[path]}>
          <App />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(screen.getByRole("heading", { name: "Freigabe ausstehend" })).toBeInTheDocument();
    // No app navigation (only the privacy links), and no page asked the API for
    // data it would refuse.
    expect(document.querySelector("nav.nav")).toBeNull();
    expect(screen.queryByRole("link", { name: "Transkriptionen" })).toBeNull();
    expect(calls).toEqual([]);
  });
});
