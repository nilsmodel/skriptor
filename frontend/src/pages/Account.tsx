import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorMessage, type Message, type PrivacyPolicy } from "../api";
import { useAuth } from "../auth";
import { DataExportCard, DeleteAccountCard } from "../components/AccountPrivacy";
import { RetentionCard } from "../components/RetentionCard";
import { useI18n } from "../i18n";

// "Benachrichtigungen": the completion e-mail, only where the server can send it.
function NotificationCard({ policy }: { policy: PrivacyPolicy | null }) {
  const { me, setMe } = useAuth();
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);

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
      setError(errorMessage(e, t("account.err_generic")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>{t("account.notify_title")}</h2>
      {error && (
        <div className="alert error" role="alert" lang={error.lang}>
          {error.text}
        </div>
      )}
      <label className="check">
        <input
          type="checkbox"
          checked={on}
          disabled={busy}
          aria-describedby="notify-hint"
          onChange={(e) => toggle(e.target.checked)}
        />
        <span>{t("account.notify_label")}</span>
      </label>
      <p id="notify-hint" className="hint" style={{ marginBottom: 0 }}>
        {policy.notifications_include_filename ? t("account.notify_hint_filename") : t("account.notify_hint")}
      </p>
    </div>
  );
}

// Lines the button up with the inputs below their labels.
const buttonBesideFields = { alignSelf: "flex-end" } as const;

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
  const [error, setError] = useState<Message | null>(null);
  const [policy, setPolicy] = useState<PrivacyPolicy | null>(null);
  const twofaHeading = useRef<HTMLHeadingElement>(null);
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
    // Usually the button that started the step.
    const trigger = document.activeElement;
    try {
      await fn();
      // Each step replaces the button just pressed: keep focus in the card,
      // ahead of what comes next, instead of dropping it to the page. Focus is
      // still on that button, or already on the page if it is gone; anywhere
      // else, the user has moved on while the request ran and keeps it there.
      const active = document.activeElement;
      if (active === trigger || active === document.body) twofaHeading.current?.focus();
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    }
  }

  // Password and code to enable or disable 2FA, with visible labels (only one
  // of the two blocks renders at a time, so the ids stay unique). Plain divs as
  // in the upload form's .row: .field would add 1rem below the card's last row.
  const credentials = (
    <>
      <div>
        <label htmlFor="totp-pw">{t("account.twofa_password")}</label>
        <input
          id="totp-pw"
          type="password"
          autoComplete="current-password"
          value={pw}
          onChange={(e) => setPw(e.target.value)}
        />
      </div>
      <div>
        <label htmlFor="totp-code">{t("account.twofa_code")}</label>
        <input
          id="totp-code"
          inputMode="numeric"
          autoComplete="one-time-code"
          value={code}
          onChange={(e) => setCode(e.target.value)}
        />
      </div>
    </>
  );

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
            <Link className="touch-link" to="/change-password">{t("account.change_password")}</Link>
          </p>
        )}
      </div>

      <div className="card">
        <h2 ref={twofaHeading} tabIndex={-1}>
          {t("account.twofa_title")}
        </h2>
        <p className="hint" style={{ marginTop: "-0.6rem" }}>
          {t("account.twofa_desc")}
        </p>
        {/* Mounted before the message appears, so screen readers announce it. */}
        <div role="status">{msg && <div className="alert success">{msg}</div>}</div>
        {error && (
          <div className="alert error" role="alert" lang={error.lang}>
            {error.text}
          </div>
        )}

        {!local ? (
          <p className="muted">{t("account.twofa_sso")}</p>
        ) : me?.totp_enabled ? (
          <>
            <div className="alert success" style={{ marginBottom: "1rem" }}>
              {t("account.twofa_active")}
            </div>
            <div className="row">
              {credentials}
              <button
                className="danger"
                style={buttonBesideFields}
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
              <a className="touch-link" href={setup.provisioning_uri}>{t("account.twofa_open_app")}</a>
            </p>
            <div className="row">
              {credentials}
              <button
                style={buttonBesideFields}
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
      <RetentionCard me={me} policy={policy} />
      <DataExportCard />
      <DeleteAccountCard openInitially={deleteRequested} />
    </>
  );
}
