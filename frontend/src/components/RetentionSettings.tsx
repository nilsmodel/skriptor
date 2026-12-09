// Admin card "Aufbewahrung & Löschung": the retention periods and mode, a preview of
// what the next run would delete, "run now", the run history and the bucket
// lifecycle status. Nothing switches deletion on without showing the preview first.
import { Fragment, useCallback, useEffect, useState } from "react";
import {
  api,
  errorMessage,
  type AdminSettings,
  type LifecycleStatus,
  type Message,
  type RetentionPolicy,
  type RetentionPreview,
  type RetentionRuns,
} from "../api";
import { formatBytes, formatDate, formatDateTime } from "../format";
import { useI18n } from "../i18n";
import {
  ALWAYS_KEYS,
  DAY_FIELDS,
  TIME_BASED_KEYS,
  draftViolations,
  fromDraft,
  isStricter,
  resetToEnv,
  runCounts,
  toDraft,
  type PolicyDraft,
} from "../retention";
import { Spinner } from "./Spinner";

// The maintenance service polls every 30 s; a request older than this has not been
// picked up (service stopped, or a long run in progress).
const RUN_REQUEST_STALE_MS = 2 * 60 * 1000;
const RUNS_POLL_MS = 10_000;

const MODE_BADGE = { on: "succeeded", dry_run: "running", off: "queued" } as const;
const LIFECYCLE_BADGE: Record<string, string> = {
  ok: "succeeded",
  missing: "canceled",
  drift: "canceled",
  error: "failed",
};

export default function RetentionSettings() {
  const { t, tn, lang } = useI18n();
  const days = (n: number) => tn("retention.days", n);
  const [settings, setSettings] = useState<AdminSettings | null>(null);
  const [draft, setDraft] = useState<PolicyDraft | null>(null);
  const [preview, setPreview] = useState<RetentionPreview | null>(null);
  const [runs, setRuns] = useState<RetentionRuns | null>(null);
  const [lifecycle, setLifecycle] = useState<LifecycleStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const apply = useCallback((s: AdminSettings) => {
    setSettings(s);
    setDraft(toDraft(s.retention.policy));
  }, []);

  const loadRuns = useCallback(async () => {
    try {
      setRuns(await api.retentionRuns());
    } catch {
      // The history is secondary: the form stays usable without it.
    }
  }, []);

  const loadLifecycle = useCallback(async () => {
    try {
      setLifecycle(await api.retentionLifecycle());
    } catch {
      setLifecycle(null);
    }
  }, []);

  useEffect(() => {
    (async () => {
      try {
        apply(await api.adminSettings());
      } catch (e) {
        setError(errorMessage(e, t("retention.load_error")));
      }
    })();
    loadRuns();
    loadLifecycle();
    // Once on mount: a language switch must not discard unsaved form values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // While a requested run waits or runs, refresh the history until it is done.
  const waiting = runs?.run_requested_at ?? null;
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(async () => {
      const next = await api.retentionRuns().catch(() => null);
      if (!next) return;
      setRuns(next);
      if (!next.run_requested_at) loadLifecycle();
    }, RUNS_POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, loadLifecycle]);

  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setInfo(null);
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    } finally {
      setBusy(false);
    }
  }

  function summary(p: RetentionPreview): string {
    return TIME_BASED_KEYS.filter((k) => (p.counts[k] ?? 0) > 0)
      .map((k) => `• ${t(`retention.count.${k}`)}: ${countText(p, k)}`)
      .join("\n");
  }

  function countText(p: RetentionPreview, key: string): string {
    const n = p.counts[key] ?? 0;
    const bytes = p.counts.transcript_bytes ?? 0;
    return key === "transcripts" && n > 0 && bytes > 0 ? `${n} (${formatBytes(bytes, lang)})` : String(n);
  }

  // Shows what the next run deletes under ``candidate`` and asks; true = go ahead.
  async function confirmDeletions(candidate: RetentionPolicy): Promise<boolean> {
    const p = await api.previewRetention(candidate);
    setPreview(p);
    if (p.deletions === 0) return true;
    return confirm(t("retention.confirm_deletions", { summary: summary(p) }));
  }

  // Ask before deletion is switched on, or made stricter while it is on.
  function needsConfirmation(next: RetentionPolicy): boolean {
    if (!settings || next.mode !== "on") return false;
    const r = settings.retention;
    return r.effective_mode !== "on" || isStricter(r.policy, next);
  }

  const save = () =>
    act(async () => {
      const next = draft && fromDraft(draft);
      if (!next) return;
      if (needsConfirmation(next) && !(await confirmDeletions(next))) return;
      apply(await api.saveRetention(next));
      setInfo(t("retention.saved"));
      loadLifecycle();
    });

  const activate = () =>
    act(async () => {
      if (!settings) return;
      const next = { ...settings.retention.policy, mode: "on" as const };
      if (!(await confirmDeletions(next))) return;
      apply(await api.activateRetention());
      setInfo(t("retention.activated"));
      loadLifecycle();
    });

  const reset = () =>
    act(async () => {
      if (!settings || !confirm(t("retention.confirm_reset"))) return;
      const next = resetToEnv(settings.retention.policy, settings.retention.env);
      if (needsConfirmation(next) && !(await confirmDeletions(next))) return;
      apply(await api.resetRetention());
      setInfo(t("retention.reset_done"));
      loadLifecycle();
    });

  const runPreview = () =>
    act(async () => {
      const candidate = draft ? fromDraft(draft) : null;
      if (!candidate) return;
      const p = await api.previewRetention(candidate);
      setPreview(p);
      // The card appears below the button without moving focus: announce its total.
      setInfo(p.deletions === 0 ? t("retention.preview_nothing") : tn("retention.preview_total", p.deletions));
    });

  const runNow = () =>
    act(async () => {
      const res = await api.requestRetentionRun();
      await loadRuns();
      setInfo(t(res.effective_mode === "on" ? "retention.run_requested_on" : "retention.run_requested_preview"));
    });

  if (!settings || !draft) {
    return (
      <div className="card">
        <h2>{t("retention.title")}</h2>
        {error ? (
          <div className="alert error" role="alert" lang={error.lang}>
            {error.text}
          </div>
        ) : (
          <Spinner />
        )}
      </div>
    );
  }

  const r = settings.retention;
  const violations = draftViolations(draft);
  const badFields = new Set<string>(violations.flatMap((v) => v.fields));
  const canActivate = r.preview_required && (!r.locked || r.env.mode === "on");
  const lastRun = runs?.runs[0];
  const requestedAt = runs?.run_requested_at ?? null;
  const requestStale = requestedAt !== null && Date.now() - new Date(requestedAt).getTime() > RUN_REQUEST_STALE_MS;
  // Decision D14: the backup service's sets keep deleted data for their whole
  // window; warn when that is longer than the audit log is kept.
  const backup = settings.backup;
  const auditDays = fromDraft(draft)?.audit_days ?? r.policy.audit_days;
  const backupOutlivesAudit = !!backup && auditDays > 0 && backup.window_days > auditDays;

  return (
    <div className="card retention">
      <h2>{t("retention.title")}</h2>
      <p className="hint lead">{t("retention.intro")}</p>
      {error && (
        <div className="alert error" role="alert" lang={error.lang}>
          {error.text}
        </div>
      )}
      {/* Mounted before the message appears, so screen readers announce it. */}
      <div role="status">{info && <div className="alert success">{info}</div>}</div>

      {r.preview_required && (
        <div className="alert info">
          <p className="alert-text">{t("retention.upgrade_banner")}</p>
          {canActivate ? (
            <button className="small" disabled={busy} onClick={activate}>
              {t("retention.activate")}
            </button>
          ) : (
            <p className="alert-text">{t("retention.locked_no_activate")}</p>
          )}
        </div>
      )}
      {r.locked && <div className="alert info">{t("retention.locked")}</div>}

      <div className="kv">
        <span className="k">{t("retention.effective_mode")}</span>
        <span>
          <span className={`badge ${MODE_BADGE[r.effective_mode]}`}>{t(`retention.mode_${r.effective_mode}`)}</span>
        </span>
        {settings.updated_by && (
          <>
            <span className="k">{t("retention.last_changed")}</span>
            <span>{formatDateTime(settings.updated_at, lang)}</span>
          </>
        )}
      </div>

      <form
        className="retention-form"
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <fieldset className="plain" disabled={r.locked || busy}>
          <legend className="sr-only">{t("retention.title")}</legend>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="ret-mode">{t("retention.mode")}</label>
              <select
                id="ret-mode"
                aria-describedby="ret-mode-hint"
                value={draft.mode}
                onChange={(e) => setDraft({ ...draft, mode: e.target.value as PolicyDraft["mode"] })}
              >
                <option value="off">{t("retention.mode_off")}</option>
                <option value="dry_run">{t("retention.mode_dry_run")}</option>
                <option value="on">{t("retention.mode_on")}</option>
              </select>
              <div className="hint" id="ret-mode-hint">
                {t(
                  draft.mode === "on" && r.effective_mode !== "on"
                    ? "retention.mode_hint_pending"
                    : `retention.mode_hint_${draft.mode}`,
                )}
              </div>
            </div>
            <div className="field" role="group" aria-labelledby="ret-media-title">
              <span className="label" id="ret-media-title">
                {t("retention.media_title")}
              </span>
              <label className="check">
                <input
                  type="checkbox"
                  aria-describedby="ret-media-hint"
                  checked={draft.media_delete_on_completion}
                  onChange={(e) => setDraft({ ...draft, media_delete_on_completion: e.target.checked })}
                />
                {t("retention.media_delete_on_completion")}
              </label>
              <div className="hint" id="ret-media-hint">
                {t("retention.media_delete_on_completion_hint")}
              </div>
            </div>
            {DAY_FIELDS.map((f) => (
              <div className="field" key={f}>
                <label htmlFor={`ret-${f}`}>{t(`retention.field.${f}`)}</label>
                <input
                  id={`ret-${f}`}
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={3650}
                  step={1}
                  value={draft[f]}
                  aria-invalid={badFields.has(f)}
                  aria-describedby={`ret-${f}-hint`}
                  onChange={(e) => setDraft({ ...draft, [f]: e.target.value })}
                />
                <div className="hint" id={`ret-${f}-hint`}>
                  {t(`retention.hint.${f}`)}
                </div>
              </div>
            ))}
          </div>
          {violations.length > 0 && (
            <div className="alert error" role="alert">
              {violations.map((v) => (
                <div key={v.code}>{t(`retention.rule.${v.code}`)}</div>
              ))}
            </div>
          )}
          {!r.locked && (
            <div className="tag-list">
              <button type="submit" disabled={violations.length > 0}>
                {t("retention.save")}
              </button>
              <button type="button" className="ghost" onClick={reset}>
                {t("retention.reset")}
              </button>
            </div>
          )}
        </fieldset>
      </form>

      {backup && backupOutlivesAudit && (
        <div className="alert info" role="note">
          {t("retention.backup_warning", {
            window: days(backup.window_days),
            audit: days(auditDays),
            keep: backup.keep,
          })}
        </div>
      )}

      <div className="section-head">
        <h3>{t("retention.preview_title")}</h3>
        <button className="secondary small" disabled={busy || violations.length > 0} onClick={runPreview}>
          {t("retention.preview")}
        </button>
      </div>
      <p className="hint">{t("retention.preview_intro")}</p>
      {preview && (
        <div className="subcard" data-testid="retention-preview">
          <div className="kv counts">
            {TIME_BASED_KEYS.map((k) => (
              <Fragment key={k}>
                <span className="k">{t(`retention.count.${k}`)}</span>
                <span>{countText(preview, k)}</span>
              </Fragment>
            ))}
          </div>
          <p className="small preview-total">
            {preview.deletions === 0
              ? t("retention.preview_nothing")
              : tn("retention.preview_total", preview.deletions)}
          </p>
          {preview.inactive_accounts.length > 0 && (
            <>
              <p className="small">{t("retention.preview_accounts")}</p>
              <ul className="plain-list small">
                {preview.inactive_accounts.map((a) => (
                  <li key={a.id}>
                    <span className="wrap-anywhere">{a.email}</span>{" "}
                    <span className="muted">
                      {t("retention.last_activity", { date: formatDate(a.last_activity_at, lang) })}
                    </span>
                  </li>
                ))}
              </ul>
              {preview.inactive_accounts_truncated && (
                <p className="hint">{t("retention.preview_accounts_more")}</p>
              )}
            </>
          )}
          <p className="small always-title">{t("retention.always_title")}</p>
          <div className="kv counts">
            {ALWAYS_KEYS.map((k) => (
              <Fragment key={k}>
                <span className="k">{t(`retention.count.${k}`)}</span>
                <span>{preview.counts[k] ?? 0}</span>
              </Fragment>
            ))}
            {lastRun && (
              <>
                <span className="k">{t("retention.count.orphans_last_run")}</span>
                <span>
                  {Number(lastRun.counts.orphan_uploads ?? 0) + Number(lastRun.counts.orphan_transcripts ?? 0)}
                </span>
              </>
            )}
          </div>
          <p className="hint">{t("retention.preview_hint", { time: formatDateTime(preview.computed_at, lang) })}</p>
        </div>
      )}

      <div className="section-head">
        <h3>{t("retention.runs_title")}</h3>
        <button className="secondary small" disabled={busy} onClick={runNow}>
          {t("retention.run_now")}
        </button>
      </div>
      <p className="hint">
        {t(r.effective_mode === "on" ? "retention.run_now_hint_on" : "retention.run_now_hint_preview")}
      </p>
      {requestedAt && (
        <div className="alert info" role="status">
          {t(requestStale ? "retention.run_waiting_stale" : "retention.run_waiting", {
            time: formatDateTime(requestedAt, lang),
          })}
        </div>
      )}
      {runs && runs.erasures_pending > 0 && (
        <p className="small">{t("retention.erasures_pending", { n: runs.erasures_pending })}</p>
      )}
      {runs && runs.runs.length === 0 ? (
        <p className="muted">{t("retention.runs_empty")}</p>
      ) : (
        runs && (
          <div className="table-wrap">
            <table className="table-cards">
              <thead>
                <tr>
                  <th>{t("retention.col_started")}</th>
                  <th>{t("retention.col_trigger")}</th>
                  <th>{t("retention.col_mode")}</th>
                  <th>{t("retention.col_result")}</th>
                  <th>{t("retention.col_errors")}</th>
                </tr>
              </thead>
              <tbody>
                {runs.runs.map((run) => {
                  const { applied, previewed } = runCounts(run);
                  const list = (items: [string, number][]) =>
                    items.map(([k, n]) => `${t(`retention.count.${k}`)} ${n}`).join(" · ");
                  return (
                    <tr key={run.id}>
                      <td data-label={t("retention.col_started")}>{formatDateTime(run.started_at, lang)}</td>
                      <td data-label={t("retention.col_trigger")}>{t(`retention.trigger_${run.trigger}`)}</td>
                      <td data-label={t("retention.col_mode")}>{t(`retention.mode_${run.mode}`)}</td>
                      <td data-label={t("retention.col_result")} className="small">
                        <span className="cell-lines">
                          {applied.length === 0 && previewed.length === 0 && (
                            <span className="muted">{t("retention.run_nothing")}</span>
                          )}
                          {applied.length > 0 && <span>{t("retention.run_changed", { list: list(applied) })}</span>}
                          {previewed.length > 0 && (
                            <span className="muted">{t("retention.run_would", { list: list(previewed) })}</span>
                          )}
                          {run.counts.incomplete === true && (
                            <span className="muted">{t("retention.run_incomplete")}</span>
                          )}
                        </span>
                      </td>
                      <td data-label={t("retention.col_errors")}>
                        {run.errors > 0 ? (
                          <span className="cell-lines">
                            <span>
                              <span className="badge failed">{run.errors}</span>
                            </span>
                            {run.error_summary?.includes("held back") && (
                              <span className="small">{t("retention.orphans_held")}</span>
                            )}
                            {run.error_summary && (
                              <span className="small muted">
                                {t("retention.error_detail")}{" "}
                                {/* The run writes this summary in fixed English words. */}
                                <span lang="en">{run.error_summary}</span>
                              </span>
                            )}
                          </span>
                        ) : (
                          "0"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )
      )}

      <h3>{t("retention.lifecycle_title")}</h3>
      {lifecycle ? (
        <>
          <div className="kv">
            {lifecycle.areas.map((a) => (
              <Fragment key={a.area}>
                <span className="k">{t(`retention.area_${a.area}`)}</span>
                <span>
                  {a.days ? t("retention.lifecycle_rule", { days: days(a.days) }) : t("retention.lifecycle_none")}{" "}
                  <span className={`badge ${LIFECYCLE_BADGE[a.state] ?? "queued"}`}>
                    {t(`retention.lifecycle_${a.state}`)}
                  </span>
                </span>
              </Fragment>
            ))}
          </div>
          <p className="hint">
            {t(lifecycle.effective_mode === "on" ? "retention.lifecycle_hint_on" : "retention.lifecycle_hint_off")}
          </p>
        </>
      ) : (
        <p className="muted">{t("retention.lifecycle_unknown")}</p>
      )}

      {backup && (
        <>
          <h3>{t("retention.backup_title")}</h3>
          <p className="hint">
            {t("retention.backup_hint", {
              backups: tn("retention.last_backups", backup.keep),
              window: days(backup.window_days),
              journal: days(backup.journal_days),
            })}
          </p>
        </>
      )}
    </div>
  );
}
