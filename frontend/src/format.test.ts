import { afterEach, describe, expect, it, vi } from "vitest";
import { formatBytes, formatDate, formatDateTime } from "./format";

// Node fixes the time zone when it starts, so the test stands in for a browser
// in `timeZone` (a call without its own time zone gets it) that lists
// `languages` as the visitor's languages.
function browser(languages: string[], timeZone = "UTC") {
  vi.spyOn(navigator, "languages", "get").mockReturnValue(languages);
  const day = Date.prototype.toLocaleDateString;
  const full = Date.prototype.toLocaleString;
  vi.spyOn(Date.prototype, "toLocaleDateString").mockImplementation(function (
    this: Date,
    locales?: Intl.LocalesArgument,
    options?: Intl.DateTimeFormatOptions,
  ) {
    return day.call(this, locales, { timeZone, ...options });
  });
  vi.spyOn(Date.prototype, "toLocaleString").mockImplementation(function (
    this: Date,
    locales?: Intl.LocalesArgument,
    options?: Intl.DateTimeFormatOptions,
  ) {
    return full.call(this, locales, { timeZone, ...options });
  });
}

// CLDR separates number and unit with a space, a no-break space or a narrow
// one (French, German "GB"), and ICU versions differ: the tests compare them
// as plain spaces.
const bytes = (n: number, lang: string) => formatBytes(n, lang).replace(/\s/g, " ");

describe("formatBytes", () => {
  afterEach(() => vi.restoreAllMocks());

  it("picks the unit by size, with the units' boundaries at 1024", () => {
    browser(["en-US"]);
    expect(bytes(0, "en")).toBe("0 bytes");
    expect(bytes(1, "en")).toBe("1 byte");
    expect(bytes(1023, "en")).toBe("1,023 bytes");
    expect(bytes(1024, "en")).toBe("1 kB");
    expect(bytes(1536, "en")).toBe("1.5 kB");
    expect(bytes(1024 ** 2 - 1, "en")).toBe("1,024 kB");
    expect(bytes(1024 ** 2, "en")).toBe("1 MB");
    expect(bytes(250 * 1024 ** 2, "en")).toBe("250 MB");
    expect(bytes(1024 ** 3, "en")).toBe("1 GB");
    expect(bytes(2.5 * 1024 ** 3, "en")).toBe("2.5 GB");
    expect(bytes(2048 * 1024 ** 3, "en")).toBe("2,048 GB");
  });

  it("writes number and unit in the interface language, not the browser's", () => {
    browser(["en-US", "en"]);
    expect(bytes(1023, "de")).toBe("1.023 Byte");
    expect(bytes(1536, "de")).toBe("1,5 kB");
    expect(bytes(2.5 * 1024 ** 3, "de")).toBe("2,5 GB");

    expect(bytes(1, "fr")).toBe("1 octet");
    expect(bytes(1023, "fr")).toBe("1 023 octets");
    expect(bytes(1536, "fr")).toBe("1,5 ko");
    expect(bytes(3 * 1024 ** 2, "fr")).toBe("3 Mo");
    expect(bytes(2.5 * 1024 ** 3, "fr")).toBe("2,5 Go");
  });

  it("keeps the region of the browser's first language in the interface language", () => {
    browser(["de-CH", "en-GB"]);
    expect(bytes(1536, "de")).toBe("1.5 kB");
    expect(bytes(1536, "fr")).toBe("1,5 ko");
  });

  it("still writes the number in the language where Intl has no units (Safari before 14.1)", () => {
    browser(["en-US"]);
    const NumberFormat = Intl.NumberFormat;
    vi.spyOn(Intl, "NumberFormat").mockImplementation(function (
      locales?: Intl.LocalesArgument,
      options?: Intl.NumberFormatOptions,
    ) {
      if (options?.style === "unit") throw new RangeError("style must be decimal, percent or currency");
      return new NumberFormat(locales, options);
    } as typeof Intl.NumberFormat);
    expect(bytes(1023, "de")).toBe("1.023 B");
    expect(bytes(1536, "de")).toBe("1,5 kB");
    expect(bytes(2.5 * 1024 ** 3, "en")).toBe("2.5 GB");
  });
});

describe("formatDate and formatDateTime", () => {
  const iso = "2026-12-01T10:05:00Z";

  afterEach(() => vi.restoreAllMocks());

  it("show the day, or the day and the time, in the interface language, not the browser's", () => {
    browser(["en-US", "en"]);
    expect(formatDate(iso, "de")).toBe("1.12.2026");
    expect(formatDateTime(iso, "de")).toBe("1.12.2026, 10:05:00");

    expect(formatDate(iso, "fr")).toBe("01/12/2026");
    expect(formatDateTime(iso, "fr")).toBe("01/12/2026 10:05:00");

    expect(formatDate(iso, "en")).toBe("12/1/2026");
    // ICU separates "AM" with a space or a narrow no-break space, depending on its version.
    expect(formatDateTime(iso, "en")).toMatch(/^12\/1\/2026, 10:05:00\sAM$/);
  });

  it("keep the region of the browser's first language in the interface language", () => {
    browser(["de-DE", "en-GB", "en-US"]);
    expect(formatDate(iso, "en")).toBe("01/12/2026");
    expect(formatDateTime(iso, "en")).toBe("01/12/2026, 10:05:00");
    expect(formatDate(iso, "de")).toBe("1.12.2026");

    vi.restoreAllMocks();
    browser(["de-CH", "fr-CH"]);
    expect(formatDate(iso, "fr")).toBe("01.12.2026");
    expect(formatDateTime(iso, "fr")).toBe("01.12.2026 10:05:00");
  });

  it("compare the primary subtag whole and in any case, and skip tags Intl rejects", () => {
    // "en_GB" and "en-" would throw in Intl; "eng" is another language.
    browser(["en_GB", "en-", "eng", "EN-gb"]);
    expect(formatDate(iso, "en")).toBe("01/12/2026");

    vi.restoreAllMocks();
    browser(["en-", "fr-CH"]);
    expect(formatDate(iso, "en")).toBe("12/1/2026");
  });

  it("use the interface language itself when the browser lists no languages", () => {
    browser([]);
    expect(formatDate(iso, "fr")).toBe("01/12/2026");

    vi.restoreAllMocks();
    // A privacy add-on may remove the list altogether.
    browser(undefined as unknown as string[]);
    expect(formatDate(iso, "de")).toBe("1.12.2026");
  });

  it("use the browser's time zone, also for the day", () => {
    browser(["de-DE"], "Europe/Berlin");
    // 23:30 UTC is already the next day in Berlin (UTC+1 in December).
    expect(formatDate("2026-12-01T23:30:00Z", "de")).toBe("2.12.2026");
    expect(formatDateTime("2026-12-01T23:30:00Z", "de")).toBe("2.12.2026, 00:30:00");
  });
});
