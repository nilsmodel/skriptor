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

// The dates follow the browser's language and time zone. Node fixes both when it
// starts, so the test stands in for a browser set to `locale` in `timeZone`: a call
// without its own locale or time zone gets these.
function browserIn(locale: string, timeZone: string) {
  const day = Date.prototype.toLocaleDateString;
  const full = Date.prototype.toLocaleString;
  vi.spyOn(Date.prototype, "toLocaleDateString").mockImplementation(function (
    this: Date,
    locales?: Intl.LocalesArgument,
    options?: Intl.DateTimeFormatOptions,
  ) {
    return day.call(this, locales ?? locale, { timeZone, ...options });
  });
  vi.spyOn(Date.prototype, "toLocaleString").mockImplementation(function (
    this: Date,
    locales?: Intl.LocalesArgument,
    options?: Intl.DateTimeFormatOptions,
  ) {
    return full.call(this, locales ?? locale, { timeZone, ...options });
  });
}

describe("formatDate and formatDateTime", () => {
  const iso = "2026-12-01T10:05:00Z";

  afterEach(() => vi.restoreAllMocks());

  it("show the day, or the day and the time, in the browser's language", () => {
    browserIn("en-US", "UTC");
    expect(formatDate(iso)).toBe("12/1/2026");
    // ICU separates "AM" with a space or a narrow no-break space, depending on its version.
    expect(formatDateTime(iso)).toMatch(/^12\/1\/2026, 10:05:00\sAM$/);

    vi.restoreAllMocks();
    browserIn("de-DE", "UTC");
    expect(formatDate(iso)).toBe("1.12.2026");
    expect(formatDateTime(iso)).toBe("1.12.2026, 10:05:00");
  });

  it("use the browser's time zone, also for the day", () => {
    browserIn("de-DE", "Europe/Berlin");
    // 23:30 UTC is already the next day in Berlin (UTC+1 in December).
    expect(formatDate("2026-12-01T23:30:00Z")).toBe("2.12.2026");
    expect(formatDateTime("2026-12-01T23:30:00Z")).toBe("2.12.2026, 00:30:00");
  });
});
