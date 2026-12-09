import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AdminSettings, LifecycleStatus, RetentionPolicy, RetentionPreview, RetentionRun, RetentionRuns } from "../api";
import { I18nProvider } from "../i18n";
import { adminSettings, json, NO_RULES, NO_RUNS, POLICY } from "../test/retentionFixtures";
import RetentionSettings from "./RetentionSettings";

const ON: RetentionPolicy = { ...POLICY, mode: "on" };

let settings: AdminSettings;
let runs: RetentionRuns;
let preview: RetentionPreview;
let getSettings: () => Promise<Response>;
let putSettings: (retention: RetentionPolicy) => Promise<Response>;
let getRuns: () => Promise<Response>;
let getLifecycle: () => Promise<Response>;
const calls: { method: string; path: string; body: unknown }[] = [];

function previewWith(counts: Record<string, number>, deletions: number, over: Partial<RetentionPreview> = {}) {
  return {
    computed_at: "2026-12-03T10:00:00Z",
    counts,
    deletions,
    inactive_accounts: [],
    inactive_accounts_truncated: false,
    ...over,
  };
}

function run(over: Partial<RetentionRun>): RetentionRun {
  return {
    id: "r1",
    started_at: "2026-12-02T10:00:00Z",
    finished_at: "2026-12-02T10:00:04Z",
    trigger: "schedule",
    mode: "on",
    counts: {},
    errors: 0,
    error_summary: null,
    ...over,
  };
}

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  calls.length = 0;
  settings = adminSettings();
  runs = NO_RUNS;
  preview = previewWith({}, 0);
  getSettings = async () => json(settings);
  putSettings = async (retention) => {
    settings = adminSettings({ policy: retention, effective_mode: retention.mode });
    return json(settings);
  };
  getRuns = async () => json(runs);
  getLifecycle = async () => json(NO_RULES);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      const body = init.body ? JSON.parse(String(init.body)) : null;
      calls.push({ method, path, body });
      if (path === "/admin/settings") return method === "PUT" ? putSettings(body.retention) : getSettings();
      if (path === "/admin/settings/retention/activate") {
        settings = adminSettings({ policy: ON, effective_mode: "on" });
        return json(settings);
      }
      if (path === "/admin/settings/retention/reset") {
        settings = adminSettings({ policy: settings.retention.env, effective_mode: settings.retention.env.mode });
        return json(settings);
      }
      if (path === "/admin/settings/retention/preview") return json(preview);
      if (path === "/admin/settings/retention/run") {
        runs = { ...runs, run_requested_at: new Date().toISOString() };
        return json({ run_requested_at: runs.run_requested_at, effective_mode: settings.retention.effective_mode }, 202);
      }
      if (path.startsWith("/admin/settings/retention/runs")) return getRuns();
      if (path === "/admin/settings/retention/lifecycle") return getLifecycle();
      return json({ detail: "Not Found" }, 404);
    }),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderCard() {
  return render(
    <I18nProvider>
      <RetentionSettings />
    </I18nProvider>,
  );
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const value = (label: string) => screen.getByText(label, { selector: ".k" }).nextElementSibling!.textContent;
const saves = () => calls.filter((c) => c.method === "PUT");
const previews = () => calls.filter((c) => c.path === "/admin/settings/retention/preview");
const count = (path: string) => calls.filter((c) => c.path.startsWith(path)).length;
const failure = async (): Promise<Response> => {
  throw new TypeError("Failed to fetch");
};

describe("RetentionSettings: loading", () => {
  it("shows the server's message, in German, when the settings cannot be loaded", async () => {
    getSettings = async () => json({ detail: "Datenbank nicht erreichbar" }, 503);
    renderCard();
    const box = await screen.findByText("Datenbank nicht erreichbar");
    expect(box).toHaveClass("alert", "error");
    // It takes the spinner's place: announced like the card's other errors.
    expect(screen.getByRole("alert")).toBe(box);
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(box).toHaveAttribute("lang", "de");
    expect(screen.getByRole("heading", { name: "Retention & deletion" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("shows a generic message when the settings cannot be reached", async () => {
    getSettings = failure;
    renderCard();
    expect(await screen.findByText("The retention settings could not be loaded.")).not.toHaveAttribute("lang");
    expect(screen.getByRole("alert")).toHaveTextContent("The retention settings could not be loaded.");
    expect(document.querySelector(".spinner")).toBeNull();
  });

  // The spinner alone was an empty span to screen readers.
  it("says that it is loading until the settings are there", async () => {
    renderCard();
    const status = screen.getByRole("status");
    expect(status).toHaveClass("spinner");
    expect(status).toHaveTextContent("Loading …");
    expect(await screen.findByRole("button", { name: "Save" })).toBeInTheDocument();
    expect(status).not.toBeInTheDocument();
  });

  it("calls the lifecycle status unknown when it cannot be read", async () => {
    getLifecycle = async () => json({ detail: "boom" }, 500);
    renderCard();
    expect(await screen.findByText("Status unknown.")).toBeInTheDocument();
  });

  it("keeps the form usable when the run history cannot be loaded", async () => {
    getRuns = failure;
    renderCard();
    expect(await screen.findByRole("button", { name: "Save" })).toBeEnabled();
    expect(screen.queryByText("No runs yet.")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows when the settings were changed last, and only then", async () => {
    // Never changed by an admin (the defaults from .env): no such row.
    const { unmount } = renderCard();
    await screen.findByRole("button", { name: "Save" });
    expect(settings.updated_by).toBeNull();
    expect(screen.queryByText("Last changed")).toBeNull();
    unmount();

    settings = { ...adminSettings(), updated_by: "admin-1" };
    renderCard();
    await screen.findByRole("button", { name: "Save" });
    expect(value("Last changed")).toBe(new Date("2026-12-01T10:00:00Z").toLocaleString("en-US"));
  });
});

describe("RetentionSettings: saving", () => {
  it("switches deleting source recordings on completion off", async () => {
    renderCard();
    // The checkbox's own name does not say what is deleted: its group does.
    const group = await screen.findByRole("group", { name: "Source recordings" });
    const box = within(group).getByRole("checkbox", { name: "Delete once the job has finished" });
    expect(box).toHaveAccessibleDescription(/^As soon as the job ends \(completed, failed or cancelled\)/);
    expect(box).toBeChecked();
    // A live region inserted together with its text is not announced reliably:
    // the message goes into one that is already there.
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toHaveClass("alert", "success");
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent(/^Saved\.$/);
    expect(saves()[0].body).toEqual({ retention: { ...POLICY, media_delete_on_completion: false } });
    // The lifecycle status is read again after saving.
    expect(count("/admin/settings/retention/lifecycle")).toBe(2);
  });

  it("shows the API's reason when saving is refused", async () => {
    putSettings = async () =>
      json({ detail: [{ msg: "Value error, transcripts cannot outlive their jobs" }, { other: 1 }] }, 422);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit log (days)"), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/^transcripts cannot outlive their jobs$/);
    // Request validation mixes Pydantic's English with German rules: no lang.
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("marks the server's own refusal as German", async () => {
    putSettings = async () => json({ detail: "Die Aufbewahrung ist per .env festgelegt (RETENTION_LOCKED=true)" }, 409);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit log (days)"), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Die Aufbewahrung ist per .env festgelegt");
    expect(alert).toHaveAttribute("lang", "de");
  });

  it("switches deletion on without asking when nothing would be deleted", async () => {
    const confirm = vi.fn(() => true);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    const mode = await screen.findByRole("combobox", { name: "Mode" });
    expect(mode).toHaveAccessibleDescription("Each run only counts what it would delete by the periods; nothing is deleted.");
    fireEvent.change(mode, { target: { value: "on" } });
    expect(mode).toHaveAccessibleDescription(/^Takes effect only after activation/);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(previews()).toHaveLength(1);
    expect(confirm).not.toHaveBeenCalled();
    expect(saves()[0].body).toEqual({ retention: ON });
  });

  it("asks again when a period gets shorter while deletion is on", async () => {
    settings = adminSettings({ policy: ON, effective_mode: "on" });
    // Only transcripts are due; the other counts are missing in the answer.
    preview = previewWith({ transcripts: 2 }, 2);
    const confirm = vi.fn((_m?: string) => true);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    expect(await screen.findByText(/Each run of the maintenance service deletes/)).toBeInTheDocument();
    fireEvent.change(field("Transcripts (days)"), { target: { value: "14" } });
    fireEvent.change(field("Entries of completed jobs (days)"), { target: { value: "14" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saves()).toHaveLength(1));
    const text = String(confirm.mock.calls[0]?.[0]);
    expect(text).toContain("• Transcripts: 2\n");
    expect(text.match(/•/g)).toHaveLength(1);
    expect(saves()[0].body).toEqual({ retention: { ...ON, transcript_days: 14, job_days: 14 } });
    // The preview shown on the way counts the missing keys as 0.
    const box = screen.getByTestId("retention-preview");
    expect(within(box).getByText("Transcripts", { selector: ".k" }).nextElementSibling).toHaveTextContent(/^2$/);
    expect(within(box).getByText("Audit entries", { selector: ".k" }).nextElementSibling).toHaveTextContent(/^0$/);
    expect(within(box).getByText("Stuck jobs", { selector: ".k" }).nextElementSibling).toHaveTextContent(/^0$/);
  });

  it("saves a longer period without a preview while deletion is on", async () => {
    settings = adminSettings({ policy: ON, effective_mode: "on" });
    const confirm = vi.fn(() => true);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Transcripts (days)"), { target: { value: "60" } });
    fireEvent.change(field("Entries of completed jobs (days)"), { target: { value: "60" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(previews()).toEqual([]);
    expect(confirm).not.toHaveBeenCalled();
  });

  it("sends nothing when a form with an empty field is submitted with Enter", async () => {
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit log (days)"), { target: { value: "" } });
    fireEvent.submit(screen.getByRole("button", { name: "Save" }).closest("form")!);
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
    expect(saves()).toEqual([]);
    expect(previews()).toEqual([]);
  });
});

describe("RetentionSettings: activation and reset", () => {
  it("does not activate when the preview is declined", async () => {
    settings = adminSettings({ preview_required: true, policy: ON });
    preview = previewWith({ media: 5 }, 5);
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Activate retention" }));
    expect(await screen.findByTestId("retention-preview")).toHaveTextContent("In total, 5 entries would be deleted or changed.");
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(count("/admin/settings/retention/activate")).toBe(0);
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("activates while locked when .env sets RETENTION_MODE=on", async () => {
    settings = adminSettings({ preview_required: true, locked: true, policy: ON, env: ON, env_mode_set: true });
    vi.stubGlobal("confirm", vi.fn(() => true));
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Activate retention" }));
    expect(await screen.findByText("Retention activated. The next run deletes by the periods.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Activate retention" })).toBeNull();
  });

  it("resets to the .env values only after confirmation", async () => {
    settings = adminSettings({ policy: { ...POLICY, transcript_days: 60, job_days: 60 } });
    const confirm = vi.fn((_m?: string) => false);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    expect(await screen.findByLabelText("Transcripts (days)")).toHaveValue(60);
    fireEvent.click(screen.getByRole("button", { name: "Reset to .env values" }));
    expect(String(confirm.mock.calls[0]?.[0])).toContain("This does not switch deletion on.");
    expect(count("/admin/settings/retention/reset")).toBe(0);

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Reset to .env values" }));
    expect(await screen.findByText("The .env values were applied.")).toBeInTheDocument();
    expect(field("Transcripts (days)")).toHaveValue(30);
    // Deletion is off: nothing to preview.
    expect(previews()).toEqual([]);
  });

  it("shows what a reset to shorter .env periods deletes while deletion is on", async () => {
    settings = adminSettings({
      policy: { ...ON, transcript_days: 60, job_days: 60 },
      effective_mode: "on",
      env: ON,
    });
    preview = previewWith({ transcripts: 7 }, 7);
    const confirm = vi.fn((_m?: string) => true).mockReturnValueOnce(true).mockReturnValueOnce(false);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Reset to .env values" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    expect(String(confirm.mock.calls[1]?.[0])).toContain("Transcripts: 7");
    expect(previews()[0].body).toEqual({ retention: ON });
    expect(count("/admin/settings/retention/reset")).toBe(0);
  });
});

describe("RetentionSettings: preview", () => {
  it("says when nothing is due, and when more accounts are affected than listed", async () => {
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Calculate preview" }));
    const box = await screen.findByTestId("retention-preview");
    expect(within(box).getByText("Nothing is due under these periods right now.")).toBeInTheDocument();
    expect(within(box).queryByText(/Accounts affected/)).toBeNull();
    // Focus stays on the button: the total is also a status message.
    expect(screen.getByRole("status")).toHaveTextContent(/^Nothing is due under these periods right now\.$/);

    preview = previewWith({ accounts: 51 }, 51, {
      inactive_accounts: [{ id: "u1", email: "idle@example.com", last_activity_at: "2026-01-01T00:00:00Z" }],
      inactive_accounts_truncated: true,
    });
    fireEvent.click(screen.getByRole("button", { name: "Calculate preview" }));
    expect(await within(box).findByText("idle@example.com")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/^In total, 51 entries would be deleted or changed\.$/);
    expect(within(box).getByText("More accounts are affected; the 50 inactive for longest are shown.")).toBeInTheDocument();
  });

  it("counts a single entry in the singular", async () => {
    preview = previewWith({ media: 1 }, 1);
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Calculate preview" }));
    const box = await screen.findByTestId("retention-preview");
    expect(within(box).getByText("In total, 1 entry would be deleted or changed.")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/^In total, 1 entry would be deleted or changed\.$/);
  });

  it.each([
    [{ orphan_uploads: 2 }, "2"],
    [{ orphan_transcripts: 3 }, "3"],
    [{ orphan_uploads: 2, orphan_transcripts: 3 }, "5"],
  ])("adds up the orphans of the last run %o", async (counts, total) => {
    runs = { runs: [run({ counts })], run_requested_at: null, erasures_pending: 0 };
    renderCard();
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Calculate preview" }));
    const box = await screen.findByTestId("retention-preview");
    expect(within(box).getByText("Orphaned objects (last run)").nextElementSibling).toHaveTextContent(new RegExp(`^${total}$`));
  });
});

describe("RetentionSettings: runs", () => {
  it("polls a requested run until it is done, then reads the lifecycle status again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    runs = { runs: [], run_requested_at: new Date().toISOString(), erasures_pending: 0 };
    renderCard();
    expect(await screen.findByText(/it starts shortly/)).toBeInTheDocument();
    await waitFor(() => expect(count("/admin/settings/retention/lifecycle")).toBe(1));
    const polls = count("/admin/settings/retention/runs");

    // A poll that fails changes nothing.
    getRuns = failure;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(count("/admin/settings/retention/runs")).toBe(polls + 1);
    expect(screen.getByText(/it starts shortly/)).toBeInTheDocument();

    // Still waiting: no lifecycle reload yet.
    getRuns = async () => json(runs);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(count("/admin/settings/retention/lifecycle")).toBe(1);

    runs = { runs: [run({ counts: { transcripts: 4, preview: [] } })], run_requested_at: null, erasures_pending: 0 };
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(await screen.findByText("Deleted/changed: Transcripts 4")).toBeInTheDocument();
    expect(screen.queryByText(/it starts shortly/)).toBeNull();
    await waitFor(() => expect(count("/admin/settings/retention/lifecycle")).toBe(2));

    // Done: no more polling.
    const done = count("/admin/settings/retention/runs");
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(count("/admin/settings/retention/runs")).toBe(done);
  });

  it("warns when a requested run has not started for minutes", async () => {
    runs = { runs: [], run_requested_at: "2020-01-01T00:00:00Z", erasures_pending: 0 };
    renderCard();
    expect(await screen.findByText(/but not started yet\. Is the “maintenance” service running\?/)).toBeInTheDocument();
  });

  it("warns only after a requested run has waited for two minutes", async () => {
    // Only the clock is fixed; the card's timers stay real.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-09T10:00:00Z"));
    runs = { runs: [], run_requested_at: "2026-12-09T09:58:01Z", erasures_pending: 0 };
    const { unmount } = renderCard();
    expect(await screen.findByText(/it starts shortly/)).toBeInTheDocument();
    expect(screen.queryByText(/but not started yet/)).toBeNull();
    unmount();

    runs = { ...runs, run_requested_at: "2026-12-09T09:57:59Z" };
    renderCard();
    expect(await screen.findByText(/but not started yet/)).toBeInTheDocument();
    expect(screen.queryByText(/it starts shortly/)).toBeNull();
  });

  it("requests a run that deletes while retention is active", async () => {
    settings = adminSettings({ policy: ON, effective_mode: "on" });
    renderCard();
    expect(await screen.findByText(/and deletes what has reached a period\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Run requested.")).toBeInTheDocument();
  });

  it("shows an incomplete run, a run without changes and runs without errors", async () => {
    runs = {
      runs: [
        run({ id: "a", counts: { transcripts: 2, preview: [], incomplete: true } }),
        run({ id: "b", trigger: "manual", mode: "off", counts: {} }),
      ],
      run_requested_at: null,
      erasures_pending: 0,
    };
    renderCard();
    const first = (await screen.findByText("Time budget reached; the next run continues.")).closest("tr")!;
    expect(within(first).getByText("0", { selector: '[data-label="Errors"]' })).toBeInTheDocument();
    const second = screen.getByText("Manual").closest("tr")!;
    expect(within(second).getByText("nothing to do")).toBeInTheDocument();
    expect(within(second).getByText("Off")).toBeInTheDocument();
    expect(within(second).queryByText(/Time budget/)).toBeNull();
    expect(screen.queryByText(/Pending account deletions:/)).toBeNull();
  });
});

describe("RetentionSettings: lifecycle rules", () => {
  it("shows the rules of active retention and their state", async () => {
    getLifecycle = async () =>
      json({
        effective_mode: "on",
        areas: [
          { area: "uploads", bucket: "uploads", days: 1, state: "ok" },
          { area: "transcripts", bucket: "transcripts", days: 33, state: "drift" },
        ],
      } satisfies LifecycleStatus);
    renderCard();
    expect(await screen.findByText(/Safety net in case the maintenance service is down/)).toBeInTheDocument();
    expect(value("Uploads")).toBe("Rule: 1 day as intended");
    expect(screen.getByText("as intended")).toHaveClass("badge", "succeeded");
    expect(value("Transcripts")).toBe("Rule: 33 days differs");
    expect(screen.getByText("differs")).toHaveClass("badge", "canceled");
  });

  it("gives a state it does not know a neutral badge", async () => {
    getLifecycle = async () =>
      json({ effective_mode: "dry_run", areas: [{ area: "uploads", bucket: "uploads", days: null, state: "paused" }] });
    renderCard();
    const label = await screen.findByText("Uploads", { selector: ".k" });
    expect(label.nextElementSibling!.querySelector(".badge")).toHaveClass("badge", "queued");
  });
});
