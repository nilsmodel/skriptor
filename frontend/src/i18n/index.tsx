import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import de from "./de.yaml";
import en from "./en.yaml";

type Dict = Record<string, unknown>;
export const LOCALES: Record<string, Dict> = { de: de as Dict, en: en as Dict };
export const LOCALE_NAMES: Record<string, string> = {
  de: (de as Dict).language ? ((de as Dict).language as Dict).name as string : "Deutsch",
  en: "English",
};

const STORAGE_KEY = "skriptor.locale";

function detectDefault(): string {
  const stored = localStorage.getItem(STORAGE_KEY);
  if (stored && LOCALES[stored]) return stored;
  const nav = navigator.language?.slice(0, 2);
  return nav && LOCALES[nav] ? nav : "de";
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

interface I18n {
  lang: string;
  setLang: (l: string) => void;
  t: (key: string, vars?: Record<string, string | number>) => string;
  locales: string[];
}

const Ctx = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<string>(detectDefault);

  // The page is marked with the interface's language from the start (a stored
  // or the browser's choice), not only after a switch: screen readers pick
  // their voice by it (WCAG 3.1.1). index.html's lang="de" covers the time before.
  useEffect(() => {
    document.documentElement.setAttribute("lang", lang);
  }, [lang]);

  const setLang = useCallback((l: string) => {
    if (!LOCALES[l]) return;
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

  const value = useMemo<I18n>(() => ({ lang, setLang, t, locales: Object.keys(LOCALES) }), [lang, setLang, t]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
