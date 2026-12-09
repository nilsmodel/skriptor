import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AdminSettings, RetentionPreview, RetentionRuns } from "../api";
import { I18nProvider } from "../i18n";
import { adminSettings, json, NO_RULES, NO_RUNS, POLICY } from "../test/retentionFixtures";
import RetentionSettings from "./RetentionSettings";

let settings: AdminSettings;
let runs: RetentionRuns;
let preview: RetentionPreview;
const calls: { method: string; path: string; body: unknown }[] = [];

function previewWith(counts: Record<string, number>, accounts: RetentionPreview["inactive_accounts"] = []) {
  const all = {
    stale_jobs: 0,
    erasures_pending: 0,
    accounts: 0,
    audit_deleted: 0,
    audit_network_stripped: 0,
    totp_cleared: 0,
    media: 0,
    transcripts: 0,
    transcript_bytes: 0,
    job_records: 0,
    failed_job_records: 0,
    ...counts,
  };
  const keys = [
    "accounts",
    "audit_deleted",
    "audit_network_stripped",
    "totp_cleared",
    "media",
    "transcripts",
    "job_records",
    "failed_job_records",
  ] as const;
  return {
    computed_at: "2026-12-03T10:00:00Z",
    counts: all,
    deletions: keys.reduce((n, k) => n + all[k], 0),
    inactive_accounts: accounts,
    inactive_accounts_truncated: false,
  };
}

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  calls.length = 0;
  settings = adminSettings();
  runs = NO_RUNS;
  preview = previewWith({});
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      const body = init.body ? JSON.parse(String(init.body)) : null;
      calls.push({ method, path, body });
      if (path === "/admin/settings" && method === "GET") return json(settings);
      if (path === "/admin/settings" && method === "PUT") {
        settings = adminSettings({ policy: body.retention, effective_mode: body.retention.mode });
        return json(settings);
      }
      if (path === "/admin/settings/retention/activate") {
        settings = adminSettings({ policy: { ...POLICY, mode: "on" }, effective_mode: "on" });
        return json(settings);
      }
      if (path === "/admin/settings/retention/preview") return json(preview);
      if (path === "/admin/settings/retention/run") {
        runs = { ...runs, run_requested_at: new Date().toISOString() };
        return json({ run_requested_at: runs.run_requested_at, effective_mode: "dry_run" }, 202);
      }
      if (path.startsWith("/admin/settings/retention/runs")) return json(runs);
      if (path === "/admin/settings/retention/lifecycle") return json(NO_RULES);
      return json({ detail: "Not Found" }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderCard() {
  render(
    <I18nProvider>
      <RetentionSettings />
    </I18nProvider>,
  );
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;

describe("RetentionSettings: form", () => {
  it("shows the configured periods and the effective mode", async () => {
    renderCard();
    expect((await screen.findByLabelText("Transkripte (Tage)")) as HTMLInputElement).toHaveValue(30);
    expect(field("Audit-Protokoll (Tage)")).toHaveValue(90);
    expect((screen.getByLabelText("Modus") as HTMLSelectElement).value).toBe("dry_run");
    expect(screen.getAllByText("Vorschau").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Speichern" })).toBeEnabled();
  });

  it("mirrors the API's rules and blocks saving", async () => {
    renderCard();
    fireEvent.change(await screen.findByLabelText("Transkripte (Tage)"), { target: { value: "0" } });
    expect(screen.getByRole("alert")).toHaveTextContent("Solange Transkripte unbegrenzt aufbewahrt werden");
    expect(field("Einträge erfolgreich abgeschlossener Aufträge (Tage)")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Speichern" })).toBeDisabled();

    fireEvent.change(field("Transkripte (Tage)"), { target: { value: "30" } });
    fireEvent.change(field("Inaktive Konten löschen nach (Tagen)"), { target: { value: "10" } });
    expect(screen.getByRole("alert")).toHaveTextContent("frühestens nach 30 Tagen");

    fireEvent.change(field("Inaktive Konten löschen nach (Tagen)"), { target: { value: "" } });
    expect(screen.getByRole("alert")).toHaveTextContent("ganze Zahlen zwischen 0");
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("is read-only while locked, but preview still works", async () => {
    settings = adminSettings({ locked: true });
    renderCard();
    expect(await screen.findByText(/RETENTION_LOCKED=true/)).toBeInTheDocument();
    expect(field("Transkripte (Tage)")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Speichern" })).toBeNull();
    expect(screen.getByRole("button", { name: "Vorschau berechnen" })).toBeEnabled();
  });
});

describe("RetentionSettings: preview and confirmation", () => {
  it("previews the unsaved values and lists affected accounts", async () => {
    preview = previewWith({ transcripts: 2, transcript_bytes: 1536, accounts: 1 }, [
      { id: "u1", email: "idle@example.com", last_activity_at: "2026-01-01T00:00:00Z" },
    ]);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Transkripte (Tage)"), { target: { value: "14" } });
    fireEvent.change(field("Einträge erfolgreich abgeschlossener Aufträge (Tage)"), { target: { value: "14" } });
    fireEvent.click(screen.getByRole("button", { name: "Vorschau berechnen" }));

    const box = await screen.findByTestId("retention-preview");
    // The size in German, also in an English browser.
    expect(within(box).getByText("2 (1,5 kB)")).toBeInTheDocument();
    expect(within(box).getByText("idle@example.com")).toBeInTheDocument();
    expect(within(box).getByText(/Insgesamt würden 3 Einträge/)).toBeInTheDocument();
    const req = calls.find((c) => c.path === "/admin/settings/retention/preview")!;
    expect(req.body).toEqual({ retention: { ...POLICY, transcript_days: 14, job_days: 14 } });
    // A preview saves nothing.
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("asks before switching deletion on and does not save when declined", async () => {
    preview = previewWith({ transcripts: 4, job_records: 4 });
    const confirm = vi.fn((_m?: string) => false);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Modus"), { target: { value: "on" } });
    fireEvent.click(screen.getByRole("button", { name: "Speichern" }));

    await waitFor(() => expect(confirm).toHaveBeenCalled());
    const text = String(confirm.mock.calls[0]?.[0]);
    expect(text).toContain("Transkripte: 4");
    expect(text).toContain("Erfolgreich abgeschlossene Aufträge: 4");
    expect(text).toContain("nicht rückgängig");
    expect(calls.some((c) => c.method === "PUT")).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Speichern" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")!.body).toEqual({ retention: { ...POLICY, mode: "on" } });
    expect(await screen.findByText("Gespeichert.")).toBeInTheDocument();
  });

  it("saves a change that deletes nothing without asking", async () => {
    const confirm = vi.fn(() => true);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit-Protokoll (Tage)"), { target: { value: "180" } });
    fireEvent.click(screen.getByRole("button", { name: "Speichern" }));
    await screen.findByText("Gespeichert.");
    expect(confirm).not.toHaveBeenCalled();
    expect(calls.some((c) => c.path === "/admin/settings/retention/preview")).toBe(false);
  });
});

describe("RetentionSettings: upgrade preview", () => {
  it("offers activation after showing what would be deleted", async () => {
    settings = adminSettings({ preview_required: true, policy: { ...POLICY, mode: "on" } });
    preview = previewWith({ audit_deleted: 12 });
    const confirm = vi.fn((_m?: string) => true);
    vi.stubGlobal("confirm", confirm);
    renderCard();
    expect(await screen.findByText(/Nach dem Update läuft die Aufbewahrung nur als Vorschau/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Aufbewahrung aktivieren" }));

    await waitFor(() => expect(calls.some((c) => c.path === "/admin/settings/retention/activate")).toBe(true));
    expect(String(confirm.mock.calls[0]?.[0])).toContain("Audit-Einträge: 12");
    const order = calls.map((c) => c.path);
    expect(order.indexOf("/admin/settings/retention/preview")).toBeLessThan(
      order.indexOf("/admin/settings/retention/activate"),
    );
  });

  it("cannot activate while locked to an environment without RETENTION_MODE=on", async () => {
    settings = adminSettings({ preview_required: true, locked: true });
    renderCard();
    expect(await screen.findByText(/RETENTION_MODE ist nicht „on“/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Aufbewahrung aktivieren" })).toBeNull();
  });
});

describe("RetentionSettings: runs", () => {
  it("requests a run and lists the history as cards with labels", async () => {
    runs = {
      runs: [
        {
          id: "r1",
          started_at: "2026-12-02T10:00:00Z",
          finished_at: "2026-12-02T10:00:04Z",
          trigger: "schedule",
          mode: "dry_run",
          counts: { transcripts: 3, stale_jobs: 1, preview: ["transcripts"], changed: 1 },
          errors: 1,
          error_summary: "orphans: object storage error while listing (1)",
        },
      ],
      run_requested_at: null,
      erasures_pending: 2,
    };
    renderCard();
    const cell = await screen.findByText(/Nur gezählt: Transkripte 3/);
    const row = cell.closest("tr")!;
    expect(within(row).getByText(/Gelöscht\/geändert: Hängende Aufträge 1/)).toBeInTheDocument();
    // The backend's fixed English text, marked as a technical detail and as English
    // (WCAG 3.1.2), so a screen reader does not read it with the German voice.
    const detail = within(row).getByText("orphans: object storage error while listing (1)");
    expect(detail).toHaveAttribute("lang", "en");
    expect(detail.parentElement).toHaveTextContent(
      "Technische Angabe: orphans: object storage error while listing (1)",
    );
    expect(within(row).queryByText(/Verwaiste Objekte nicht gelöscht/)).toBeNull();
    expect(within(row).getByText("Zeitplan").closest("td")).toHaveAttribute("data-label", "Auslöser");
    expect(screen.getByText(/Ausstehende Kontolöschungen: 2/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Jetzt ausführen" }));
    expect(await screen.findByText("Lauf angefordert. Nach Fristen wird dabei nichts gelöscht.")).toBeInTheDocument();
    expect(await screen.findByText(/Lauf angefordert um/)).toBeInTheDocument();
    expect(calls).toContainEqual({ method: "POST", path: "/admin/settings/retention/run", body: null });
  });

  it("explains orphaned objects a run held back", async () => {
    runs = {
      runs: [
        {
          id: "r2",
          started_at: "2026-12-02T10:00:00Z",
          finished_at: "2026-12-02T10:00:04Z",
          trigger: "schedule",
          mode: "on",
          counts: { orphan_uploads: 0, orphan_uploads_held: 40, preview: [], changed: 0 },
          errors: 1,
          error_summary:
            "orphan_uploads: held back, the database has no account or no job; nothing deleted (see --force-orphans) (1)",
        },
      ],
      run_requested_at: null,
      erasures_pending: 0,
    };
    renderCard();
    expect(await screen.findByText(/Verwaiste Objekte nicht gelöscht/)).toHaveTextContent(
      "make retention-run FORCE_ORPHANS=1",
    );
  });

  it("shows the lifecycle status of both areas", async () => {
    renderCard();
    expect(await screen.findByText(/haben die Buckets keine Lifecycle-Regel/)).toBeInTheDocument();
    expect(screen.getAllByText("keine Regel", { exact: false })).toHaveLength(2);
  });
});

describe("RetentionSettings: backups (decision D14)", () => {
  it("states how long the backups and the erasure journal keep deletions", async () => {
    renderCard();
    expect(await screen.findByText("Sicherungen")).toBeInTheDocument();
    expect(
      screen.getByText(/die letzten 14 Sicherungen auf, also in der Regel bis zu 14 Tage/),
    ).toBeInTheDocument();
    expect(screen.getByText(/jede Löschung 21 Tage/)).toBeInTheDocument();
    // 90 audit days outlive a 14-day backup window: no warning.
    expect(screen.queryByText(/länger als das Audit-Protokoll/)).toBeNull();
  });

  it("warns when the backups outlive the audit log, also for unsaved values", async () => {
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit-Protokoll (Tage)"), { target: { value: "10" } });
    fireEvent.change(field("IP-Adresse und User-Agent im Audit-Protokoll (Tage)"), { target: { value: "7" } });
    expect(screen.getByRole("note")).toHaveTextContent(
      "bis zu 14 Tage zurück (BACKUP_KEEP = 14), länger als das Audit-Protokoll aufbewahrt wird (10 Tage)",
    );
    // An unlimited audit log is never outlived.
    fireEvent.change(field("Audit-Protokoll (Tage)"), { target: { value: "0" } });
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("names a single backup and a single day in the singular", async () => {
    settings = adminSettings();
    settings.backup = { keep: 1, interval_seconds: 86400, window_days: 1, journal_days: 1 };
    renderCard();
    expect(
      await screen.findByText(/je die letzte Sicherung auf, also in der Regel bis zu 1 Tag\./),
    ).toBeInTheDocument();
    expect(screen.getByText(/jede Löschung 1 Tag,/)).toBeInTheDocument();
  });

  it("names a single audit day in the singular in the warning", async () => {
    settings = adminSettings();
    settings.backup = { keep: 1, interval_seconds: 2 * 86400, window_days: 2, journal_days: 9 };
    renderCard();
    fireEvent.change(await screen.findByLabelText("Audit-Protokoll (Tage)"), { target: { value: "1" } });
    fireEvent.change(field("IP-Adresse und User-Agent im Audit-Protokoll (Tage)"), { target: { value: "1" } });
    expect(screen.getByRole("note")).toHaveTextContent(
      "bis zu 2 Tage zurück (BACKUP_KEEP = 1), länger als das Audit-Protokoll aufbewahrt wird (1 Tag).",
    );
  });

  it("warns for a long backup window with the saved values", async () => {
    settings = adminSettings();
    settings.backup = { keep: 120, interval_seconds: 86400, window_days: 120, journal_days: 127 };
    renderCard();
    expect(await screen.findByRole("note")).toHaveTextContent("bis zu 120 Tage zurück");
  });
});
