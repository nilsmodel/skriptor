import { LOCALE_NAMES, useI18n } from "../i18n";
import { useTheme, type Theme } from "../theme";

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const { t } = useI18n();
  const opts: { v: Theme; label: string }[] = [
    { v: "light", label: t("theme.light") },
    { v: "dark", label: t("theme.dark") },
    { v: "auto", label: t("theme.auto") },
  ];
  return (
    <div className="seg" role="group" aria-label={t("theme.label")}>
      {opts.map((o) => (
        <button
          key={o.v}
          type="button"
          className={theme === o.v ? "on" : ""}
          aria-pressed={theme === o.v}
          onClick={() => setTheme(o.v)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function LanguageSelect() {
  const { lang, setLang, locales, t } = useI18n();
  // Named in the page's language; each option names its language in that
  // language and says so, for the matching voice (WCAG 3.1.2).
  return (
    <select
      className="lang-select"
      value={lang}
      onChange={(e) => setLang(e.target.value)}
      aria-label={t("language.label")}
    >
      {locales.map((l) => (
        <option key={l} value={l} lang={l}>
          {LOCALE_NAMES[l] ?? l}
        </option>
      ))}
    </select>
  );
}

export function Controls() {
  return (
    <div className="controls">
      <LanguageSelect />
      <ThemeToggle />
    </div>
  );
}
