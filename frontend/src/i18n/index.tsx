import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import de from "./de.yaml";
import en from "./en.yaml";
import fr from "./fr.yaml";

type Dict = Record<string, unknown>;
export const LOCALES: Record<string, Dict> = { de, en, fr };

// Each language by its own name, language.name in its file. A file without
// one has no entry here; the language select then shows its code.
export const LOCALE_NAMES: Record<string, string> = Object.fromEntries(
  Object.entries(LOCALES).flatMap(([code, dict]) => {
    const name = lookup(dict, "language.name");
    return name ? [[code, name]] : [];
  }),
);

const STORAGE_KEY = "skriptor.locale";

// Own keys only: a stored "constructor" or "toString" names no language.
function offered(l: string | null | undefined): l is string {
  return !!l && Object.prototype.hasOwnProperty.call(LOCALES, l);
}

// The visitor's own language: the one they picked here (stored), else their
// browser's if the interface offers it; null when neither applies.
function visitorChoice(): string | null {
  const stored = localStorage.getItem(STORAGE_KEY);
  if (offered(stored)) return stored;
  const nav = navigator.language?.slice(0, 2);
  return offered(nav) ? nav : null;
}

// For everyone else: the operator's DEFAULT_LOCALE if offered, else German.
function operatorDefault(defaultLocale: string | undefined): string {
  return offered(defaultLocale) ? defaultLocale : "de";
}

function lookup(dict: Dict, path: string): string | undefined {
  const value = path.split(".").reduce<unknown>((acc, k) => {
    if (acc && typeof acc === "object") return (acc as Dict)[k];
    return undefined;
  }, dict);
  return typeof value === "string" ? value : undefined;
}

function interpolate(s: string, vars?: Record<string, string | number>): string {
  if (!vars) return s;
  return s.replace(/\{(\w+)\}/g, (_, k) => (k in vars ? String(vars[k]) : `{${k}}`));
}

// The text of `key` for the count `n` in language `code`: `key_<form>` with
// the form Intl.PluralRules gives for `n` in that language ("one" is 1 in
// German and English, 0 and 1 in French), else `key_other` (French "many"
// for millions has no text of its own).
function pluralText(code: string, key: string, n: number): string | undefined {
  const dict = LOCALES[code];
  return lookup(dict, `${key}_${new Intl.PluralRules(code).select(n)}`) ?? lookup(dict, `${key}_other`);
}

interface I18n {
  lang: string;
  setLang: (l: string) => void;
  t: (key: string, vars?: Record<string, string | number>) => string;
  // A text that names a count `n`: `key_one`, `key_other` and so on, with {n}.
  tn: (key: string, n: number, vars?: Record<string, string | number>) => string;
  locales: string[];
}

const Ctx = createContext<I18n | null>(null);

// defaultLocale: the operator's DEFAULT_LOCALE (branding.default_locale). It
// arrives with /api/branding, after the first render.
export function I18nProvider({ children, defaultLocale }: { children: ReactNode; defaultLocale?: string }) {
  const [lang, setLangState] = useState<string>(() => visitorChoice() ?? operatorDefault(defaultLocale));

  // A default that arrives (or changes) later applies only to visitors without
  // a language of their own. It is not stored: a stored language is the
  // visitor's choice, and a new DEFAULT_LOCALE still reaches the others.
  useEffect(() => {
    if (visitorChoice() === null) setLangState(operatorDefault(defaultLocale));
  }, [defaultLocale]);

  // The page is marked with the interface's language from the start (the
  // visitor's or the operator's choice), not only after a switch: screen
  // readers pick their voice by it (WCAG 3.1.1). index.html's lang="de" covers
  // the time before.
  useEffect(() => {
    document.documentElement.setAttribute("lang", lang);
  }, [lang]);

  const setLang = useCallback((l: string) => {
    if (!offered(l)) return;
    localStorage.setItem(STORAGE_KEY, l);
    setLangState(l);
  }, []);

  const t = useCallback(
    (key: string, vars?: Record<string, string | number>): string => {
      const dict = LOCALES[lang] ?? LOCALES.de;
      const s = lookup(dict, key) ?? lookup(LOCALES.de, key) ?? key;
      return interpolate(s, vars);
    },
    [lang],
  );

  // A missing translation falls back to German as in t(), with German's forms.
  const tn = useCallback(
    (key: string, n: number, vars?: Record<string, string | number>): string => {
      const s = pluralText(lang, key, n) ?? pluralText("de", key, n) ?? key;
      return interpolate(s, { ...vars, n });
    },
    [lang],
  );

  const value = useMemo<I18n>(() => ({ lang, setLang, t, tn, locales: Object.keys(LOCALES) }), [lang, setLang, t, tn]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
