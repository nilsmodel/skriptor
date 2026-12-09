import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api, ApiError, errorMessage, SERVER_LANG, type Job, type Message } from "../api";
import { Spinner } from "../components/Spinner";
import { formatDate } from "../format";
import { useI18n } from "../i18n";

const TERMINAL = ["succeeded", "failed", "canceled"];

export default function JobDetail() {
  const { id } = useParams<{ id: string }>();
  const nav = useNavigate();
  const { t, lang } = useI18n();
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [transcript, setTranscript] = useState<string | null>(null);
  const [transcriptLoading, setTranscriptLoading] = useState(false);
  // 410 Gone: the result file no longer exists (retention, a lifecycle rule).
  const [transcriptGone, setTranscriptGone] = useState(false);
  const [notice, setNotice] = useState<Message | null>(null);
  // Cancel removes its own button: focus goes to the title, next to the status.
  const titleRef = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      setJob(await api.getJob(id));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setError(t("job.not_found"));
    }
  }, [id, t]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (job && TERMINAL.includes(job.status)) return;
    const timer = setInterval(load, 2000);
    return () => clearInterval(timer);
  }, [job, load]);

  useEffect(() => {
    if (!id || !job || job.status !== "succeeded" || job.artifacts_purged_at) return;
    const kind = job.artifacts.find((a) => a.kind === "txt")
      ? "txt"
      : job.artifacts.find((a) => a.kind === "vtt")
        ? "vtt"
        : job.artifacts[0]?.kind;
    if (!kind) return;
    let cancelled = false;
    (async () => {
      setTranscriptLoading(true);
      try {
        const { url } = await api.download(id, kind);
        const resp = await fetch(url);
        if (!resp.ok) throw new ApiError(resp.status, String(resp.status), null, null);
        const text = await resp.text();
        if (!cancelled) setTranscript(text);
      } catch (e) {
        if (!cancelled) {
          setTranscript(null);
          setTranscriptGone(e instanceof ApiError && (e.status === 410 || e.status === 404));
        }
      } finally {
        if (!cancelled) setTranscriptLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [id, job]);

  async function download(kind: string) {
    if (!id) return;
    setNotice(null);
    try {
      const { url } = await api.download(id, kind);
      window.open(url, "_blank");
    } catch (e) {
      setNotice(
        e instanceof ApiError && e.status === 410
          ? { text: t("retention.file_gone") }
          : errorMessage(e, t("account.err_generic")),
      );
    }
  }

  async function cancel() {
    if (!id) return;
    setJob(await api.cancelJob(id));
    titleRef.current?.focus();
  }

  async function remove() {
    if (!id || !confirm(t("job.delete_confirm"))) return;
    await api.deleteJob(id);
    nav("/");
  }

  if (error)
    return (
      <div className="alert error" role="alert">
        {error}
      </div>
    );
  if (!job) return <Spinner />;

  const params = job.params as Record<string, unknown>;
  const active = !TERMINAL.includes(job.status);
  const modelKey = String(params.model ?? "");
  const purged = !!job.artifacts_purged_at;

  return (
    <>
      <div className="between" style={{ marginBottom: "1rem" }}>
        <button className="ghost small" onClick={() => nav("/")}>
          ← {t("job.back")}
        </button>
        <div className="tag-list">
          {active && (
            <button className="secondary small" onClick={cancel}>
              {t("job.cancel")}
            </button>
          )}
          <button className="danger small" onClick={remove}>
            {t("job.delete")}
          </button>
        </div>
      </div>

      <div className="card">
        <div className="between">
          <h2 ref={titleRef} tabIndex={-1} style={{ margin: 0 }}>
            {job.original_filename ?? t("job.title_from", { date: formatDate(job.created_at, lang) })}
          </h2>
          {/* The page polls: a change from queued to running to done or failed is announced. */}
          <span className={`badge ${job.status}`} role="status">
            {t(`status.${job.status}`)}
          </span>
        </div>

        {active && (
          <div style={{ marginTop: "1.1rem" }}>
            <div className="small muted" style={{ marginBottom: "0.35rem" }}>
              {(job.stage ? t(`stage.${job.stage}`) : "…")} · {job.progress}%
            </div>
            <div className="progress">
              <div style={{ width: `${job.progress}%` }} />
            </div>
          </div>
        )}

        {/* Written by the worker, in German like every text of the server. */}
        {job.error && (
          <div className="alert error" style={{ marginTop: "1rem" }} lang={SERVER_LANG}>
            {job.error}
          </div>
        )}

        <div className="kv" style={{ marginTop: "1.25rem" }}>
          <span className="k">{t("job.kv_quality")}</span>
          <span>{modelKey ? t(`model.${modelKey}`) : "—"}</span>
          <span className="k">{t("job.kv_language")}</span>
          <span>{job.detected_language ?? String(params.language ?? t("job.kv_language_auto"))}</span>
          <span className="k">{t("job.kv_diarization")}</span>
          <span>{params.diarize ? t("job.diarization_on") : t("job.diarization_off")}</span>
          {job.artifacts_expire_at && !purged && (
            <>
              <span className="k">{t("retention.kv_results_until")}</span>
              <span>{formatDate(job.artifacts_expire_at, lang)}</span>
            </>
          )}
          {job.expires_at && (
            <>
              <span className="k">{t("retention.kv_entry_until")}</span>
              <span>{t("retention.from_date", { date: formatDate(job.expires_at, lang) })}</span>
            </>
          )}
          {job.media_purged_at && (
            <>
              <span className="k">{t("retention.kv_media")}</span>
              <span>{t("retention.media_deleted_on", { date: formatDate(job.media_purged_at, lang) })}</span>
            </>
          )}
        </div>
        {(job.artifacts_expire_at || job.expires_at) && (
          <p className="hint">{t("retention.dates_hint")}</p>
        )}
      </div>

      {purged && (
        <div className="alert info" role="status">
          {t("retention.results_purged", { date: formatDate(job.artifacts_purged_at!, lang) })}
        </div>
      )}

      {job.status === "succeeded" && !purged && (
        <div className="card">
          <h2 id="transcript-title">{t("job.transcript_title")}</h2>
          {transcriptLoading ? (
            <Spinner />
          ) : transcript ? (
            // A scroll area of its own: focusable, so that keys scroll it also where the
            // browser does not focus scroll areas (Safari), and read in the language
            // detected in the recording.
            <pre
              className="transcript"
              tabIndex={0}
              role="region"
              aria-labelledby="transcript-title"
              lang={job.detected_language ?? undefined}
            >
              {transcript}
            </pre>
          ) : (
            <p className="muted">{transcriptGone ? t("retention.file_gone") : t("job.transcript_empty")}</p>
          )}
        </div>
      )}

      {job.status === "succeeded" && !purged && (
        <div className="card">
          <h2>{t("job.download_title")}</h2>
          {notice && (
            <div className="alert error" role="alert" lang={notice.lang}>
              {notice.text}
            </div>
          )}
          {job.artifacts.length === 0 ? (
            <p className="muted">{t("job.download_empty")}</p>
          ) : (
            <div className="tag-list">
              {job.artifacts.map((a) => (
                <button key={a.kind} className="secondary small" onClick={() => download(a.kind)}>
                  {t(`format.${a.kind}`)} ↓
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </>
  );
}
