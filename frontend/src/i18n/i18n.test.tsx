import { describe, expect, it } from "vitest";
import { render, screen, act } from "@testing-library/react";
import de from "./de.yaml";
import en from "./en.yaml";
import { I18nProvider, useI18n } from "./index";

function flatten(obj: Record<string, unknown>, prefix = ""): string[] {
  return Object.entries(obj).flatMap(([k, v]) => {
    const key = prefix ? `${prefix}.${k}` : k;
    return v && typeof v === "object" ? flatten(v as Record<string, unknown>, key) : [key];
  });
}

describe("i18n language files", () => {
  it("German and English define exactly the same keys (translation parity)", () => {
    const deKeys = flatten(de).sort();
    const enKeys = flatten(en).sort();
    const missingInEn = deKeys.filter((k) => !enKeys.includes(k));
    const missingInDe = enKeys.filter((k) => !deKeys.includes(k));
    expect(missingInEn, `keys missing in en.yaml: ${missingInEn}`).toEqual([]);
    expect(missingInDe, `keys missing in de.yaml: ${missingInDe}`).toEqual([]);
  });

  it("has only non-empty string values", () => {
    for (const [name, dict] of [["de", de], ["en", en]] as const) {
      for (const key of flatten(dict as Record<string, unknown>)) {
        const val = key.split(".").reduce<unknown>((a, k) => (a as Record<string, unknown>)?.[k], dict);
        // t() only returns strings: a bare `key:` (null) or a number would show the key.
        expect(typeof val, `${name}:${key} is not a string`).toBe("string");
        expect(String(val).length, `${name}:${key} is empty`).toBeGreaterThan(0);
      }
    }
  });

  it("are loaded without anchors, aliases or merge keys", async () => {
    // The YAML loader in vite.config.ts rejects aliases, so `<<: *base` fails
    // instead of becoming a literal "<<" key.
    await expect(import("./fixtures/merge-key.yaml")).rejects.toThrow(/maxAliases/);
  });
});

function Probe() {
  const { t, setLang } = useI18n();
  return (
    <div>
      <span data-testid="title">{t("login.title")}</span>
      <span data-testid="range">{t("dashboard.pager_range", { from: 1, to: 20, total: 42 })}</span>
      <button onClick={() => setLang("en")}>en</button>
    </div>
  );
}

describe("t()", () => {
  it("resolves keys, interpolates vars, and switches language", () => {
    localStorage.setItem("skriptor.locale", "de");
    render(
      <I18nProvider>
        <Probe />
      </I18nProvider>,
    );
    expect(screen.getByTestId("title").textContent).toBe("Anmelden");
    expect(screen.getByTestId("range").textContent).toBe("1–20 von 42");

    act(() => {
      screen.getByText("en").click();
    });
    expect(screen.getByTestId("title").textContent).toBe("Sign in");
    expect(screen.getByTestId("range").textContent).toBe("1–20 of 42");
  });
});
