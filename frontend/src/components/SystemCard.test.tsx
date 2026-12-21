import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { SystemInfo } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import { SHA, systemInfo, updateStatus } from "../test/systemFixtures";
import SystemCard from "./SystemCard";

let answer: () => Response;
const paths: string[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  paths.length = 0;
  answer = () => json(systemInfo());
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      paths.push(url.replace(/^.*\/api/, ""));
      return answer();
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderCard(info?: SystemInfo) {
  if (info) answer = () => json(info);
  render(
    <I18nProvider>
      <SystemCard />
    </I18nProvider>,
  );
}

function expectExternal(link: HTMLElement, href: string) {
  expect(link).toHaveAttribute("href", href);
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
}

describe("Admin: system card", () => {
  it("shows the version, the short build with the full SHA as its title, and the releases link", async () => {
    renderCard(systemInfo({ revision: SHA }));
    expect(await screen.findByText("0.3.0")).toBeInTheDocument();
    const build = screen.getByText("0123456");
    expect(build).toHaveAttribute("title", SHA);
    const releases = screen.getByRole("link", { name: "Alle Versionen auf GitHub" });
    expectExternal(releases, "https://github.com/example-org/skriptor/releases");
    // It stands alone: a 44px touch target below 1180px (styles.css).
    expect(releases).toHaveClass("touch-link");
    expect(paths).toEqual(["/admin/system"]);
  });

  it("says the build is unknown outside a release archive", async () => {
    renderCard(systemInfo({ revision: null }));
    expect(await screen.findByText("unbekannt (kein Release-Archiv)")).toBeInTheDocument();
  });

  it("with the check off: only the releases link and a hint", async () => {
    renderCard(systemInfo({ update_check: false, update: null }));
    expect(await screen.findByText(/automatische Prüfung auf neue Versionen ist aus \(UPDATE_CHECK\)/)).toBeInTheDocument();
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.queryByText("Updates")).toBeNull();
    expect(screen.queryByText(/Neue Version/)).toBeNull();
  });

  it("highlights an available release with a link to it", async () => {
    renderCard(
      systemInfo({
        update_check: true,
        update: updateStatus({
          state: "available",
          latest: "v0.4.0",
          release_url: "https://github.com/example-org/skriptor/releases/tag/v0.4.0",
        }),
      }),
    );
    const note = await screen.findByText("Neue Version v0.4.0 verfügbar");
    expect(note.closest(".alert")).toHaveClass("info");
    const notes = screen.getByRole("link", { name: "Details auf GitHub" });
    expectExternal(notes, "https://github.com/example-org/skriptor/releases/tag/v0.4.0");
    // Part of the alert's sentence, so it keeps the line's height.
    expect(notes).not.toHaveClass("touch-link");
    expect(screen.getByRole("link", { name: "Alle Versionen auf GitHub" })).toBeInTheDocument();
    expect(screen.queryByText(/UPDATE_CHECK/)).toBeNull();
  });

  it("says when it is up to date, with the time of the check", async () => {
    renderCard(systemInfo({ update_check: true, update: updateStatus({ state: "current" }) }));
    expect(await screen.findByText("Aktuell")).toBeInTheDocument();
    const time = new Date("2026-12-20T09:30:00Z").toLocaleString("de");
    expect(screen.getByText(`geprüft am ${time}`)).toBeInTheDocument();
    expect(screen.queryByText(/Neue Version/)).toBeNull();
  });

  it("reports a failed check and keeps the releases link", async () => {
    renderCard(
      systemInfo({
        update_check: true,
        update: updateStatus({ state: "error", latest: null, release_url: null }),
      }),
    );
    expect(await screen.findByText("Prüfung fehlgeschlagen")).toBeInTheDocument();
    // When it failed, and no cause guessed: one state for network, HTTP status and answer.
    const time = new Date("2026-12-20T09:30:00Z").toLocaleString("de");
    expect(screen.getByText(`geprüft am ${time}`)).toBeInTheDocument();
    expect(screen.getByText(/keine verwertbare Antwort; der Grund steht im Log der API \(update_check_failed\)/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Alle Versionen auf GitHub" })).toBeInTheDocument();
    expect(screen.queryByText("Aktuell")).toBeNull();
  });

  it("puts no link but one to github.com in an href", async () => {
    renderCard(
      systemInfo({
        releases_url: "javascript:alert(1)",
        update_check: true,
        update: updateStatus({ state: "available", latest: "v0.4.0", release_url: "https://evil.example/x" }),
      }),
    );
    expect(await screen.findByText("Neue Version v0.4.0 verfügbar")).toBeInTheDocument();
    expect(screen.queryAllByRole("link")).toHaveLength(0);
  });

  it("speaks the interface language", async () => {
    localStorage.setItem("skriptor.locale", "en");
    renderCard(systemInfo({ update_check: true, update: updateStatus({ state: "current" }) }));
    expect(await screen.findByText("Up to date")).toBeInTheDocument();
    expect(screen.getByText("unknown (no release archive)")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "All versions on GitHub" })).toBeInTheDocument();
  });

  it("shows an error when the information cannot be loaded", async () => {
    answer = () => json({ detail: "kaputt" }, 500);
    renderCard();
    expect(await screen.findByRole("alert")).toHaveTextContent("kaputt");
    expect(screen.queryByRole("link")).toBeNull();
  });
});
