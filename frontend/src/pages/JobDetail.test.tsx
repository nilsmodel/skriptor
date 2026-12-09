import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { Job } from "../api";
import { I18nProvider } from "../i18n";
import { job, json } from "../test/retentionFixtures";
import JobDetail from "./JobDetail";

let current: Job;
let download: Response;
let fileFetch: Response;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  download = json({ url: "https://s3.example.com/transcripts/result.txt?sig" });
  fileFetch = new Response("Hallo Welt", { status: 200 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (!url.includes("/api")) return fileFetch;
      const path = url.replace(/^.*\/api/, "");
      if (path.startsWith("/jobs/job-1/download/")) return download;
      return json(current);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderJob() {
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={["/jobs/job-1"]}>
        <Routes>
          <Route path="/jobs/:id" element={<JobDetail />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

// German dates in the German interface, although jsdom's browser speaks en-US.
const day = (iso: string) => new Date(iso).toLocaleDateString("de");

describe("JobDetail: deletion dates", () => {
  it("shows until when results and entry are kept, and when the media went", async () => {
    current = job({
      artifacts_expire_at: "2026-12-01T10:05:00Z",
      expires_at: "2027-01-15T10:05:00Z",
      media_purged_at: "2026-11-01T10:15:00Z",
    });
    renderJob();
    expect(await screen.findByText("Ergebnisse verfügbar bis")).toBeInTheDocument();
    expect(screen.getByText(day("2026-12-01T10:05:00Z"))).toBeInTheDocument();
    expect(screen.getByText(`ab ${day("2027-01-15T10:05:00Z")}`)).toBeInTheDocument();
    expect(screen.getByText(`gelöscht am ${day("2026-11-01T10:15:00Z")}`)).toBeInTheDocument();
    expect(await screen.findByText("Hallo Welt")).toBeInTheDocument();
  });

  it("explains purged results instead of offering downloads", async () => {
    current = job({
      original_filename: null,
      artifacts: [],
      artifacts_purged_at: "2026-12-01T11:00:00Z",
      expires_at: "2027-01-15T10:05:00Z",
    });
    renderJob();
    // The job's status badge is a status message too.
    const notice = await screen.findByText(/gemäß Aufbewahrungsfrist gelöscht/);
    expect(notice).toHaveAttribute("role", "status");
    expect(notice).toHaveTextContent(`am ${day("2026-12-01T11:00:00Z")} gemäß Aufbewahrungsfrist gelöscht`);
    expect(screen.queryByText("Herunterladen")).toBeNull();
    expect(screen.queryByText("Ergebnisse verfügbar bis")).toBeNull();
  });

  it("handles 410 Gone in the preview and the download", async () => {
    current = job();
    download = json({ detail: "Die Datei ist nicht mehr vorhanden" }, 410);
    renderJob();
    expect(await screen.findByText("Die Datei ist nicht mehr vorhanden.")).toBeInTheDocument();
    const open = vi.fn();
    vi.stubGlobal("open", open);
    download = json({ detail: "Die Datei ist nicht mehr vorhanden" }, 410);
    fireEvent.click(screen.getByRole("button", { name: /Text \(\.txt\)/ }));
    await waitFor(() => expect(screen.getAllByText("Die Datei ist nicht mehr vorhanden.")).toHaveLength(2));
    // Focus stays on the format button: the failure must be announced.
    expect(screen.getByRole("alert")).toHaveTextContent("Die Datei ist nicht mehr vorhanden.");
    expect(open).not.toHaveBeenCalled();
  });

  it("does not show an error page from storage as the transcript", async () => {
    current = job();
    fileFetch = new Response("<Error><Code>NoSuchKey</Code></Error>", { status: 404 });
    renderJob();
    expect(await screen.findByText("Die Datei ist nicht mehr vorhanden.")).toBeInTheDocument();
    expect(screen.queryByText(/NoSuchKey/)).toBeNull();
  });
});
