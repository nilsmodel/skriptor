import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, ApiError, type Me, type PrivacyPolicy } from "../api";
import { useAuth } from "../auth";
import { DataExportCard, DeleteAccountCard } from "../components/AccountPrivacy";
import { formatDate } from "../format";
import { useI18n } from "../i18n";

// "Benachrichtigungen": the completion e-mail, only where the server can send it.
function NotificationCard({ policy }: { policy: PrivacyPolicy | null }) {
  const { me, setMe } = useAuth();
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!policy?.notifications_enabled || !me) return null;
  const on = me.notify_on_completion ?? true;

  async function toggle(next: boolean) {
    if (!me) return;
    setBusy(true);
    setError(null);
    try {
      const prefs = await api.updatePreferences({ notify_on_completion: next });
      setMe({ ...me, notify_on_completion: prefs.notify_on_completion });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>{t("account.notify_title")}</h2>
      {error && <div className="alert error">{error}</div>}
      <label className="check">
        <input type="checkbox" checked={on} disabled={busy} onChange={(e) => toggle(e.target.checked)} />
        <span>{t("account.notify_label")}</span>
      </label>
      <p className="hint" style={{ marginBottom: 0 }}>
        {policy.notifications_include_filename ? t("account.notify_hint_filename") : t("account.notify_hint")}
      </p>
    </div>
  );
}

// "Aufbewahrung meiner Daten": the periods that apply now, in plain words.
function RetentionSummary({ me, policy }: { me: Me | null; policy: PrivacyPolicy | null }) {
  const { t } = useI18n();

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
      ? t("retention.account_until", { date: formatDate(me.inactive_deletion_after) })
      : me?.role === "admin"
        ? t("retention.account_kept_admin")
        : t("retention.account_after", { days: days(r.inactive_account_days) });

  return (
    <div className="card">
      <h2>{t("account.retention_title")}</h2>
      {!r.active ? (
        <p className="muted" style={{ margin: 0 }}>
          {t("account.retention_inactive")}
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
            {t("account.retention_hint")}
          </p>
        </>
      )}
    </div>
  );
}

export default function Account() {
  const { me, setMe } = useAuth();
  const { t } = useI18n();
  // Back from the SSO re-authentication for the deletion (DELETE_RETURN_PATH).
  const [params] = useSearchParams();
  const deleteRequested = params.get("delete") === "1";
  const [setup, setSetup] = useState<{ secret: string; provisioning_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [policy, setPolicy] = useState<PrivacyPolicy | null>(null);
  const local = me?.auth_method === "local";

  useEffect(() => {
    api
      .privacyPolicy()
      .then(setPolicy)
      .catch(() => setPolicy(null));
  }, []);

  async function run(fn: () => Promise<void>) {
    setError(null);
    setMsg(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    }
  }

  return (
    <>
      <div className="card">
        <h2>{t("account.title")}</h2>
        <div className="kv">
          <span className="k">{t("account.email")}</span>
          <span>{me?.email}</span>
          <span className="k">{t("account.role")}</span>
          <span>{me?.role === "admin" ? t("account.role_admin") : t("account.role_user")}</span>
          <span className="k">{t("account.auth")}</span>
          <span>{me?.auth_method === "keycloak" ? t("account.auth_sso") : t("account.auth_local")}</span>
        </div>
        {local && (
          <p style={{ marginBottom: 0, marginTop: "1.1rem" }}>
            <Link to="/change-password">{t("account.change_password")}</Link>
          </p>
        )}
      </div>

      <div className="card">
        <h2>{t("account.twofa_title")}</h2>
        <p className="hint" style={{ marginTop: "-0.6rem" }}>
          {t("account.twofa_desc")}
        </p>
        {msg && <div className="alert success">{msg}</div>}
        {error && <div className="alert error">{error}</div>}

        {!local ? (
          <p className="muted">{t("account.twofa_sso")}</p>
        ) : me?.totp_enabled ? (
          <>
            <div className="alert success" style={{ marginBottom: "1rem" }}>
              {t("account.twofa_active")}
            </div>
            <div className="row">
              <input type="password" placeholder={t("account.twofa_password")} value={pw} onChange={(e) => setPw(e.target.value)} />
              <input placeholder={t("account.twofa_code")} value={code} onChange={(e) => setCode(e.target.value)} />
              <button
                className="danger"
                onClick={() =>
                  run(async () => {
                    const u = await api.totpDisable(pw, code);
                    setMe(u);
                    setPw("");
                    setCode("");
                    setMsg(t("account.twofa_disabled_msg"));
                  })
                }
              >
                {t("account.twofa_disable")}
              </button>
            </div>
          </>
        ) : setup ? (
          <>
            <p className="small">{t("account.twofa_setup_intro")}</p>
            <div className="alert info mono" style={{ wordBreak: "break-all" }}>{setup.secret}</div>
            <p className="hint" style={{ marginBottom: "0.85rem" }}>
              <a href={setup.provisioning_uri}>{t("account.twofa_open_app")}</a>
            </p>
            <div className="row">
              <input type="password" placeholder={t("account.twofa_password")} value={pw} onChange={(e) => setPw(e.target.value)} />
              <input placeholder={t("account.twofa_code")} value={code} onChange={(e) => setCode(e.target.value)} />
              <button
                onClick={() =>
                  run(async () => {
                    const u = await api.totpEnable(pw, code);
                    setMe(u);
                    setSetup(null);
                    setPw("");
                    setCode("");
                    setMsg(t("account.twofa_enabled_msg"));
                  })
                }
              >
                {t("account.twofa_activate")}
              </button>
            </div>
          </>
        ) : (
          <button onClick={() => run(async () => setSetup(await api.totpSetup()))}>
            {t("account.twofa_setup_button")}
          </button>
        )}
      </div>

      <NotificationCard policy={policy} />
      <RetentionSummary me={me} policy={policy} />
      <DataExportCard />
      <DeleteAccountCard openInitially={deleteRequested} />
    </>
  );
}
