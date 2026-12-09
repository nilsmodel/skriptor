import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import type { Job } from "../api";
import { I18nProvider } from "../i18n";
import { job, json } from "../test/retentionFixtures";
import JobDetail from "./JobDetail";

const requests: { method: string; path: string }[] = [];
let current: () => Response;
let canceled: Job;
let downloads: (() => Response)[];
let fileFetch: () => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  current = () => json(job());
  canceled = job({ status: "canceled", stage: "canceled", artifacts: [] });
  downloads = [() => json({ url: "https://storage.example.com/result?sig" })];
  fileFetch = async () => new Response("Hello world", { status: 200 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      if (!url.includes("/api")) return fileFetch();
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      requests.push({ method, path });
      if (path.startsWith("/jobs/job-1/download/")) return (downloads.length > 1 ? downloads.shift()! : downloads[0])();
      if (path === "/jobs/job-1/cancel") return json(canceled);
      if (method === "DELETE") return new Response(null, { status: 204 });
      return current();
    }),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function renderJob(path = "/jobs/job-1") {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/jobs/:id" element={<JobDetail />} />
          <Route path="/jobs" element={<JobDetail />} />
          <Route path="/" element={<p>List page</p>} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

const downloadPaths = () => requests.filter((r) => r.path.includes("/download/")).map((r) => r.path);

describe("JobDetail: loading", () => {
  it("says so when the job does not exist", async () => {
    current = () => json({ detail: "Not Found" }, 404);
    renderJob();
    expect(await screen.findByText("Transcription not found.")).toHaveClass("alert", "error");
    // It replaces the spinner: announced, like the page's other errors.
    expect(screen.getByRole("alert")).toHaveTextContent("Transcription not found.");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps waiting when the job cannot be loaded for another reason", async () => {
    current = () => json({ detail: "boom" }, 500);
    renderJob();
    await waitFor(() => expect(requests).toHaveLength(1));
    // The spinner tells screen readers what it shows.
    const status = screen.getByRole("status");
    expect(status).toHaveClass("spinner");
    expect(status).toHaveTextContent("Loading …");
    expect(screen.queryByText("Transcription not found.")).toBeNull();
  });

  // Coverage of a defensive branch: App routes only /jobs/:id here, so the page
  // never runs without an id today. The test route "/jobs" stands in for a future
  // route that forgets the parameter; the page must then not request /jobs/undefined.
  it("asks for nothing without a job id", () => {
    renderJob("/jobs");
    expect(screen.getByRole("status")).toHaveTextContent("Loading …");
    expect(requests).toEqual([]);
  });

  it("refreshes an active job until it has ended", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    current = () => json(job({ status: "running", progress: 30, stage: "align" }));
    renderJob();
    expect(await screen.findByText("Aligning timestamps · 30%")).toBeInTheDocument();
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent(/^Running$/);

    current = () => json(job());
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    // The same live region, with new text: a screen reader announces the change.
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent(/^Done$/);
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();

    const loads = requests.filter((r) => r.path === "/jobs/job-1").length;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(requests.filter((r) => r.path === "/jobs/job-1")).toHaveLength(loads);
  });
});

describe("JobDetail: an active job", () => {
  it("shows stage and progress and can be cancelled", async () => {
    current = () => json(job({ status: "running", progress: 30, stage: "align" }));
    renderJob();
    const line = await screen.findByText("Aligning timestamps · 30%");
    expect(line.parentElement!.querySelector(".progress > div")).toHaveStyle({ width: "30%" });
    expect(screen.queryByText("Transcript")).toBeNull();
    expect(downloadPaths()).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Cancelled")).toHaveClass("badge", "canceled");
    expect(requests).toContainEqual({ method: "POST", path: "/jobs/job-1/cancel" });
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(screen.queryByText(/Aligning timestamps/)).toBeNull();
  });

  // The Cancel button goes away once the job is cancelled: focus must not fall
  // back to the page, and the new status is announced.
  it("moves focus to the title after cancelling and announces the status", async () => {
    current = () => json(job({ status: "running", progress: 30, stage: "align" }));
    renderJob();
    const cancel = await screen.findByRole("button", { name: "Cancel" });
    expect(screen.getByRole("status")).toHaveTextContent(/^Running$/);
    cancel.focus();
    fireEvent.click(cancel);
    const title = screen.getByRole("heading", { level: 2, name: "meeting.wav" });
    await waitFor(() => expect(title).toHaveFocus());
    expect(title).toHaveAttribute("tabindex", "-1");
    expect(screen.getByRole("status")).toHaveTextContent(/^Cancelled$/);
  });

  it("shows an ellipsis while the job has no stage yet", async () => {
    current = () => json(job({ status: "queued", progress: 0, stage: null }));
    renderJob();
    expect(await screen.findByText("… · 0%")).toBeInTheDocument();
  });

  it("shows the error of a failed job, in the worker's German", async () => {
    current = () => json(job({ status: "failed", stage: "failed", error: "Datei enthält keine Audiospur.", artifacts: [] }));
    renderJob();
    const alert = await screen.findByText("Datei enthält keine Audiospur.");
    expect(alert).toHaveClass("alert", "error");
    // German on the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(screen.queryByText("Download")).toBeNull();
  });
});

describe("JobDetail: details", () => {
  it("names the model, the requested language and speaker recognition", async () => {
    current = () =>
      json(job({ detected_language: null, params: { model: "large-v3", language: "fr", diarize: true } }));
    renderJob();
    expect(await screen.findByText("Best quality (recommended)")).toBeInTheDocument();
    expect(screen.getByText("fr")).toBeInTheDocument();
    expect(screen.getByText("enabled")).toBeInTheDocument();
  });

  it("shows placeholders when the parameters say nothing", async () => {
    current = () => json(job({ detected_language: null, params: {} }));
    renderJob();
    expect(await screen.findByText("—")).toBeInTheDocument();
    expect(screen.getByText("automatic")).toBeInTheDocument();
    expect(screen.getByText("off")).toBeInTheDocument();
  });
});

describe("JobDetail: transcript and downloads", () => {
  // A scroll container without focusable content cannot be scrolled with keys in
  // every browser; it is read in the language detected in the recording.
  it("makes the transcript a focusable region in the detected language", async () => {
    current = () => json(job({ detected_language: "en" }));
    renderJob();
    const transcript = await screen.findByRole("region", { name: "Transcript" });
    expect(transcript).toHaveTextContent("Hello world");
    expect(transcript).toHaveAttribute("tabindex", "0");
    expect(transcript).toHaveAttribute("lang", "en");
    transcript.focus();
    expect(transcript).toHaveFocus();
  });

  it("says that the transcript is loading, beside the job's status", async () => {
    let release: (r: Response) => void = () => {};
    fileFetch = () => new Promise<Response>((resolve) => (release = resolve));
    renderJob();
    const card = (await screen.findByRole("heading", { name: "Transcript" })).closest(".card") as HTMLElement;
    const loading = await within(card).findByRole("status");
    expect(loading).toHaveTextContent("Loading …");
    // Two status messages for now: the badge keeps its own.
    expect(screen.getAllByRole("status").map((s) => s.textContent)).toEqual(["Done", "Loading …"]);
    release(new Response("Hello world", { status: 200 }));
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    expect(loading).not.toBeInTheDocument();
  });

  it("leaves the transcript in the page's language when none was detected", async () => {
    current = () => json(job({ detected_language: null }));
    renderJob();
    const transcript = await screen.findByRole("region", { name: "Transcript" });
    expect(transcript).not.toHaveAttribute("lang");
  });

  it("previews the WebVTT file when there is no text file", async () => {
    current = () => json(job({ artifacts: [{ kind: "srt", bytes: 5 }, { kind: "vtt", bytes: 5 }] }));
    renderJob();
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    expect(downloadPaths()).toEqual(["/jobs/job-1/download/vtt"]);
  });

  it("previews the first file when there is neither text nor WebVTT", async () => {
    current = () => json(job({ artifacts: [{ kind: "json", bytes: 5 }, { kind: "srt", bytes: 5 }] }));
    renderJob();
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    expect(downloadPaths()).toEqual(["/jobs/job-1/download/json"]);
  });

  it("offers no preview and no downloads without files", async () => {
    current = () => json(job({ artifacts: [] }));
    renderJob();
    expect(await screen.findByText("No files available.")).toBeInTheDocument();
    expect(screen.getByText(/No text preview available/)).toBeInTheDocument();
    expect(downloadPaths()).toEqual([]);
  });

  it("falls back to the download hint when the preview cannot be fetched", async () => {
    fileFetch = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderJob();
    expect(await screen.findByText(/No text preview available/)).toBeInTheDocument();
    expect(screen.queryByText("The file no longer exists.")).toBeNull();
  });

  it("treats a storage error other than a missing file as no preview", async () => {
    fileFetch = async () => new Response("<Error><Code>InternalError</Code></Error>", { status: 500 });
    renderJob();
    expect(await screen.findByText(/No text preview available/)).toBeInTheDocument();
    expect(screen.queryByText(/InternalError/)).toBeNull();
    expect(screen.queryByText("The file no longer exists.")).toBeNull();
  });

  type Pending = { resolve: (r: Response) => void; reject: (e: unknown) => void };
  it.each([
    ["text", (p: Pending) => p.resolve(new Response("Text of job one", { status: 200 }))],
    ["failure", (p: Pending) => p.reject(new TypeError("Failed to fetch"))],
  ])("ignores a late preview %s of the job shown before", async (_name, settle) => {
    let pending: Pending | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "https://storage.example.com/one") {
          return new Promise<Response>((resolve, reject) => (pending = { resolve, reject }));
        }
        if (url === "https://storage.example.com/two") return new Response("Text of job two", { status: 200 });
        const path = url.replace(/^.*\/api/, "");
        const id = path.split("/")[2];
        if (path.includes("/download/")) {
          return json({ url: `https://storage.example.com/${id === "job-1" ? "one" : "two"}` });
        }
        return json(job({ id }));
      }),
    );
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={["/jobs/job-1"]}>
          <Link to="/jobs/job-2">Next job</Link>
          <Routes>
            <Route path="/jobs/:id" element={<JobDetail />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    await waitFor(() => expect(pending).toBeDefined());
    fireEvent.click(screen.getByText("Next job"));
    expect(await screen.findByText("Text of job two")).toBeInTheDocument();

    await act(async () => {
      settle(pending!);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByText("Text of job two")).toBeInTheDocument();
    expect(screen.queryByText("Text of job one")).toBeNull();
    expect(screen.queryByText(/No text preview available/)).toBeNull();
  });

  it("opens a download in a new tab", async () => {
    const open = vi.fn();
    vi.stubGlobal("open", open);
    renderJob();
    await screen.findByText("Hello world");
    fireEvent.click(screen.getByRole("button", { name: /Text \(\.txt\)/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith("https://storage.example.com/result?sig", "_blank"));
    expect(document.querySelector(".alert.error")).toBeNull();
  });

  it("shows the server's message, in German, when a download fails", async () => {
    const open = vi.fn();
    vi.stubGlobal("open", open);
    const unavailable = "Der Speicher ist gerade nicht erreichbar. Bitte später erneut versuchen.";
    downloads = [() => json({ url: "https://storage.example.com/result?sig" }), () => json({ detail: unavailable }, 503)];
    renderJob();
    await screen.findByText("Hello world");
    fireEvent.click(screen.getByRole("button", { name: /Text \(\.txt\)/ }));
    expect(await screen.findByText(unavailable)).toHaveClass("alert", "error");
    expect(screen.getByRole("alert")).toHaveTextContent(unavailable);
    // German on the English page (WCAG 3.1.2).
    expect(screen.getByRole("alert")).toHaveAttribute("lang", "de");
    expect(open).not.toHaveBeenCalled();
  });

  it("shows a generic error in the page's language when a download cannot be requested", async () => {
    downloads = [
      () => json({ url: "https://storage.example.com/result?sig" }),
      () => {
        throw new TypeError("Failed to fetch");
      },
    ];
    renderJob();
    await screen.findByText("Hello world");
    fireEvent.click(screen.getByRole("button", { name: /Text \(\.txt\)/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Action failed.");
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
  });
});

describe("JobDetail: navigation and deletion", () => {
  it("goes back to the list", async () => {
    renderJob();
    fireEvent.click(await screen.findByRole("button", { name: "← Back to overview" }));
    expect(await screen.findByText("List page")).toBeInTheDocument();
  });

  it("deletes the job only after confirmation, then returns to the list", async () => {
    const confirm = vi.fn((_message?: string) => false);
    vi.stubGlobal("confirm", confirm);
    renderJob();
    const remove = await screen.findByRole("button", { name: "Delete" });

    fireEvent.click(remove);
    expect(confirm).toHaveBeenCalledWith("Delete this transcription and all associated files?");
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(remove);
    expect(await screen.findByText("List page")).toBeInTheDocument();
    expect(requests).toContainEqual({ method: "DELETE", path: "/jobs/job-1" });
  });
});
