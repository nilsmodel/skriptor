import { afterEach, describe, expect, it, vi } from "vitest";
import { goTo, startDownload } from "./navigation";

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("goTo", () => {
  it("sends the browser to the given URL", () => {
    // jsdom performs only same-document navigations, so the target differs in its
    // fragment; the URL the browser ends up at is what goTo was given.
    window.history.replaceState(null, "", "/account");
    goTo(`${window.location.origin}/account#signed-out`);
    expect(window.location.href).toBe(`${window.location.origin}/account#signed-out`);
  });
});

describe("startDownload", () => {
  it("clicks a temporary link to the URL and removes it again", () => {
    const clicked: { href: string; rel: string; connected: boolean }[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push({ href: this.href, rel: this.rel, connected: this.isConnected });
    });
    const before = document.body.innerHTML;

    startDownload("/api/jobs/job-1/download/txt");

    expect(clicked).toEqual([
      { href: `${window.location.origin}/api/jobs/job-1/download/txt`, rel: "noopener", connected: true },
    ]);
    expect(document.body.innerHTML).toBe(before);
    expect(document.querySelector("a")).toBeNull();
  });
});
