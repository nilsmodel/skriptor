import { describe, expect, it } from "vitest";
import type { RetentionRun } from "./api";
import {
  deletionDate,
  draftViolations,
  fromDraft,
  isStricter,
  policyViolations,
  resetToEnv,
  runCounts,
  toDraft,
} from "./retention";
import { job, POLICY } from "./test/retentionFixtures";

describe("policy rules (mirror of the API's)", () => {
  it("accepts the defaults and unlimited periods", () => {
    expect(policyViolations(POLICY)).toEqual([]);
    expect(policyViolations({ ...POLICY, transcript_days: 0, job_days: 0, audit_days: 0 })).toEqual([]);
  });

  it("names the broken rule and its fields", () => {
    const codes = (p: typeof POLICY) => policyViolations(p).map((v) => v.code);
    expect(codes({ ...POLICY, transcript_days: 0, job_days: 30 })).toEqual(["jobs_outlive_unlimited_transcripts"]);
    expect(codes({ ...POLICY, transcript_days: 60, job_days: 30 })).toEqual(["jobs_shorter_than_transcripts"]);
    expect(codes({ ...POLICY, audit_days: 20, audit_network_days: 30 })).toEqual(["network_longer_than_audit"]);
    expect(codes({ ...POLICY, inactive_account_days: 10 })).toEqual(["inactive_accounts_too_short"]);
  });

  it("treats empty, fractional and too large input as out of range, never as 0", () => {
    for (const text of ["", "1.5", "-1", "3651", "abc"]) {
      const draft = { ...toDraft(POLICY), audit_days: text };
      expect(draftViolations(draft)).toEqual([{ code: "days_out_of_range", fields: ["audit_days"] }]);
      // Not a whole number at all: no policy (3651 is one, but out of range above).
      if (text !== "3651") expect(fromDraft(draft)).toBeNull();
    }
    expect(fromDraft({ ...toDraft(POLICY), audit_days: "180" })).toEqual({ ...POLICY, audit_days: 180 });
  });

  // The API accepts 0 <= days <= 3650 and an inactive-account period of 0 or >= 30.
  it("accepts the limits the API accepts", () => {
    expect(draftViolations({ ...toDraft(POLICY), audit_days: "3650" })).toEqual([]);
    expect(draftViolations({ ...toDraft(POLICY), audit_days: "0" })).toEqual([]);
    expect(policyViolations({ ...POLICY, inactive_account_days: 30 })).toEqual([]);
    expect(policyViolations({ ...POLICY, inactive_account_days: 29 })).toEqual([
      { code: "inactive_accounts_too_short", fields: ["inactive_account_days"] },
    ]);
  });
});

describe("confirmation rules", () => {
  it("is stricter when a period shrinks or gets a limit", () => {
    expect(isStricter(POLICY, POLICY)).toBe(false);
    expect(isStricter(POLICY, { ...POLICY, transcript_days: 14, job_days: 14 })).toBe(true);
    expect(isStricter({ ...POLICY, audit_days: 0 }, POLICY)).toBe(true);
    expect(isStricter(POLICY, { ...POLICY, audit_days: 0 })).toBe(false);
    expect(isStricter({ ...POLICY, media_delete_on_completion: false }, POLICY)).toBe(true);
  });

  it("resetting never switches deletion on", () => {
    const envOn = { ...POLICY, mode: "on" as const };
    expect(resetToEnv(POLICY, envOn).mode).toBe("dry_run");
    expect(resetToEnv({ ...POLICY, mode: "on" }, envOn).mode).toBe("on");
    expect(resetToEnv({ ...POLICY, mode: "on" }, { ...POLICY, mode: "off" }).mode).toBe("off");
  });
});

describe("dates and run summaries", () => {
  it("shows the earliest pending deletion of a job", () => {
    expect(deletionDate(job())).toBeNull();
    const dated = job({ artifacts_expire_at: "2026-12-01T10:05:00Z", expires_at: "2027-01-01T10:05:00Z" });
    expect(deletionDate(dated)).toBe("2026-12-01T10:05:00Z");
    // Results gone already: the entry's date remains.
    expect(deletionDate({ ...dated, artifacts_purged_at: "2026-12-01T11:00:00Z" })).toBe("2027-01-01T10:05:00Z");
    // The entry can go before its results (e.g. a failed job): the earlier date wins.
    const entryFirst = job({ artifacts_expire_at: "2027-02-01T10:05:00Z", expires_at: "2026-12-15T10:05:00Z" });
    expect(deletionDate(entryFirst)).toBe("2026-12-15T10:05:00Z");
    expect(deletionDate(job({ expires_at: "2027-01-01T10:05:00Z" }))).toBe("2027-01-01T10:05:00Z");
  });

  it("splits a run's counts into changed and only counted", () => {
    const run: RetentionRun = {
      id: "r",
      started_at: "2026-12-01T10:00:00Z",
      finished_at: null,
      trigger: "schedule",
      mode: "dry_run",
      counts: { stale_jobs: 1, transcripts: 3, job_records: 0, orphan_uploads: 2, preview: ["transcripts"], changed: 3 },
      errors: 0,
      error_summary: null,
    };
    expect(runCounts(run)).toEqual({
      applied: [
        ["stale_jobs", 1],
        ["orphan_uploads", 2],
      ],
      previewed: [["transcripts", 3]],
    });
  });

  it("counts everything as changed when a run lists no preview keys", () => {
    const run: RetentionRun = {
      id: "r2",
      started_at: "2026-12-01T10:00:00Z",
      finished_at: "2026-12-01T10:01:00Z",
      trigger: "manual",
      mode: "on",
      counts: { media: 4, erasures_finished: 1, accounts: "2", audit_deleted: -1, unknown_key: 9 },
      errors: 0,
      error_summary: null,
    };
    // Only known keys with a positive number count; the order is the run's.
    expect(runCounts(run)).toEqual({
      applied: [
        ["erasures_finished", 1],
        ["media", 4],
      ],
      previewed: [],
    });
  });
});
