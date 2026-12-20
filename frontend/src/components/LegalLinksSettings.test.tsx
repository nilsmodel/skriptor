import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { AdminSettings } from "../api";
import { BRANDING_EVENT, BrandingProvider } from "../branding";
import { I18nProvider } from "../i18n";
import { adminSettings, json } from "../test/retentionFixtures";
import { LegalLinks } from "./LegalLinks";
import LegalLinksSettings from "./LegalLinksSettings";

const PRIVACY = "https://example.com/datenschutz";
const IMPRINT = "/impressum.html";

let current: AdminSettings;
let saved: (body: Record<string, string>) => Promise<Response>;
const puts: Record<string, string>[] = [];

function settings(over: Partial<AdminSettings> = {}): AdminSettings {
  return { ...adminSettings(), privacy_url: PRIVACY, imprint_url: "", privacy_url_env: PRIVACY, ...over };
}

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  puts.length = 0;
  current = settings();
  saved = async (body) => {
    current = { ...current, ...body };
    return json(current);
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      if (path === "/branding") {
        return json({ name: "Skriptor", privacy_url: current.privacy_url, imprint_url: current.imprint_url });
      }
      if (init.method === "PUT") {
        const body = JSON.parse(String(init.body));
        puts.push(body);
        return saved(body);
      }
      return json(current);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderCard() {
  render(
    <I18nProvider>
      <LegalLinksSettings />
    </I18nProvider>,
  );
}

const privacyField = () => screen.findByRole("textbox", { name: "Datenschutzhinweise" });
const imprintField = () => screen.getByRole("textbox", { name: "Impressum" });
const saveButton = () => screen.getByRole("button", { name: "Links speichern" });

describe("Admin: legal links card", () => {
  it("shows the stored links, the .env values and the accepted forms", async () => {
    current = settings({ privacy_url_env: "", imprint_url_env: "/alt.html", imprint_url: IMPRINT });
    renderCard();
    const privacy = await privacyField();
    expect(screen.getByRole("heading", { name: "Rechtliche Links" })).toBeInTheDocument();
    expect(privacy).toHaveValue(PRIVACY);
    expect(imprintField()).toHaveValue(IMPRINT);
    // Paths on this host are allowed, so the fields are no URL inputs.
    expect(privacy).toHaveAttribute("type", "text");
    expect(privacy).toHaveAttribute("placeholder", "https://… oder /datenschutz.html");
    expect(privacy).toHaveAccessibleDescription(
      /^Eine absolute http\(s\)-URL oder ein Pfad .* Leer = kein Link\. Startwert aus der \.env \(PRIVACY_URL\): leer$/,
    );
    expect(imprintField()).toHaveAccessibleDescription(/Startwert aus der \.env \(IMPRINT_URL\): \/alt\.html$/);
    expect(saveButton()).toBeEnabled();
    expect(screen.queryByText(/LEGAL_LINKS_LOCKED/)).toBeNull();
  });

  it("saves the trimmed links, reports it and refreshes the branding", async () => {
    const refreshed = vi.fn();
    window.addEventListener(BRANDING_EVENT, refreshed);
    try {
      renderCard();
      const status = screen.getByRole("status");
      fireEvent.change(await privacyField(), { target: { value: "  /datenschutz.html " } });
      fireEvent.change(imprintField(), { target: { value: "https://example.com/impressum" } });
      fireEvent.click(saveButton());

      expect(await screen.findByText("Links gespeichert.")).toHaveClass("alert", "success");
      expect(screen.getByRole("status")).toBe(status);
      expect(puts).toEqual([{ privacy_url: "/datenschutz.html", imprint_url: "https://example.com/impressum" }]);
      expect(await privacyField()).toHaveValue("/datenschutz.html");
      expect(refreshed).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(BRANDING_EVENT, refreshed);
    }
  });

  it("removes a link when its field is emptied", async () => {
    renderCard();
    fireEvent.change(await privacyField(), { target: { value: "   " } });
    fireEvent.click(saveButton());
    expect(await screen.findByText("Links gespeichert.")).toBeInTheDocument();
    expect(puts).toEqual([{ privacy_url: "", imprint_url: "" }]);
    expect(await privacyField()).toHaveValue("");
  });

  it.each([
    ["javascript:alert(1)"],
    ["data:text/html,hi"],
    ["//evil.example/x"],
    ["/\\evil.example"],
    ["https://example.com/a b"],
    ["ftp://example.com/x"],
    ["example.com/datenschutz"],
  ])("refuses %j before anything is sent", async (bad) => {
    renderCard();
    const privacy = await privacyField();
    fireEvent.change(privacy, { target: { value: bad } });
    // No error while typing: it shows when saving.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(privacy).toHaveAttribute("aria-invalid", "false");
    fireEvent.click(saveButton());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Datenschutzhinweise: nur eine absolute http\(s\)-URL oder ein Pfad/);
    expect(privacy).toHaveAttribute("aria-invalid", "true");
    expect(imprintField()).toHaveAttribute("aria-invalid", "false");
    expect(privacy).toHaveFocus();
    expect(puts).toEqual([]);

    // The error follows the input once shown, and goes when the value is fixed.
    fireEvent.change(privacy, { target: { value: "/datenschutz.html" } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(privacy).toHaveAttribute("aria-invalid", "false");
  });

  it("refuses a link longer than the server takes, and names each wrong field", async () => {
    renderCard();
    fireEvent.change(await privacyField(), { target: { value: "/" + "a".repeat(2048) } });
    fireEvent.change(imprintField(), { target: { value: "mailto:x@example.com" } });
    fireEvent.click(saveButton());
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Datenschutzhinweise: höchstens 2048 Zeichen.")).toBeInTheDocument();
    expect(within(alert).getByText(/^Impressum: nur eine absolute/)).toBeInTheDocument();
    expect(puts).toEqual([]);
  });

  it("is read-only while the links are fixed in .env", async () => {
    current = settings({ legal_links_locked: true, imprint_url: IMPRINT, imprint_url_env: IMPRINT });
    renderCard();
    const privacy = await privacyField();
    expect(screen.getByText(/^Per \.env festgelegt \(LEGAL_LINKS_LOCKED=true\)/)).toHaveClass("alert", "info");
    expect(privacy).toBeDisabled();
    expect(privacy).toHaveValue(PRIVACY);
    expect(imprintField()).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Links speichern" })).toBeNull();
    // The fields show the .env values themselves: no "initial value" hint.
    expect(screen.queryByText(/Startwert aus der \.env/)).toBeNull();
    expect(privacy).toHaveAccessibleDescription(/^Eine absolute http\(s\)-URL/);
  });

  it("blocks the form while saving", async () => {
    let release: (r: Response) => void = () => {};
    saved = () => new Promise<Response>((resolve) => (release = resolve));
    renderCard();
    const privacy = await privacyField();
    fireEvent.click(saveButton());
    await waitFor(() => expect(privacy).toBeDisabled());
    expect(saveButton()).toBeDisabled();
    release(json(current));
    expect(await screen.findByText("Links gespeichert.")).toBeInTheDocument();
    expect(privacy).toBeEnabled();
  });

  it("shows the API's German reason when it refuses, and keeps the input", async () => {
    saved = async () =>
      json({ detail: "Die Links zu Datenschutzhinweisen und Impressum sind per .env festgelegt" }, 409);
    localStorage.setItem("skriptor.locale", "en");
    renderCard();
    const privacy = await screen.findByRole("textbox", { name: "Privacy notice" });
    fireEvent.change(privacy, { target: { value: "/privacy.html" } });
    fireEvent.click(screen.getByRole("button", { name: "Save links" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("per .env festgelegt");
    expect(alert).toHaveAttribute("lang", "de");
    expect(privacy).toHaveValue("/privacy.html");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("shows the reasons of a refused validation", async () => {
    saved = async () =>
      json({ detail: [{ type: "legal_link_invalid", loc: ["body", "privacy_url"], msg: "Der Link zu … muss …" }] }, 422);
    renderCard();
    fireEvent.change(await privacyField(), { target: { value: "https://example.com/x" } });
    fireEvent.click(saveButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("Der Link zu … muss …");
  });

  it("shows an error when the settings cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "kaputt" }, 500)));
    renderCard();
    expect(await screen.findByRole("alert")).toHaveTextContent("kaputt");
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("falls back to its own message when the settings cannot be reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    renderCard();
    expect(await screen.findByRole("alert")).toHaveTextContent("Die Links konnten nicht geladen werden.");
  });
});

describe("Admin: a saved link reaches the footer", () => {
  it("without reloading the page", async () => {
    render(
      <I18nProvider>
        <BrandingProvider>
          <MemoryRouter>
            <LegalLinksSettings />
            <LegalLinks retention={false} />
          </MemoryRouter>
        </BrandingProvider>
      </I18nProvider>,
    );
    expect(await screen.findByRole("link", { name: "Datenschutzhinweise" })).toHaveAttribute("href", PRIVACY);
    expect(screen.queryByRole("link", { name: "Impressum" })).toBeNull();

    fireEvent.change(imprintField(), { target: { value: IMPRINT } });
    fireEvent.click(saveButton());
    expect(await screen.findByRole("link", { name: "Impressum" })).toHaveAttribute("href", IMPRINT);
  });
});
