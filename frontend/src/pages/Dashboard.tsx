import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError, errorMessage, uploadToStorage, type Capabilities, type Job, type Message } from "../api";
import { formatBytes, formatDate, formatDateTime } from "../format";
import { useI18n } from "../i18n";
import { deletionDate } from "../retention";

const ALL_FORMATS = ["txt", "srt", "vtt", "tsv", "json"];
const PAGE_SIZE = 20;
const ACTIVE = ["running", "queued", "pending"];

// Under the created date: when retention deletes the job's results (and with them
// the filename) or its entry, or that the results are already gone.
export function DeletionNote({ job }: { job: Job }) {
  const { t, lang } = useI18n();
  if (job.artifacts_purged_at) return <span className="deletion-note">{t("retention.results_deleted")}</span>;
  const date = deletionDate(job);
  if (!date) return null;
  return <span className="deletion-note">{t("retention.deleted_from", { date: formatDate(date, lang) })}</span>;
}

export default function Dashboard() {
  const nav = useNavigate();
  const { t, lang } = useI18n();
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  const [statusFilter, setStatusFilter] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [drag, setDrag] = useState(false);
  const [model, setModel] = useState("");
  const [language, setLanguage] = useState("");
  const [diarize, setDiarize] = useState(false);
  const [minSpk, setMinSpk] = useState("");
  const [maxSpk, setMaxSpk] = useState("");
  const [formats, setFormats] = useState<string[]>(["txt"]);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<Message | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const loadJobs = useCallback(async () => {
    try {
      const res = await api.listJobs({
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      });
      setJobs(res.jobs);
      setTotal(res.total);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) nav("/login");
    }
  }, [nav, statusFilter, page]);

  useEffect(() => {
    (async () => {
      try {
        const c = await api.capabilities();
        setCaps(c);
        setModel(c.default_model);
        setDiarize(c.diarization_available);
        setLoadError(null);
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          nav("/login");
          return;
        }
        setLoadError(t("dashboard.err_load"));
      }
    })();
  }, [nav, t]);

  useEffect(() => {
    loadJobs();
    const timer = setInterval(loadJobs, 3000);
    return () => clearInterval(timer);
  }, [loadJobs]);

  function toggleFormat(f: string) {
    setFormats((cur) => (cur.includes(f) ? cur.filter((x) => x !== f) : [...cur, f]));
  }

  function pickFile(f: File | null) {
    setFile(f);
    setError(null);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return setError({ text: t("dashboard.err_no_file") });
    if (formats.length === 0) return setError({ text: t("dashboard.err_no_format") });
    setBusy(true);
    setError(null);
    setProgress(0);
    try {
      const up = await api.createUpload(file.name);
      await uploadToStorage(up.upload_url, file, setProgress, up.proxy);
      setProgress(null);
      const job = await api.createJob({
        object_key: up.object_key,
        original_filename: file.name,
        model,
        language: language.trim() || null,
        diarize,
        min_speakers: minSpk ? Number(minSpk) : null,
        max_speakers: maxSpk ? Number(maxSpk) : null,
        align: true,
        output_formats: formats,
      });
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      nav(`/jobs/${job.id}`);
    } catch (err) {
      setProgress(null);
      setError(errorMessage(err, t("dashboard.err_generic")));
    } finally {
      setBusy(false);
    }
  }

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  // What screen readers hear of the upload: the visible text changes with every
  // percent, this only in 25 % steps, then that the job is being started.
  const uploadStatus =
    progress !== null
      ? t("dashboard.uploading", { pct: Math.floor(progress / 25) * 25 })
      : busy
        ? t("dashboard.submitting")
        : "";
  const filterOptions = [
    { value: "", label: t("filter.all") },
    { value: "running", label: t("status.running") },
    { value: "queued", label: t("status.queued") },
    { value: "succeeded", label: t("status.succeeded") },
    { value: "failed", label: t("status.failed") },
    { value: "canceled", label: t("status.canceled") },
  ];

  return (
    <>
      {loadError && (
        <div className="alert error" role="alert">
          {loadError}
        </div>
      )}

      <div className="card">
        <h2>{t("dashboard.new_title")}</h2>
        {error && (
          <div className="alert error" role="alert" lang={error.lang}>
            {error.text}
          </div>
        )}

        <form onSubmit={submit} className="stack">
          {/* The file input is hidden, so the zone itself is the keyboard's way to it:
              focusable, a button to screen readers, Enter or Space opens the chooser. */}
          <div
            className={`dropzone ${drag ? "drag" : ""}`}
            role="button"
            tabIndex={0}
            onClick={() => fileRef.current?.click()}
            onKeyDown={(e) => {
              if (e.key !== "Enter" && e.key !== " ") return;
              e.preventDefault();
              fileRef.current?.click();
            }}
            onDragOver={(e) => {
              e.preventDefault();
              setDrag(true);
            }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDrag(false);
              pickFile(e.dataTransfer.files?.[0] ?? null);
            }}
          >
            {file ? (
              <div>
                <strong>{file.name}</strong>
                <div className="small muted">
                  {formatBytes(file.size, lang)} · {t("dashboard.dropzone_change")}
                </div>
              </div>
            ) : (
              <div>
                <strong>{t("dashboard.dropzone_title")}</strong>
                <div className="small muted">{t("dashboard.dropzone_hint")}</div>
              </div>
            )}
            <input
              ref={fileRef}
              type="file"
              hidden
              accept={caps ? [...caps.accepted_media, "audio/*", "video/*"].join(",") : "audio/*,video/*"}
              onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
            />
          </div>

          <div className="row">
            <div>
              <label htmlFor="up-model">{t("dashboard.quality")}</label>
              <select
                id="up-model"
                aria-describedby="up-model-hint"
                value={model}
                onChange={(e) => setModel(e.target.value)}
              >
                {caps?.models.map((m) => (
                  <option key={m} value={m}>
                    {t(`model.${m}`)}
                  </option>
                ))}
              </select>
              <div className="hint" id="up-model-hint">
                {t("dashboard.quality_hint")}
              </div>
            </div>
            <div>
              <label htmlFor="up-language">{t("dashboard.language")}</label>
              <input
                id="up-language"
                aria-describedby="up-language-hint"
                placeholder={t("dashboard.language_placeholder")}
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
              />
              <div className="hint" id="up-language-hint">
                {t("dashboard.language_hint")}
              </div>
            </div>
          </div>

          <div className="subcard">
            <label className="check">
              <input
                type="checkbox"
                checked={diarize}
                disabled={!caps?.diarization_available}
                onChange={(e) => setDiarize(e.target.checked)}
              />
              <span>
                <strong>{t("dashboard.diarize")}</strong> — {t("dashboard.diarize_desc")}
              </span>
            </label>
            {!caps?.diarization_available && (
              <div className="hint" style={{ marginTop: "0.5rem" }}>
                {t("dashboard.diarize_unavailable")}
              </div>
            )}
            {diarize && caps?.diarization_available && (
              <div className="row" style={{ marginTop: "0.85rem" }}>
                <div>
                  <label htmlFor="up-min-speakers">{t("dashboard.speakers_min")}</label>
                  <input id="up-min-speakers" type="number" min={1} max={50} placeholder={t("common.optional")} value={minSpk} onChange={(e) => setMinSpk(e.target.value)} />
                </div>
                <div>
                  <label htmlFor="up-max-speakers">{t("dashboard.speakers_max")}</label>
                  <input id="up-max-speakers" type="number" min={1} max={50} placeholder={t("common.optional")} value={maxSpk} onChange={(e) => setMaxSpk(e.target.value)} />
                </div>
              </div>
            )}
          </div>

          <fieldset className="plain" aria-describedby="up-formats-hint">
            <legend className="label">{t("dashboard.formats")}</legend>
            <div className="tag-list">
              {ALL_FORMATS.map((f) => (
                <label key={f} className="check">
                  <input type="checkbox" checked={formats.includes(f)} onChange={() => toggleFormat(f)} />
                  {t(`format.${f}`)}
                </label>
              ))}
            </div>
            <div className="hint" id="up-formats-hint">
              {t("dashboard.formats_hint")}
            </div>
          </fieldset>

          {progress !== null && (
            <div>
              <div className="small muted" id="up-progress-text">
                {t("dashboard.uploading", { pct: progress })}
              </div>
              <div
                className="progress"
                role="progressbar"
                aria-labelledby="up-progress-text"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={progress}
              >
                <div style={{ width: `${progress}%` }} />
              </div>
            </div>
          )}
          {/* Always present, so screen readers watch it from the start. */}
          <div className="sr-only" role="status">
            {uploadStatus}
          </div>

          <div>
            <button disabled={busy || !file}>{busy ? t("dashboard.submitting") : t("dashboard.submit")}</button>
          </div>
        </form>
      </div>

      <div className="card">
        <div className="between" style={{ marginBottom: "1rem" }}>
          <h2 style={{ margin: 0 }}>{t("dashboard.list_title")}</h2>
          <div className="toolbar">
            <select
              aria-label={t("dashboard.col_status")}
              value={statusFilter}
              onChange={(e) => {
                setPage(0);
                setStatusFilter(e.target.value);
              }}
            >
              {filterOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
            <button className="ghost small" onClick={loadJobs}>
              {t("common.refresh")}
            </button>
          </div>
        </div>

        {jobs.length === 0 ? (
          <p className="muted">{statusFilter ? t("dashboard.list_empty_filtered") : t("dashboard.list_empty")}</p>
        ) : (
          <>
            <div className="table-wrap">
              <table className="table-cards">
                <thead>
                  <tr>
                    <th>{t("dashboard.col_file")}</th>
                    <th>{t("dashboard.col_status")}</th>
                    <th>{t("dashboard.col_progress")}</th>
                    <th>{t("dashboard.col_language")}</th>
                    <th>{t("dashboard.col_created")}</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((j) => (
                    <tr key={j.id} style={{ cursor: "pointer" }} onClick={() => nav(`/jobs/${j.id}`)}>
                      {/* The row opens the job for the mouse, the link for keyboard and screen
                          readers. Its click must not reach the row as well: two navigations
                          would leave the job twice in the history, and Back would stay on it. */}
                      <td data-label={t("dashboard.col_file")}>
                        <Link to={`/jobs/${j.id}`} onClick={(e) => e.stopPropagation()}>
                          {j.original_filename ?? t("job.title_from", { date: formatDate(j.created_at, lang) })}
                        </Link>
                      </td>
                      <td data-label={t("dashboard.col_status")}>
                        <span className={`badge ${j.status}`}>{t(`status.${j.status}`)}</span>
                      </td>
                      <td data-label={t("dashboard.col_progress")} className="small muted">
                        {ACTIVE.includes(j.status) ? `${j.progress}%${j.stage ? ` · ${t(`stage.${j.stage}`)}` : ""}` : "—"}
                      </td>
                      <td data-label={t("dashboard.col_language")}>{j.detected_language ?? "—"}</td>
                      <td data-label={t("dashboard.col_created")} className="small muted">
                        <span className="cell-lines">
                          <span>{formatDateTime(j.created_at, lang)}</span>
                          <DeletionNote job={j} />
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {total > PAGE_SIZE && (
              <div className="pager">
                <span>
                  {t("dashboard.pager_range", {
                    from: page * PAGE_SIZE + 1,
                    to: Math.min((page + 1) * PAGE_SIZE, total),
                    total,
                  })}
                </span>
                <div className="tag-list">
                  <button className="secondary small" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
                    {t("common.previous")}
                  </button>
                  <button className="secondary small" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
                    {t("common.next")}
                  </button>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </>
  );
}
