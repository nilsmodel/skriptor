import { afterEach, describe, expect, it, vi } from "vitest";
import { formatBytes, formatDate, formatDateTime } from "./format";

describe("formatBytes", () => {
  it("picks the unit by size, with the units' boundaries at 1024", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1024 ** 2 - 1)).toBe("1024.0 KB");
    expect(formatBytes(1024 ** 2)).toBe("1.0 MB");
    expect(formatBytes(250 * 1024 ** 2)).toBe("250.0 MB");
    expect(formatBytes(1024 ** 3)).toBe("1.00 GB");
    expect(formatBytes(2.5 * 1024 ** 3)).toBe("2.50 GB");
  });
});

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
