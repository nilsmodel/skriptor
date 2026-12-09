// Display formatting shared by the pages.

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

// The steps of formatBytes stay binary, as the app has always counted: 1 kB
// here is 1024 bytes (Intl has no kibibyte). `symbol` is for the fallback.
const BYTE_UNITS = [
  { size: 1024 ** 3, unit: "gigabyte", symbol: "GB" },
  { size: 1024 ** 2, unit: "megabyte", symbol: "MB" },
  { size: 1024, unit: "kilobyte", symbol: "kB" },
] as const;

// A size in the interface language `lang`, like the dates: "1,5 MB" in
// German, "1,5 Mo" in French, with at most one decimal. Below 1 kB the bytes
// are written out ("512 bytes", "512 octets"): the short English unit would
// read "512 byte".
export function formatBytes(n: number, lang: string): string {
  const where = locale(lang);
  const step = BYTE_UNITS.find(({ size }) => n >= size);
  const value = step ? n / step.size : n;
  try {
    return new Intl.NumberFormat(where, {
      style: "unit",
      unit: step?.unit ?? "byte",
      unitDisplay: step ? "short" : "long",
      maximumFractionDigits: 1,
    }).format(value);
  } catch {
    // Safari before 14.1 (the build still targets 14) rejects style "unit"
    // with a RangeError: the number is still written in the language.
    return `${new Intl.NumberFormat(where, { maximumFractionDigits: 1 }).format(value)} ${step?.symbol ?? "B"}`;
  }
}

// A day without the time (deletion dates are lower bounds, the time adds nothing).
export function formatDate(iso: string, lang: string): string {
  return new Date(iso).toLocaleDateString(locale(lang));
}

export function formatDateTime(iso: string, lang: string): string {
  return new Date(iso).toLocaleString(locale(lang));
}
