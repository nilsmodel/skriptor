import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { I18nProvider, LOCALE_NAMES, LOCALES, useI18n } from "./index";

const KEY = "skriptor.locale";

function browserLanguage(language: string | undefined) {
  vi.spyOn(navigator, "language", "get").mockReturnValue(language as string);
}

function Probe({ k = "login.title", vars }: { k?: string; vars?: Record<string, string | number> }) {
  const { lang, setLang, t, locales } = useI18n();
  return (
    <div>
      <span data-testid="lang">{lang}</span>
      <span data-testid="locales">{locales.join(",")}</span>
      <span data-testid="text">{t(k, vars)}</span>
      <button onClick={() => setLang("en")}>en</button>
      <button onClick={() => setLang("ja")}>ja</button>
    </div>
  );
}

function renderProbe(props: { k?: string; vars?: Record<string, string | number> } = {}) {
  return render(
    <I18nProvider>
      <Probe {...props} />
    </I18nProvider>,
  );
}

const text = (id: string) => screen.getByTestId(id).textContent;

beforeEach(() => {
  localStorage.clear();
  document.documentElement.setAttribute("lang", "de");
});
afterEach(() => vi.restoreAllMocks());

describe("language on start", () => {
  // index.html says lang="de"; the page must name the language it is shown in
  // from the start, not only after a switch, so screen readers use its voice.
  it("is the stored choice when it is a known language, and marks the page with it", () => {
    browserLanguage("de-DE");
    localStorage.setItem(KEY, "en");
    renderProbe();
    expect(text("lang")).toBe("en");
    expect(text("text")).toBe("Sign in");
    expect(document.documentElement).toHaveAttribute("lang", "en");
  });

  it("follows the browser when nothing usable is stored", () => {
    browserLanguage("en-GB");
    localStorage.setItem(KEY, "ja");
    renderProbe();
    expect(text("lang")).toBe("en");
    expect(document.documentElement).toHaveAttribute("lang", "en");
  });

  it("follows a French browser", () => {
    browserLanguage("fr-CA");
    renderProbe();
    expect(text("lang")).toBe("fr");
    expect(text("text")).toBe("Connexion");
    expect(document.documentElement).toHaveAttribute("lang", "fr");
  });

  it("is German for a browser language without a translation", () => {
    document.documentElement.setAttribute("lang", "en");
    browserLanguage("ja-JP");
    renderProbe();
    expect(text("lang")).toBe("de");
    expect(text("text")).toBe("Anmelden");
    expect(document.documentElement).toHaveAttribute("lang", "de");
  });

  it("is German when the browser names no language", () => {
    browserLanguage(undefined);
    renderProbe();
    expect(text("lang")).toBe("de");
  });

  it("ignores a stored name of an object property", () => {
    browserLanguage("en-GB");
    localStorage.setItem(KEY, "constructor");
    renderProbe();
    expect(text("lang")).toBe("en");
  });
});

// DEFAULT_LOCALE reaches the provider as branding.default_locale, after the
// first render (main.tsx). It is the language of visitors who chose none and
// whose browser asks for one the interface does not offer.
describe("the operator's default language", () => {
  function renderWithDefault(defaultLocale?: string) {
    const ui = (locale?: string) => (
      <I18nProvider defaultLocale={locale}>
        <Probe />
      </I18nProvider>
    );
    const { rerender } = render(ui(defaultLocale));
    return { brandingArrives: (locale: string) => rerender(ui(locale)) };
  }

  it("is switched to when the branding arrives, without storing it", () => {
    browserLanguage("ja-JP");
    const { brandingArrives } = renderWithDefault();
    expect(text("lang")).toBe("de");

    brandingArrives("en");
    expect(text("lang")).toBe("en");
    expect(text("text")).toBe("Sign in");
    expect(document.documentElement).toHaveAttribute("lang", "en");
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("applies from the start when it is known at the first render", () => {
    browserLanguage("ja-JP");
    // Every language rendered: a German first render that the effect corrects
    // afterwards would flash German texts.
    const rendered: string[] = [];
    function Spy() {
      rendered.push(useI18n().lang);
      return null;
    }
    render(
      <I18nProvider defaultLocale="en">
        <Spy />
      </I18nProvider>,
    );
    expect([...new Set(rendered)]).toEqual(["en"]);
    expect(document.documentElement).toHaveAttribute("lang", "en");
  });

  it("does not override a stored choice", () => {
    browserLanguage("ja-JP");
    localStorage.setItem(KEY, "de");
    const { brandingArrives } = renderWithDefault();
    brandingArrives("en");
    expect(text("lang")).toBe("de");
    expect(document.documentElement).toHaveAttribute("lang", "de");
  });

  it("does not override the browser's language when the interface offers it", () => {
    browserLanguage("de-AT");
    const { brandingArrives } = renderWithDefault();
    brandingArrives("en");
    expect(text("lang")).toBe("de");
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("is ignored when the interface does not offer it", () => {
    browserLanguage("ja-JP");
    const { brandingArrives } = renderWithDefault("constructor");
    expect(text("lang")).toBe("de");
    brandingArrives("it");
    expect(text("lang")).toBe("de");
    expect(document.documentElement).toHaveAttribute("lang", "de");
  });

  it("keeps a language the visitor picked before the branding arrived", () => {
    browserLanguage("ja-JP");
    const { brandingArrives } = renderWithDefault();
    fireEvent.click(screen.getByText("en"));
    brandingArrives("de");
    expect(text("lang")).toBe("en");
    expect(document.documentElement).toHaveAttribute("lang", "en");
  });
});

describe("setLang", () => {
  it("switches, stores the choice and sets the page language", () => {
    browserLanguage("de-DE");
    renderProbe();
    fireEvent.click(screen.getByText("en"));
    expect(text("lang")).toBe("en");
    expect(text("text")).toBe("Sign in");
    expect(localStorage.getItem(KEY)).toBe("en");
    expect(document.documentElement.getAttribute("lang")).toBe("en");
  });

  it("ignores a language without a dictionary", () => {
    browserLanguage("de-DE");
    renderProbe();
    fireEvent.click(screen.getByText("ja"));
    expect(text("lang")).toBe("de");
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(document.documentElement.getAttribute("lang")).toBe("de");
  });

  it("offers the languages that have a dictionary, by their own names", () => {
    renderProbe();
    expect(text("locales")).toBe("de,en,fr");
    expect(Object.keys(LOCALES)).toEqual(["de", "en", "fr"]);
    expect(LOCALE_NAMES).toEqual({ de: "Deutsch", en: "English", fr: "Français" });
  });
});

describe("t()", () => {
  beforeEach(() => localStorage.setItem(KEY, "en"));

  it("shows the key itself for an unknown key", () => {
    renderProbe({ k: "nope.missing" });
    expect(text("text")).toBe("nope.missing");
  });

  it("shows the key for a group and for a path through a text", () => {
    const { unmount } = renderProbe({ k: "nav" });
    expect(text("text")).toBe("nav");
    unmount();
    renderProbe({ k: "login.title.more" });
    expect(text("text")).toBe("login.title.more");
  });

  it("keeps a placeholder without a value, and all of them without values", () => {
    const { unmount } = renderProbe({ k: "dashboard.pager_range", vars: { from: 1, total: 42 } });
    expect(text("text")).toBe("1–{to} of 42");
    unmount();
    renderProbe({ k: "dashboard.pager_range" });
    expect(text("text")).toBe("{from}–{to} of {total}");
  });
});

function Counts({ k, counts }: { k: string; counts: number[] }) {
  const { tn } = useI18n();
  return <span data-testid="text">{counts.map((n) => tn(k, n)).join(" | ")}</span>;
}

function renderCounts(lang: string, k: string, counts: number[]) {
  localStorage.setItem(KEY, lang);
  return render(
    <I18nProvider>
      <Counts k={k} counts={counts} />
    </I18nProvider>,
  );
}

describe("tn()", () => {
  it("picks the text for the count by the rules of the interface language", () => {
    let view = renderCounts("en", "retention.days", [0, 1, 2]);
    expect(text("text")).toBe("0 days | 1 day | 2 days");
    view.unmount();

    view = renderCounts("de", "retention.days", [0, 1, 2]);
    expect(text("text")).toBe("0 Tage | 1 Tag | 2 Tage");
    view.unmount();

    // French counts 0 like 1; its own form for millions ("many") has no
    // text in the file and takes the plural.
    renderCounts("fr", "retention.days", [0, 1, 2, 1_000_000]);
    expect(text("text")).toBe("0 jour | 1 jour | 2 jours | 1000000 jours");
  });

  it("shows the key itself for a count text no language has", () => {
    renderCounts("en", "nope.count", [1, 2]);
    expect(text("text")).toBe("nope.count | nope.count");
  });
});

describe("tn() with an incomplete translation", () => {
  afterEach(() => {
    vi.doUnmock("./fr.yaml");
    vi.resetModules();
  });

  it("shows the German text, in German's forms, for a count text French lacks", async () => {
    vi.doMock("./fr.yaml", () => ({
      default: { upload: { files_one: "{n} fichier dans {folder}", files_other: "{n} fichiers dans {folder}" } },
    }));
    vi.resetModules();
    const i18n = await import("./index");
    localStorage.setItem(KEY, "fr");
    function Texts() {
      const { tn } = i18n.useI18n();
      const shown = [
        tn("upload.files", 0, { folder: "inbox" }),
        // The count fills {n}, also when the other values name one.
        tn("upload.files", 3, { folder: "inbox", n: 9 }),
        // German has 0 in the plural, French not.
        tn("retention.days", 0),
        tn("retention.days", 1),
      ];
      return <span data-testid="text">{shown.join(" | ")}</span>;
    }
    render(
      <i18n.I18nProvider>
        <Texts />
      </i18n.I18nProvider>,
    );
    expect(text("text")).toBe("0 fichier dans inbox | 3 fichiers dans inbox | 0 Tage | 1 Tag");
  });
});

describe("language names", () => {
  afterEach(() => {
    vi.doUnmock("./de.yaml");
    vi.resetModules();
  });

  it("come from each language's dictionary", async () => {
    vi.doMock("./de.yaml", () => ({ default: { language: { name: "Deutsch (Test)" } } }));
    vi.resetModules();
    const { LOCALE_NAMES: names } = await import("./index");
    expect(names).toEqual({ de: "Deutsch (Test)", en: "English", fr: "Français" });
  });

  // The language select then shows the code (Controls.test.tsx).
  it("leave out a language whose dictionary does not name it", async () => {
    vi.doMock("./de.yaml", () => ({ default: { login: { title: "Anmelden" } } }));
    vi.resetModules();
    const { LOCALE_NAMES: names } = await import("./index");
    expect(names).toEqual({ en: "English", fr: "Français" });
  });
});

describe("t() with an incomplete translation", () => {
  afterEach(() => {
    vi.doUnmock("./en.yaml");
    vi.resetModules();
  });

  // de.yaml and en.yaml have the same keys today; a text added to German only
  // must still show up in German, not as its key.
  it("shows the German text for a key the English dictionary lacks", async () => {
    vi.doMock("./en.yaml", () => ({ default: { login: { subtitle: "Only this one is translated" } } }));
    vi.resetModules();
    const i18n = await import("./index");
    localStorage.setItem(KEY, "en");
    function Texts() {
      const { lang, t } = i18n.useI18n();
      const shown = [lang, t("login.subtitle"), t("login.title"), t("nope.missing")];
      return <span data-testid="text">{shown.join(" | ")}</span>;
    }
    render(
      <i18n.I18nProvider>
        <Texts />
      </i18n.I18nProvider>,
    );
    expect(text("text")).toBe("en | Only this one is translated | Anmelden | nope.missing");
  });
});

describe("useI18n", () => {
  it("refuses to work outside the provider", () => {
    const quiet = (e: ErrorEvent) => e.preventDefault();
    window.addEventListener("error", quiet);
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      expect(() => render(<Probe />)).toThrow("useI18n must be used within I18nProvider");
    } finally {
      window.removeEventListener("error", quiet);
      consoleError.mockRestore();
    }
  });
});
