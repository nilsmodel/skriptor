// Display formatting shared by the pages.

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

// Intl throws on a tag it cannot parse ("en-", "en_GB"); a hand-edited browser
// language must not break the page.
function wellFormed(tag: string): boolean {
  try {
    Intl.getCanonicalLocales(tag);
    return true;
  } catch {
    return false;
  }
}

// Dates are written in the interface language `lang`, not in the browser's
// default locale: a French interface in an English browser shows French dates.
// The browser's first language with the same primary subtag keeps the
// visitor's region (en-GB, fr-CH); without one, the interface language itself.
// Every browser the build targets has navigator.languages, but a privacy
// add-on may remove it: that must not break the page either.
//
// `lang` is the caller's useI18n().lang, not <html lang>: the provider sets
// that in an effect, after its children have rendered, so after a switch they
// would still format in the previous language.
function locale(lang: string): string {
  const tags: readonly string[] = navigator.languages ?? [];
  return tags.find((tag) => tag.split("-")[0].toLowerCase() === lang && wellFormed(tag)) ?? lang;
}

// A day without the time (deletion dates are lower bounds, the time adds nothing).
export function formatDate(iso: string, lang: string): string {
  return new Date(iso).toLocaleDateString(locale(lang));
}

export function formatDateTime(iso: string, lang: string): string {
  return new Date(iso).toLocaleString(locale(lang));
}
