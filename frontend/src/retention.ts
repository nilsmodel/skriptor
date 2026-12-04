// Retention helpers shared by the admin form, the job pages and the account page.
// The policy rules mirror backend/app/privacy/policy.py (the API enforces them too).
import type { Job, RetentionPolicy, RetentionRun } from "./api";

export const MAX_DAYS = 3650;
export const MIN_INACTIVE_ACCOUNT_DAYS = 30;

export const DAY_FIELDS = [
  "media_max_days",
  "transcript_days",
  "job_days",
  "failed_job_days",
  "audit_days",
  "audit_network_days",
  "inactive_account_days",
] as const;
export type DayField = (typeof DAY_FIELDS)[number];

// The form keeps the day fields as typed text, so an empty field is an error
// instead of silently becoming 0 (= unlimited).
export type PolicyDraft = Omit<RetentionPolicy, DayField> & Record<DayField, string>;

export interface Violation {
  // Same codes as the API (without its "retention_" prefix); i18n: retention.rule.<code>
  code:
    | "days_out_of_range"
    | "jobs_outlive_unlimited_transcripts"
    | "jobs_shorter_than_transcripts"
    | "network_longer_than_audit"
    | "inactive_accounts_too_short";
  fields: DayField[];
}

export function toDraft(p: RetentionPolicy): PolicyDraft {
  const draft = { ...p } as unknown as PolicyDraft;
  for (const f of DAY_FIELDS) draft[f] = String(p[f]);
  return draft;
}

function parseDays(text: string): number {
  return /^\d{1,4}$/.test(text.trim()) ? Number(text.trim()) : NaN;
}

// The policy a draft describes; null while a day field is not a whole number.
export function fromDraft(d: PolicyDraft): RetentionPolicy | null {
  const p = { ...d } as unknown as RetentionPolicy;
  for (const f of DAY_FIELDS) {
    const n = parseDays(d[f]);
    if (Number.isNaN(n)) return null;
    p[f] = n;
  }
  return p;
}

export function draftViolations(d: PolicyDraft): Violation[] {
  const bad = DAY_FIELDS.filter((f) => {
    const n = parseDays(d[f]);
    return Number.isNaN(n) || n < 0 || n > MAX_DAYS;
  });
  if (bad.length) return [{ code: "days_out_of_range", fields: [...bad] }];
  return policyViolations(fromDraft(d)!);
}

export function policyViolations(p: RetentionPolicy): Violation[] {
  const out: Violation[] = [];
  if (p.transcript_days === 0 && p.job_days > 0) {
    out.push({ code: "jobs_outlive_unlimited_transcripts", fields: ["job_days", "transcript_days"] });
  } else if (p.job_days > 0 && p.job_days < p.transcript_days) {
    out.push({ code: "jobs_shorter_than_transcripts", fields: ["job_days", "transcript_days"] });
  }
  if (p.audit_days > 0 && p.audit_network_days > p.audit_days) {
    out.push({ code: "network_longer_than_audit", fields: ["audit_network_days", "audit_days"] });
  }
  if (p.inactive_account_days > 0 && p.inactive_account_days < MIN_INACTIVE_ACCOUNT_DAYS) {
    out.push({ code: "inactive_accounts_too_short", fields: ["inactive_account_days"] });
  }
  return out;
}

// Preview count keys, in the order a run takes the steps.
export const ALWAYS_KEYS = ["stale_jobs", "erasures_pending"] as const;
export const TIME_BASED_KEYS = [
  "accounts",
  "audit_deleted",
  "audit_network_stripped",
  "totp_cleared",
  "media",
  "transcripts",
  "job_records",
  "failed_job_records",
] as const;
// Keys a run log may carry beyond the preview's.
const RUN_KEYS = [
  "stale_jobs",
  "erasures_finished",
  ...TIME_BASED_KEYS,
  "orphan_uploads",
  "orphan_transcripts",
] as const;

// Non-zero counts of a run, split into what it changed and what it only counted.
export function runCounts(run: RetentionRun): { applied: [string, number][]; previewed: [string, number][] } {
  const preview = new Set(Array.isArray(run.counts.preview) ? (run.counts.preview as string[]) : []);
  const applied: [string, number][] = [];
  const previewed: [string, number][] = [];
  for (const key of RUN_KEYS) {
    const n = run.counts[key];
    if (typeof n !== "number" || n <= 0) continue;
    (preview.has(key) ? previewed : applied).push([key, n]);
  }
  return { applied, previewed };
}

// The date from which a job's data goes, as one line for the job list: the
// results (and with them the filename) first, then the entry. Null when nothing
// is scheduled or everything that is scheduled already happened.
export function deletionDate(job: Job): string | null {
  const dates = [job.artifacts_purged_at ? null : job.artifacts_expire_at, job.expires_at].filter(
    (d): d is string => !!d,
  );
  if (!dates.length) return null;
  return dates.reduce((a, b) => (new Date(a) <= new Date(b) ? a : b));
}

// Whether ``next`` deletes anything ``prev`` keeps: a period that becomes shorter
// or gets a limit, or source media deleted on completion. The admin then sees
// what the next run deletes before saving.
export function isStricter(prev: RetentionPolicy, next: RetentionPolicy): boolean {
  if (next.media_delete_on_completion && !prev.media_delete_on_completion) return true;
  return DAY_FIELDS.some((f) => next[f] > 0 && (prev[f] === 0 || next[f] < prev[f]));
}

// Mirror of policy.reset_to_env: the environment's values without switching deletion on.
export function resetToEnv(current: RetentionPolicy, env: RetentionPolicy): RetentionPolicy {
  const mode = env.mode === "on" && current.mode !== "on" ? "dry_run" : env.mode;
  return { ...env, mode };
}
