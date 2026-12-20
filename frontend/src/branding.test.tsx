import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { BrandingProvider, refreshBranding, useBranding, usePageTitle, type Branding } from "./branding";
import { json } from "./test/retentionFixtures";

const ACME: Branding = {
  name: "Acme Transcribe",
  org: "Acme Inc.",
  org_short: "Acme",
  org_url: "https://acme.example.com",
  logo_light: "/brand/light.svg",
  logo_dark: "//brand/dark.svg",
  primary: "#ff0000",
  primary_dark: "#880000",
  support_email: "help@acme.example.com",
  default_locale: "en",
};

let branding: () => Promise<Response>;
const requested: string[] = [];

beforeEach(() => {
  requested.length = 0;
  branding = async () => json(ACME);
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      requested.push(url);
      return branding();
    }),
  );
  document.head.querySelectorAll("link[rel='icon']").forEach((l) => l.remove());
  document.title = "";
  document.documentElement.style.removeProperty("--brand");
  document.documentElement.style.removeProperty("--brand-dark");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

function Probe() {
  const { branding: b, logoSrc } = useBranding();
  return (
    <div>
      <span data-testid="name">{b.name}</span>
      <span data-testid="light">{logoSrc("light")}</span>
      <span data-testid="dark">{logoSrc("dark")}</span>
    </div>
  );
}

function renderProbe() {
  return render(
    <BrandingProvider>
      <Probe />
    </BrandingProvider>,
  );
}

const text = (id: string) => screen.getByTestId(id).textContent;
const cssVar = (name: string) => document.documentElement.style.getPropertyValue(name);
const icons = () => Array.from(document.head.querySelectorAll<HTMLLinkElement>("link[rel='icon']"));

describe("BrandingProvider", () => {
  it("shows the default branding until the server's arrives", () => {
    branding = () => new Promise(() => {});
    renderProbe();
    expect(requested).toEqual(["/api/branding"]);
    expect(text("name")).toBe("Skriptor");
    expect(text("light")).toBe("/logo.svg");
    expect(text("dark")).toBe("/logo-dark.svg");
    // The tab title belongs to the pages (usePageTitle).
    expect(document.title).toBe("");
    expect(cssVar("--brand")).toBe("#2563eb");
    expect(cssVar("--brand-dark")).toBe("#5b7cfa");
    // No icon link in the page yet: one is added for the logo.
    expect(icons().map((l) => l.getAttribute("href"))).toEqual(["/logo.svg"]);
  });

  it("applies the server's branding to the page, the colours and the tab icon", async () => {
    renderProbe();
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    expect(document.title).toBe("");
    expect(cssVar("--brand")).toBe("#ff0000");
    expect(cssVar("--brand-dark")).toBe("#880000");
    // Leading slashes of the configured file names are dropped (BASE_URL ends in "/").
    expect(text("light")).toBe("/brand/light.svg");
    expect(text("dark")).toBe("/brand/dark.svg");
    expect(icons().map((l) => l.getAttribute("href"))).toEqual(["/brand/light.svg"]);
  });

  it("points the page's existing icon link at the logo instead of adding one", async () => {
    document.head.insertAdjacentHTML("beforeend", '<link rel="icon" href="/static.svg" type="image/svg+xml" />');
    renderProbe();
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    expect(icons()).toHaveLength(1);
    expect(icons()[0].getAttribute("href")).toBe("/brand/light.svg");
    expect(icons()[0].type).toBe("image/svg+xml");
  });

  it("leaves an icon link alone that already points at the logo", async () => {
    // index.html ships <link rel="icon" href="/logo.svg">, the default logo; the
    // server's branding keeps it. Neither the defaults nor the server's branding
    // may rewrite the link.
    document.head.insertAdjacentHTML("beforeend", '<link rel="icon" href="/logo.svg" />');
    const records: MutationRecord[] = [];
    const observer = new MutationObserver((r) => records.push(...r));
    observer.observe(icons()[0], { attributes: true });
    branding = async () => json({ ...ACME, logo_light: "logo.svg" });

    renderProbe();
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    records.push(...observer.takeRecords());
    observer.disconnect();

    expect(records.map((r) => r.attributeName)).toEqual([]);
    expect(icons().map((l) => l.getAttribute("href"))).toEqual(["/logo.svg"]);
  });

  it("keeps the defaults when the branding cannot be loaded", async () => {
    branding = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderProbe();
    await waitFor(() => expect(requested).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 0));
    expect(text("name")).toBe("Skriptor");
    expect(cssVar("--brand")).toBe("#2563eb");
  });

  it("prefixes the logos with the deploy base path, without a double slash", async () => {
    vi.stubEnv("BASE_URL", "/whisperx/");
    renderProbe();
    expect(text("light")).toBe("/whisperx/logo.svg");
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    expect(text("light")).toBe("/whisperx/brand/light.svg");
    expect(text("dark")).toBe("/whisperx/brand/dark.svg");
    expect(icons().map((l) => l.getAttribute("href"))).toEqual(["/whisperx/brand/light.svg"]);
  });
});

describe("refreshBranding", () => {
  it("fetches the branding again, e.g. after the admin area saved new legal links", async () => {
    renderProbe();
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    branding = async () => json({ ...ACME, name: "Acme Renamed" });
    await act(async () => refreshBranding());
    await waitFor(() => expect(text("name")).toBe("Acme Renamed"));
    expect(requested).toEqual(["/api/branding", "/api/branding"]);
  });

  it("keeps what is shown when the new fetch fails", async () => {
    renderProbe();
    await waitFor(() => expect(text("name")).toBe("Acme Transcribe"));
    branding = async () => {
      throw new TypeError("Failed to fetch");
    };
    await act(async () => refreshBranding());
    expect(requested).toHaveLength(2);
    expect(text("name")).toBe("Acme Transcribe");
    expect(cssVar("--brand")).toBe("#ff0000");
  });

  it("stops listening when the provider goes, and ignores a late answer", async () => {
    let arrive!: (r: Response) => void;
    branding = () => new Promise((r) => (arrive = r));
    const { unmount } = renderProbe();
    unmount();
    await act(async () => arrive(json(ACME)));
    // The answer after unmounting is not applied to the page.
    expect(cssVar("--brand")).toBe("#2563eb");
    refreshBranding();
    expect(requested).toEqual(["/api/branding"]);
  });
});

describe("usePageTitle", () => {
  function Page({ title }: { title: string }) {
    usePageTitle(title);
    return null;
  }

  const renderPage = (title: string) =>
    render(
      <BrandingProvider>
        <Page title={title} />
      </BrandingProvider>,
    );

  it("names the page and the brand in the tab title, also once the server's brand arrives", async () => {
    let arrive!: (r: Response) => void;
    branding = () => new Promise((r) => (arrive = r));
    const { rerender } = renderPage("Sign in");
    expect(document.title).toBe("Sign in – Skriptor");

    await act(async () => arrive(json(ACME)));
    expect(document.title).toBe("Sign in – Acme Transcribe");

    rerender(
      <BrandingProvider>
        <Page title="Account" />
      </BrandingProvider>,
    );
    expect(document.title).toBe("Account – Acme Transcribe");
  });

  it("keeps the page's title when the server's branding keeps the default name", async () => {
    // The provider used to set the brand name alone once the branding arrived,
    // overwriting the page's title when the name had not changed.
    branding = async () => json({ ...ACME, name: "Skriptor" });
    renderPage("Sign in");
    await waitFor(() => expect(cssVar("--brand")).toBe("#ff0000"));
    expect(document.title).toBe("Sign in – Skriptor");
  });
});

describe("useBranding", () => {
  it("refuses to work outside the provider", () => {
    const quiet = (e: ErrorEvent) => e.preventDefault();
    window.addEventListener("error", quiet);
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      expect(() => render(<Probe />)).toThrow("useBranding must be used within BrandingProvider");
    } finally {
      window.removeEventListener("error", quiet);
      consoleError.mockRestore();
    }
  });
});
