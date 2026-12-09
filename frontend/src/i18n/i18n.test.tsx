import { describe, expect, it } from "vitest";
import { render, screen, act } from "@testing-library/react";
import de from "./de.yaml";
import en from "./en.yaml";
import fr from "./fr.yaml";
import { I18nProvider, useI18n } from "./index";

type Dict = Record<string, unknown>;
const FILES: [string, Dict][] = [
  ["de", de],
  ["en", en],
  ["fr", fr],
];

function flatten(obj: Dict, prefix = ""): string[] {
  return Object.entries(obj).flatMap(([k, v]) => {
    const key = prefix ? `${prefix}.${k}` : k;
    return v && typeof v === "object" ? flatten(v as Dict, key) : [key];
  });
}

const valueOf = (dict: Dict, key: string) =>
  key.split(".").reduce<unknown>((a, k) => (a as Dict | undefined)?.[k], dict);

const placeholders = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

describe("i18n language files", () => {
  it("define exactly the same keys (translation parity)", () => {
    const deKeys = flatten(de).sort();
    for (const [name, dict] of FILES) {
      const keys = flatten(dict).sort();
      const missing = deKeys.filter((k) => !keys.includes(k));
      const extra = keys.filter((k) => !deKeys.includes(k));
      expect(missing, `keys missing in ${name}.yaml: ${missing}`).toEqual([]);
      expect(extra, `keys in ${name}.yaml but not in de.yaml: ${extra}`).toEqual([]);
    }
  });

  it("use the same placeholders in every language", () => {
    for (const key of flatten(de)) {
      const expected = placeholders(String(valueOf(de, key)));
      for (const [name, dict] of FILES) {
        expect(placeholders(String(valueOf(dict, key))), `${name}:${key}`).toEqual(expected);
      }
    }
  });

  // tn() takes `key_other` for a form without a text of its own (French
  // "many"), so a count text must not lack it.
  it("give every count text an _other form", () => {
    const keys = flatten(de);
    for (const key of keys.filter((k) => /_(zero|one|two|few|many)$/.test(k))) {
      expect(keys, key).toContain(key.replace(/_[a-z]+$/, "_other"));
    }
  });

  it("has only non-empty string values", () => {
    for (const [name, dict] of FILES) {
      for (const key of flatten(dict)) {
        const val = valueOf(dict, key);
        // t() only returns strings: a bare `key:` (null) or a number would show the key.
        expect(typeof val, `${name}:${key} is not a string`).toBe("string");
        expect(String(val).length, `${name}:${key} is empty`).toBeGreaterThan(0);
      }
    }
  });

  // The French documentation quotes these texts, so they keep one style: a
  // no-break space (U+00A0) before : ; ! ? and inside « », no other space next
  // to it, and the typographic apostrophe ’.
  it("write French with French typography", () => {
    const wrong = /[^\u00a0][:;!?]|«[^\u00a0]|[^\u00a0]»| \u00a0|\u00a0 |'/;
    for (const key of flatten(fr)) {
      expect(String(valueOf(fr, key)), `fr:${key}`).not.toMatch(wrong);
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
      <button onClick={() => setLang("fr")}>fr</button>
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

    act(() => {
      screen.getByText("fr").click();
    });
    expect(screen.getByTestId("title").textContent).toBe("Connexion");
    expect(screen.getByTestId("range").textContent).toBe("1–20 sur 42");
  });
});
