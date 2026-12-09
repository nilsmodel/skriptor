import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Job } from "../api";
import { I18nProvider } from "../i18n";
import { job, json } from "../test/retentionFixtures";
import Dashboard from "./Dashboard";

let jobs: Job[];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = url.replace(/^.*\/api/, "");
      if (path === "/jobs/capabilities") {
        return json({
          models: ["base"],
          default_model: "base",
          formats: ["txt"],
          diarization_available: false,
          max_upload_bytes: 1024,
          max_audio_seconds: 60,
          accepted_media: [".wav"],
        });
      }
      return json({ jobs, total: jobs.length });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Dashboard: deletion date line", () => {
  it("shows when each job's data goes, under its creation date", async () => {
    jobs = [
      job({
        id: "a",
        original_filename: "kept.wav",
        artifacts_expire_at: "2026-12-01T10:05:00Z",
        expires_at: "2027-01-01T10:05:00Z",
      }),
      job({ id: "b", original_filename: null, artifacts: [], artifacts_purged_at: "2026-12-01T11:00:00Z" }),
      job({ id: "c", original_filename: "running.wav", status: "running" }),
    ];
    render(
      <I18nProvider>
        <MemoryRouter>
          <Dashboard />
        </MemoryRouter>
      </I18nProvider>,
    );
    const kept = (await screen.findByText("kept.wav")).closest("tr")!;
    const date = new Date("2026-12-01T10:05:00Z").toLocaleDateString("de");
    const line = within(kept).getByText(`gelöscht ab ${date}`);
    expect(line.closest("td")).toHaveAttribute("data-label", "Erstellt");
    // Under the creation time, also German although jsdom's browser speaks en-US.
    const createdAt = new Date("2026-11-01T10:00:00Z").toLocaleString("de");
    expect(within(line.closest("td")!).getByText(createdAt)).toBeInTheDocument();

    // The filename went with the results: the same fallback title as the job page,
    // which also names the link to the job.
    const created = new Date("2026-11-01T10:00:00Z").toLocaleDateString("de");
    const title = screen.getByRole("link", { name: `Transkription vom ${created}` });
    expect(title).toHaveAttribute("href", "/jobs/b");
    const purged = title.closest("tr")!;
    expect(within(purged).getByText("Ergebnisse gelöscht")).toBeInTheDocument();

    const running = screen.getByText("running.wav").closest("tr")!;
    expect(within(running).queryByText(/gelöscht/)).toBeNull();
  });
});
