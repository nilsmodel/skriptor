// "Aufbewahrung": the retention periods that apply now, in plain words (decision
// D15: periods only, generated from the configuration, no legal text). On the
// account page with the account's own inactivity date, on the public page
// /retention without one.
import type { Me, PrivacyPolicy } from "../api";
import { formatDate } from "../format";
import { useI18n } from "../i18n";

export function RetentionCard({
  me,
  policy,
  title,
}: {
  me: Me | null;
  policy: PrivacyPolicy | null;
  title?: string;
}) {
  const { t, lang } = useI18n();

  if (!policy) return null;
  const r = policy.retention;
  const days = (n: number) => t(n === 1 ? "retention.days_one" : "retention.days_other", { n });
  const after = (n: number) => (n ? t("retention.after_end", { days: days(n) }) : t("retention.unlimited"));
  const media = r.media_delete_on_completion
    ? r.media_max_days
      ? t("retention.media_on_completion_max", { days: days(r.media_max_days) })
      : t("retention.media_on_completion")
    : r.media_max_days
      ? t("retention.media_after_upload", { days: days(r.media_max_days) })
      : t("retention.unlimited");
  const account = !r.inactive_account_days
    ? t("retention.account_kept")
    : me?.inactive_deletion_after
      ? t("retention.account_until", { date: formatDate(me.inactive_deletion_after, lang) })
      : me?.role === "admin"
        ? t("retention.account_kept_admin")
        : t("retention.account_after", { days: days(r.inactive_account_days) });

  return (
    <div className="card">
      <h2>{title ?? t("account.retention_title")}</h2>
      {!r.active ? (
        <p className="muted" style={{ margin: 0 }}>
          {t(me ? "account.retention_inactive" : "retention_page.inactive")}
        </p>
      ) : (
        <>
          <div className="kv">
            <span className="k">{t("account.retention_media")}</span>
            <span>{media}</span>
            <span className="k">{t("account.retention_transcripts")}</span>
            <span>{after(r.transcript_days)}</span>
            <span className="k">{t("account.retention_jobs")}</span>
            <span>{after(r.job_days)}</span>
            <span className="k">{t("account.retention_failed_jobs")}</span>
            <span>{after(r.failed_job_days)}</span>
            <span className="k">{t("account.retention_audit")}</span>
            <span>
              {r.audit_days ? days(r.audit_days) : t("retention.unlimited")}
              {r.audit_network_days > 0 &&
                ` · ${t("account.retention_audit_network", { days: days(r.audit_network_days) })}`}
            </span>
            <span className="k">{t("account.retention_account")}</span>
            <span>{account}</span>
          </div>
          <p className="hint" style={{ marginBottom: 0 }}>
            {t(me ? "account.retention_hint" : "retention_page.hint")}
          </p>
        </>
      )}
    </div>
  );
}
