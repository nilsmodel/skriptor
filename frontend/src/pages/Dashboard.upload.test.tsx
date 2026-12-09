import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import type * as ApiModule from "../api";
import type { Capabilities, Job } from "../api";
import { I18nProvider } from "../i18n";
import { job, json } from "../test/retentionFixtures";
import Dashboard from "./Dashboard";

// The browser's PUT to object storage (XMLHttpRequest) is replaced; the API calls go
// through the real client to a stubbed fetch.
const storage = vi.hoisted(() => ({ upload: vi.fn() }));
vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  uploadToStorage: storage.upload,
}));

const CAPS: Capabilities = {
  models: ["base", "large-v3"],
  default_model: "large-v3",
  formats: ["txt", "srt"],
  diarization_available: true,
  max_upload_bytes: 1024 ** 3,
  max_audio_seconds: 3600,
  accepted_media: [".wav", ".mp3"],
};

const requests: { method: string; path: string; body: unknown }[] = [];
let caps: () => Response;
let list: (query: URLSearchParams) => Response;
let created: () => Response | Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  storage.upload.mockReset();
  storage.upload.mockResolvedValue(undefined);
  caps = () => json(CAPS);
  list = () => json({ jobs: [], total: 0 });
  created = () => json(job({ id: "job-9", status: "queued" }), 201);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const [path, query] = url.replace(/^.*\/api/, "").split("?");
      const method = (init.method || "GET").toUpperCase();
      requests.push({ method, path: url.replace(/^.*\/api/, ""), body: init.body ? JSON.parse(String(init.body)) : null });
      if (path === "/jobs/capabilities") return caps();
      if (path === "/uploads") {
        return json({ upload_url: "https://storage.example.com/up?sig", object_key: "u1/abc", expires_in: 900, proxy: true });
      }
      if (path === "/jobs" && method === "POST") return created();
      return list(new URLSearchParams(query));
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// The job page as far as these tests need it: Back goes one step back in the history.
function JobPage() {
  const nav = useNavigate();
  return (
    <>
      <p>Job page</p>
      <button onClick={() => nav(-1)}>Back</button>
    </>
  );
}

function renderDashboard() {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/login" element={<p>Login page</p>} />
          <Route path="/jobs/:id" element={<JobPage />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

const fileInput = () => document.querySelector<HTMLInputElement>('input[type="file"]')!;
// The capabilities have arrived (they set the accepted types).
const loaded = () => waitFor(() => expect(fileInput()).toHaveAttribute("accept", ".wav,.mp3,audio/*,video/*"));
const audio = (name = "talk.wav", size = 2048) => new File([new Uint8Array(size)], name, { type: "audio/wav" });
const submitButton = () => screen.getByRole("button", { name: "Start transcription" });
const jobPosts = () => requests.filter((r) => r.method === "POST" && r.path === "/jobs");

describe("Dashboard: new transcription", () => {
  it("uploads the file and starts the job with the chosen options, then opens it", async () => {
    renderDashboard();
    await loaded();
    const diarize = screen.getByRole("checkbox", { name: /Speaker recognition/ });
    expect(diarize).toBeChecked();
    expect(diarize).toBeEnabled();
    expect(screen.getByLabelText("Quality")).toHaveValue("large-v3");
    expect(submitButton()).toBeDisabled();

    const file = audio();
    fireEvent.change(fileInput(), { target: { files: [file] } });
    expect(screen.getByText("talk.wav")).toBeInTheDocument();
    expect(screen.getByText("2 kB · Click to change")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Quality"), { target: { value: "base" } });
    fireEvent.change(screen.getByLabelText("Language"), { target: { value: " de " } });
    fireEvent.change(screen.getByLabelText("Minimum speakers"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Maximum speakers"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Subtitles (.srt)" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Text (.txt)" }));
    fireEvent.click(submitButton());

    expect(await screen.findByText("Job page")).toBeInTheDocument();
    expect(requests).toContainEqual({ method: "POST", path: "/uploads", body: { filename: "talk.wav" } });
    expect(storage.upload).toHaveBeenCalledWith("https://storage.example.com/up?sig", file, expect.any(Function), true);
    expect(jobPosts()).toEqual([
      {
        method: "POST",
        path: "/jobs",
        body: {
          object_key: "u1/abc",
          original_filename: "talk.wav",
          model: "base",
          language: "de",
          diarize: true,
          min_speakers: 2,
          max_speakers: 3,
          align: true,
          output_formats: ["srt"],
        },
      },
    ]);
  });

  it("names every field by its label and reads out its hint", async () => {
    renderDashboard();
    await loaded();
    expect(screen.getByRole("combobox", { name: "Quality" })).toHaveAccessibleDescription(
      "Higher quality takes longer.",
    );
    // The placeholder stays, but the label names the field.
    const language = screen.getByRole("textbox", { name: "Language" });
    expect(language).toHaveAttribute("placeholder", "Detect automatically");
    expect(language).toHaveAccessibleDescription("Leave empty for automatic detection (e.g. “de” or “en”).");
    expect(screen.getByRole("spinbutton", { name: "Minimum speakers" })).toHaveAttribute("placeholder", "optional");
    expect(screen.getByRole("spinbutton", { name: "Maximum speakers" })).toHaveAttribute("placeholder", "optional");

    // The format checkboxes form one group named by its heading, with the hint as description.
    const formats = screen.getByRole("group", { name: "Output format" });
    expect(formats).toHaveAccessibleDescription(
      "“Text” is enough in most cases. Subtitle formats include timestamps.",
    );
    expect(within(formats).getAllByRole("checkbox")).toHaveLength(5);
    expect(within(formats).getByRole("checkbox", { name: "Text (.txt)" })).toBeChecked();
  });

  it("sends no language and no speaker counts when left empty", async () => {
    renderDashboard();
    const diarize = await screen.findByRole("checkbox", { name: /Speaker recognition/ });
    await waitFor(() => expect(diarize).toBeChecked());
    fireEvent.click(diarize);
    expect(screen.queryByText("Minimum speakers")).toBeNull();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    fireEvent.click(submitButton());

    await screen.findByText("Job page");
    expect(jobPosts()[0].body).toMatchObject({
      model: "large-v3",
      language: null,
      diarize: false,
      min_speakers: null,
      max_speakers: null,
      output_formats: ["txt"],
    });
  });

  it("offers no speaker recognition where the server has none", async () => {
    caps = () => json({ ...CAPS, diarization_available: false });
    renderDashboard();
    expect(
      await screen.findByText("Currently unavailable. Please contact your administrator if needed."),
    ).toBeInTheDocument();
    const diarize = screen.getByRole("checkbox", { name: /Speaker recognition/ });
    expect(diarize).toBeDisabled();
    expect(diarize).not.toBeChecked();
    expect(screen.queryByText("Minimum speakers")).toBeNull();
  });

  it("shows the upload progress while the file is sent", async () => {
    let report: (pct: number) => void = () => {};
    let finish: () => void = () => {};
    storage.upload.mockImplementation(
      (_url: string, _file: File, onProgress: (pct: number) => void) =>
        new Promise<void>((resolve) => {
          report = onProgress;
          onProgress(42);
          finish = resolve;
        }),
    );
    let respond: (res: Response) => void = () => {};
    created = () => new Promise<Response>((resolve) => (respond = resolve));
    renderDashboard();
    // The status region is there before the upload starts, so screen readers pick up its changes.
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    fireEvent.click(submitButton());

    const bar = await screen.findByRole("progressbar", { name: "Uploading … 42%" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "100");
    expect(bar).toHaveAttribute("aria-valuenow", "42");
    expect(bar.firstElementChild).toHaveStyle({ width: "42%" });
    expect(screen.getByRole("button", { name: "Starting …" })).toBeDisabled();
    expect(jobPosts()).toEqual([]);

    // Screen readers hear the progress in 25 % steps, not every percent.
    expect(status).toHaveTextContent("Uploading … 25%");
    act(() => report(49));
    expect(bar).toHaveAttribute("aria-valuenow", "49");
    expect(status).toHaveTextContent("Uploading … 25%");
    act(() => report(50));
    expect(status).toHaveTextContent("Uploading … 50%");

    // The file is up; the job is being created.
    finish();
    await waitFor(() => expect(status).toHaveTextContent("Starting …"));
    expect(screen.queryByRole("progressbar")).toBeNull();
    respond(json(job({ id: "job-9", status: "queued" }), 201));
    expect(await screen.findByText("Job page")).toBeInTheDocument();
  });

  it("shows the server's message when the job cannot be created, and keeps the file", async () => {
    created = () => json({ detail: "Datei überschreitet das Größenlimit" }, 413);
    renderDashboard();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    fireEvent.click(submitButton());

    // Announced at once: focus stays on the start button, away from the message.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Datei überschreitet das Größenlimit");
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(screen.queryByText(/Uploading/)).toBeNull();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(screen.getByText("talk.wav")).toBeInTheDocument();
    expect(submitButton()).toBeEnabled();
  });

  it("shows a generic error when the upload fails", async () => {
    storage.upload.mockRejectedValue(new Error("Upload fehlgeschlagen (503)"));
    renderDashboard();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    fireEvent.click(submitButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("The file could not be processed.");
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
    expect(screen.queryByText(/Uploading/)).toBeNull();
    expect(jobPosts()).toEqual([]);
  });

  it("asks for a file before anything is sent", async () => {
    renderDashboard();
    fireEvent.submit(submitButton().closest("form")!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Please choose a file first.");
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });

  it("asks for at least one format, and a new file clears the error", async () => {
    renderDashboard();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Text (.txt)" }));
    fireEvent.click(submitButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("Please choose at least one format.");
    expect(requests.some((r) => r.method === "POST")).toBe(false);

    fireEvent.change(fileInput(), { target: { files: [audio("other.wav")] } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("other.wav")).toBeInTheDocument();
  });

  it("forgets the file when the file chooser is cancelled", async () => {
    renderDashboard();
    await loaded();
    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    expect(submitButton()).toBeEnabled();
    fireEvent.change(fileInput(), { target: { files: [] } });
    expect(screen.queryByText("talk.wav")).toBeNull();
    expect(screen.getByText("Drag an audio or video file here")).toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
  });

  it("takes a dropped file and highlights the drop zone while dragging", async () => {
    renderDashboard();
    await loaded();
    const zone = screen.getByText("Drag an audio or video file here").closest(".dropzone")!;
    fireEvent.dragOver(zone);
    expect(zone).toHaveClass("drag");
    fireEvent.dragLeave(zone);
    expect(zone).not.toHaveClass("drag");

    fireEvent.dragOver(zone);
    fireEvent.drop(zone, { dataTransfer: { files: [audio("dropped.mp3", 3 * 1024 ** 2)] } });
    expect(zone).not.toHaveClass("drag");
    expect(within(zone as HTMLElement).getByText("dropped.mp3")).toBeInTheDocument();
    expect(within(zone as HTMLElement).getByText("3 MB · Click to change")).toBeInTheDocument();

    // A drop without a file (e.g. text) leaves no file chosen.
    fireEvent.drop(zone, { dataTransfer: { files: [] } });
    expect(within(zone as HTMLElement).getByText("Drag an audio or video file here")).toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
  });

  it("shows the size of the chosen file in the interface language", async () => {
    localStorage.setItem("skriptor.locale", "fr");
    renderDashboard();
    await loaded();
    fireEvent.change(fileInput(), { target: { files: [audio("talk.wav", 1.5 * 1024 ** 2)] } });
    expect(screen.getByText(/^1,5\sMo · Cliquez pour changer de fichier$/)).toBeInTheDocument();
  });

  it("opens the file chooser when the drop zone is clicked", async () => {
    renderDashboard();
    await loaded();
    const click = vi.spyOn(fileInput(), "click");
    fireEvent.click(screen.getByText("Drag an audio or video file here"));
    // The input's own click bubbles back to the zone; browsers ignore that nested click().
    expect(click).toHaveBeenCalled();
    expect(click.mock.contexts.every((el) => el === fileInput())).toBe(true);
  });

  it("opens the file chooser from the keyboard", async () => {
    renderDashboard();
    await loaded();
    // The zone is a focusable button named by its text; the file input itself is hidden.
    const zone = screen.getByRole("button", { name: /^Drag an audio or video file here\s*or click to choose/ });
    zone.focus();
    expect(zone).toHaveFocus();
    const click = vi.spyOn(fileInput(), "click");

    // Tab moves on as usual; Enter and Space open the chooser and do not scroll the page.
    expect(fireEvent.keyDown(zone, { key: "Tab" })).toBe(true);
    expect(click).not.toHaveBeenCalled();
    expect(fireEvent.keyDown(zone, { key: "Enter" })).toBe(false);
    expect(click).toHaveBeenCalled();
    click.mockClear();
    expect(fireEvent.keyDown(zone, { key: " " })).toBe(false);
    expect(click).toHaveBeenCalled();

    fireEvent.change(fileInput(), { target: { files: [audio()] } });
    expect(screen.getByRole("button", { name: /^talk\.wav\s*2 kB · Click to change$/ })).toHaveFocus();
  });
});

describe("Dashboard: loading", () => {
  it("sends an expired session to the sign-in when the capabilities are refused", async () => {
    caps = () => json({ detail: "Not authenticated" }, 401);
    renderDashboard();
    expect(await screen.findByText("Login page")).toBeInTheDocument();
  });

  it("sends an expired session to the sign-in when the list is refused", async () => {
    list = () => json({ detail: "Not authenticated" }, 401);
    renderDashboard();
    expect(await screen.findByText("Login page")).toBeInTheDocument();
  });

  it("reports when the capabilities cannot be loaded and keeps safe defaults", async () => {
    caps = () => json({ detail: "boom" }, 500);
    renderDashboard();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The application could not be loaded. Please reload the page.",
    );
    expect(fileInput()).toHaveAttribute("accept", "audio/*,video/*");
    expect(screen.getByRole<HTMLSelectElement>("combobox", { name: "Quality" }).options).toHaveLength(0);
    expect(screen.getByRole("checkbox", { name: /Speaker recognition/ })).toBeDisabled();
    expect(screen.queryByText("Login page")).toBeNull();
  });

  it("stays on the page when the list cannot be loaded", async () => {
    list = () => json({ detail: "boom" }, 500);
    renderDashboard();
    await waitFor(() => expect(requests.some((r) => r.path.startsWith("/jobs?"))).toBe(true));
    expect(screen.getByText("No transcriptions yet — upload a file above.")).toBeInTheDocument();
    expect(screen.queryByText("Login page")).toBeNull();
  });
});

function jobs(n: number, from = 0): Job[] {
  return Array.from({ length: n }, (_, i) => job({ id: `j${from + i}`, original_filename: `file-${from + i}.wav` }));
}

describe("Dashboard: job list", () => {
  const listQueries = () => requests.filter((r) => r.path.startsWith("/jobs?")).map((r) => r.path);

  it("filters by status and starts again at the first page", async () => {
    list = (q) => json(q.get("status") ? { jobs: [], total: 0 } : { jobs: jobs(20), total: 45 });
    renderDashboard();
    await screen.findByText("file-0.wav");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(listQueries().at(-1)).toBe("/jobs?scope=own&limit=20&offset=20"));

    // Named by itself: the shown option ("All statuses") is its value, not its name.
    const filter = screen.getByRole("combobox", { name: "Status" });
    expect(filter).toHaveDisplayValue("All statuses");
    fireEvent.change(filter, { target: { value: "failed" } });
    expect(await screen.findByText("No transcriptions with this status.")).toBeInTheDocument();
    expect(listQueries().at(-1)).toBe("/jobs?scope=own&status=failed&limit=20&offset=0");
  });

  it("pages through more than 20 jobs", async () => {
    list = (q) => {
      const offset = Number(q.get("offset"));
      return json({ jobs: jobs(Math.min(20, 45 - offset), offset), total: 45 });
    };
    renderDashboard();
    expect(await screen.findByText("1–20 of 45")).toBeInTheDocument();
    const previous = screen.getByRole("button", { name: "Previous" });
    const next = screen.getByRole("button", { name: "Next" });
    expect(previous).toBeDisabled();

    fireEvent.click(next);
    expect(await screen.findByText("21–40 of 45")).toBeInTheDocument();
    expect(await screen.findByText("file-20.wav")).toBeInTheDocument();
    expect(previous).toBeEnabled();

    fireEvent.click(next);
    expect(await screen.findByText("41–45 of 45")).toBeInTheDocument();
    expect(next).toBeDisabled();

    fireEvent.click(previous);
    expect(await screen.findByText("21–40 of 45")).toBeInTheDocument();
    expect(listQueries()).toContain("/jobs?scope=own&limit=20&offset=40");
  });

  it("shows no pager for a single page", async () => {
    list = () => json({ jobs: jobs(2), total: 2 });
    renderDashboard();
    await screen.findByText("file-1.wav");
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
  });

  it("opens a job by the link on its file name, which the keyboard reaches", async () => {
    list = () => json({ jobs: jobs(1), total: 1 });
    renderDashboard();
    const link = await screen.findByRole("link", { name: "file-0.wav" });
    expect(link).toHaveAttribute("href", "/jobs/j0");
    fireEvent.click(link);
    expect(await screen.findByText("Job page")).toBeInTheDocument();

    // One history entry: the row did not open the job a second time, so Back returns to the list.
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByRole("link", { name: "file-0.wav" })).toBeInTheDocument();
  });

  it("opens a job by a click anywhere on its row", async () => {
    list = () => json({ jobs: jobs(1), total: 1 });
    renderDashboard();
    const row = (await screen.findByRole("link", { name: "file-0.wav" })).closest("tr")!;
    fireEvent.click(within(row).getByText("Done"));
    expect(await screen.findByText("Job page")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByRole("link", { name: "file-0.wav" })).toBeInTheDocument();
  });

  it("shows progress and stage of active jobs and placeholders for missing values", async () => {
    list = () =>
      json({
        jobs: [
          job({ id: "a", original_filename: "active.wav", status: "running", progress: 40, stage: "transcribe" }),
          job({ id: "q", original_filename: "queued.wav", status: "queued", progress: 0, stage: null, detected_language: null }),
          job({ id: "d", original_filename: "done.wav" }),
        ],
        total: 3,
      });
    renderDashboard();
    const active = (await screen.findByText("active.wav")).closest("tr")!;
    expect(within(active).getByText("40% · Recognizing text")).toBeInTheDocument();
    expect(within(active).getByText("Running")).toHaveClass("badge", "running");

    const queued = screen.getByText("queued.wav").closest("tr")!;
    // No stage yet: the percentage alone, without a separator left hanging.
    expect(within(queued).getByText("0%", { selector: '[data-label="Progress"]' })).toBeInTheDocument();
    expect(within(queued).getByText("—", { selector: '[data-label="Language"]' })).toBeInTheDocument();

    const done = screen.getByText("done.wav").closest("tr")!;
    expect(within(done).getByText("—", { selector: '[data-label="Progress"]' })).toBeInTheDocument();
    expect(within(done).getByText("de")).toBeInTheDocument();
  });

  it("reloads the list on request", async () => {
    renderDashboard();
    await waitFor(() => expect(listQueries().length).toBeGreaterThan(0));
    list = () => json({ jobs: jobs(1), total: 1 });
    // The page also polls every 3 s, so count only what the click itself sends:
    // the request leaves synchronously, before any timer can run.
    const before = listQueries().length;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(listQueries()).toHaveLength(before + 1);
    expect(await screen.findByText("file-0.wav")).toBeInTheDocument();
  });
});
