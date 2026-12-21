import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me, PrivacyPolicy } from "../api";
import { I18nProvider } from "../i18n";
import { json, POLICY } from "../test/retentionFixtures";
import RetentionInfo from "./RetentionInfo";

// The public page with the retention periods (decision D15), before and after sign-in.
const auth = vi.hoisted(() => ({ me: null as Me | null }));

vi.mock("../auth", () => ({ useAuth: () => ({ me: auth.me }) }));
vi.mock("../branding", () => ({
  useBranding: () => ({
    branding: { name: "Skriptor", org_short: "Skriptor", privacy_url: "https://example.com/datenschutz" },
    logoSrc: () => "",
  }),
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));

function policy(active: boolean): PrivacyPolicy {
  return {
    retention: { ...POLICY, mode: active ? "on" : "dry_run", active },
    notifications_enabled: false,
  };
}

let response: Response;

function renderPage() {
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={["/retention"]}>
        <RetentionInfo />
      </MemoryRouter>
    </I18nProvider>,
  );
}

describe("Retention periods page", () => {
  beforeEach(() => {
    localStorage.setItem("skriptor.locale", "de");
    auth.me = null;
    response = json(policy(true));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        expect(url).toMatch(/\/api\/privacy\/policy$/);
        return response;
      }),
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it("shows the configured periods without a sign-in", async () => {
    renderPage();
    expect(await screen.findByText("Derzeit eingestellt")).toBeInTheDocument();
    // Transcripts and job entries: 30 days each.
    expect(screen.getAllByText("30 Tage nach Ende des Auftrags")).toHaveLength(2);
    expect(screen.getByText("7 Tage nach Ende des Auftrags")).toBeInTheDocument();
    expect(screen.getByText(/kurz nach Ende des Auftrags, spätestens 3 Tage/)).toBeInTheDocument();
    expect(screen.getByText(/IP-Adressen: 30 Tage/)).toBeInTheDocument();
    const back = screen.getByRole("link", { name: "Zur Anmeldung" });
    expect(back).toHaveAttribute("href", "/login");
    // It stands alone: a 44px touch target below 1180px (styles.css).
    expect(back).toHaveClass("touch-link");
    // The operator's notice is linked; the page does not link to itself.
    expect(screen.getByRole("link", { name: "Datenschutzhinweise" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Aufbewahrungsfristen" })).not.toBeInTheDocument();
  });

  it("says that nothing is deleted by period while retention is not active", async () => {
    response = json(policy(false));
    renderPage();
    expect(await screen.findByText(/Derzeit werden Daten nicht automatisch nach Fristen gelöscht/)).toBeInTheDocument();
    expect(screen.queryByText("Originalaufnahmen")).not.toBeInTheDocument();
  });

  it("leads back to the application when signed in", async () => {
    auth.me = { email: "a@example.com", role: "user" } as Me;
    renderPage();
    expect(await screen.findByRole("link", { name: "Zurück zur Anwendung" })).toHaveAttribute("href", "/");
  });

  it("reports a failed load", async () => {
    response = json({ detail: "boom" }, 500);
    renderPage();
    expect(await screen.findByText("Die Fristen konnten nicht geladen werden.")).toBeInTheDocument();
    // It replaces the spinner: announced, like the other pages' errors.
    expect(screen.getByRole("alert")).toHaveTextContent("Die Fristen konnten nicht geladen werden.");
    expect(screen.queryByRole("status")).toBeNull();
  });

  // The spinner alone was an empty span to screen readers.
  it("says that it is loading until the periods are there", async () => {
    renderPage();
    const status = screen.getByRole("status");
    expect(status).toHaveClass("spinner");
    expect(status).toHaveTextContent("Wird geladen …");
    expect(await screen.findByText("Derzeit eingestellt")).toBeInTheDocument();
    expect(status).not.toBeInTheDocument();
  });
});
