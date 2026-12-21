// Admin card "System": the running version and build, the releases page and,
// with UPDATE_CHECK=true on the server, whether a newer release exists. Admins
// only (GET /admin/system): the footer and /api/branding name no version, so
// the app does not tell anonymous visitors which version runs. The browser
// contacts GitHub only when the admin follows a link.
import { useEffect, useState } from "react";
import { api, errorMessage, type Message, type SystemInfo } from "../api";
import { formatDateTime } from "../format";
import { useI18n } from "../i18n";

// The server builds both links from the configured repository; anything else
// is not put in an href.
function githubLink(url: string | null | undefined): string | null {
  return url && /^https:\/\/github\.com\/[^\s\\]+$/.test(url) ? url : null;
}

function External({ href, children, className }: { href: string | null; children: string; className?: string }) {
  if (!href) return null;
  return (
    <a className={className} href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

export default function SystemCard() {
  const { t, lang } = useI18n();
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const [error, setError] = useState<Message | null>(null);

  useEffect(() => {
    (async () => {
      try {
        setInfo(await api.adminSystem());
      } catch (e) {
        setError(errorMessage(e, t("system.load_error")));
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const update = info?.update_check ? info.update : null;
  const releases = githubLink(info?.releases_url);

  return (
    <div className="card">
      <h2>{t("system.title")}</h2>
      {error && (
        <div className="alert error" role="alert" lang={error.lang}>
          {error.text}
        </div>
      )}
      {info && (
        <>
          {update?.state === "available" && (
            <div className="alert info">
              <strong>{t("system.available", { tag: update.latest ?? "" })}</strong>{" "}
              <External href={githubLink(update.release_url)}>{t("system.release_notes")}</External>
            </div>
          )}
          <div className="kv">
            <span className="k">{t("system.version")}</span>
            <span>{info.version}</span>
            <span className="k">{t("system.build")}</span>
            {info.revision ? (
              <span className="mono" title={info.revision}>
                {info.revision.slice(0, 7)}
              </span>
            ) : (
              <span className="muted">{t("system.build_unknown")}</span>
            )}
            {update && update.state !== "available" && (
              <>
                <span className="k">{t("system.updates")}</span>
                <span>
                  {update.state === "current" ? (
                    <span className="badge succeeded">{t("system.current")}</span>
                  ) : (
                    <span className="badge failed">{t("system.check_failed")}</span>
                  )}{" "}
                  <span className="small muted">
                    {t("system.checked_at", { time: formatDateTime(update.checked_at, lang) })}
                  </span>
                </span>
              </>
            )}
          </div>
          {/* One state for every cause (network, HTTP status, answer): the reason is
              in the API log only, so the hint names none. */}
          {update?.state === "error" && <p className="hint">{t("system.check_failed_hint")}</p>}
          {!info.update_check && <p className="hint">{t("system.check_off")}</p>}
          <p className="small" style={{ marginBottom: 0 }}>
            <External className="touch-link" href={releases}>
              {t("system.releases")}
            </External>
          </p>
        </>
      )}
    </div>
  );
}
