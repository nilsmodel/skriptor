// Test data for the retention admin card and the pages that show deletion dates.
import type { AdminSettings, Job, LifecycleStatus, RetentionPolicy, RetentionRuns } from "../api";

export const POLICY: RetentionPolicy = {
  mode: "dry_run",
  media_delete_on_completion: true,
  media_max_days: 3,
  transcript_days: 30,
  job_days: 30,
  failed_job_days: 7,
  audit_days: 90,
  audit_network_days: 30,
  inactive_account_days: 0,
};

export function adminSettings(over: Partial<AdminSettings["retention"]> = {}): AdminSettings {
  return {
    retention: {
      policy: POLICY,
      effective_mode: "dry_run",
      locked: false,
      preview_required: false,
      env: POLICY,
      env_mode_set: false,
      run_requested_at: null,
      ...over,
    },
    backup: { keep: 14, interval_seconds: 86400, window_days: 14, journal_days: 21 },
    pilot_mode: false,
    pilot_mode_env: false,
    privacy_url: "",
    imprint_url: "",
    privacy_url_env: "",
    imprint_url_env: "",
    legal_links_locked: false,
    updated_at: "2026-12-01T10:00:00Z",
    updated_by: null,
  };
}

export const NO_RUNS: RetentionRuns = { runs: [], run_requested_at: null, erasures_pending: 0 };

export const NO_RULES: LifecycleStatus = {
  effective_mode: "dry_run",
  areas: [
    { area: "uploads", bucket: "uploads", days: null, state: "ok" },
    { area: "transcripts", bucket: "transcripts", days: null, state: "ok" },
  ],
};

export function job(over: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    status: "succeeded",
    progress: 100,
    stage: "done",
    original_filename: "meeting.wav",
    detected_language: "de",
    params: { model: "base", diarize: false },
    error: null,
    artifacts: [{ kind: "txt", bytes: 11 }],
    created_at: "2026-11-01T10:00:00Z",
    started_at: "2026-11-01T10:00:05Z",
    finished_at: "2026-11-01T10:05:00Z",
    media_purged_at: null,
    artifacts_purged_at: null,
    artifacts_expire_at: null,
    expires_at: null,
    ...over,
  };
}

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}
