import { useEffect, useRef, useState } from "react";
import { api, ApiError, errorMessage, reauthLoginUrl, type Me, type Message } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";
import { goTo, startDownload } from "../navigation";
import { rememberLoginNotice } from "../notices";

// Back on the account page with the deletion form open after the SSO re-login.
export const DELETE_RETURN_PATH = "/account?delete=1";

// The SSO sign-in counts as recent enough for the deletion (with a little slack,
// so the form does not expire between rendering and sending).
function reauthFresh(me: Me | null): boolean {
  if (!me?.reauth_until) return false;
  return new Date(me.reauth_until).getTime() - Date.now() > 30_000;
}

function useExport() {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);
  const [started, setStarted] = useState(false);

  async function run() {
    setBusy(true);
    setError(null);
    setStarted(false);
    try {
      const { url } = await api.exportMyData();
      startDownload(url);
      setStarted(true);
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, started, run };
}

// "Meine Daten": download everything the app stores about this account (ZIP).
export function DataExportCard() {
  const { t } = useI18n();
  const exp = useExport();
  return (
    <div className="card">
      <h2>{t("account.data_title")}</h2>
      <p className="hint" style={{ marginTop: "-0.6rem" }}>
        {t("account.data_desc")}
      </p>
      {exp.error && (
        <div className="alert error" role="alert" lang={exp.error.lang}>
          {exp.error.text}
        </div>
      )}
      {/* Mounted before the message appears, so screen readers announce it. */}
      <div role="status">{exp.started && <div className="alert success">{t("account.export_started")}</div>}</div>
      <button className="secondary" disabled={exp.busy} onClick={exp.run}>
        {exp.busy ? t("account.export_busy") : t("account.export_button")}
      </button>
    </div>
  );
}

// "Konto löschen": immediate and final, after the e-mail address and a
// re-authentication (password and 2FA code, or a fresh SSO sign-in).
export function DeleteAccountCard({ openInitially = false }: { openInitially?: boolean }) {
  const { me, config } = useAuth();
  const { t } = useI18n();
  const exp = useExport();
  const [open, setOpen] = useState(openInitially);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);
  // The server asked for a new SSO sign-in although the session looked fresh.
  const [reauthNeeded, setReauthNeeded] = useState(false);
  // Opening and closing the form replaces the button just pressed: move focus
  // to what took its place instead of dropping it to the page.
  const openRef = useRef<HTMLButtonElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const toggled = useRef(false);
  useEffect(() => {
    if (toggled.current) (open ? formRef : openRef).current?.focus();
  }, [open]);
  function show(next: boolean) {
    toggled.current = true;
    setOpen(next);
  }
  // The server asked for a new SSO sign-in: the e-mail field and the submit
  // button, which had focus, give way to that step. Focus goes to the form,
  // which names the step as its description.
  useEffect(() => {
    if (reauthNeeded) formRef.current?.focus();
  }, [reauthNeeded]);

  if (!me) return null;
  const sso = me.auth_method === "keycloak";
  const provider = config?.oidc_display_name || "Single Sign-On";
  const needsReauth = sso && (reauthNeeded || !reauthFresh(me));
  const emailOk = email.trim().toLowerCase() === me.email.trim().toLowerCase();
  const ready = emailOk && (sso ? !needsReauth : password.length > 0 && (!me.totp_enabled || code.trim() !== ""));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.deleteAccount(
        sso
          ? { email }
          : { email, password, ...(me?.totp_enabled ? { totp_code: code.trim() } : {}) },
      );
      // The session is gone already; leave the SPA (IdP logout, or the login page).
      const notice = res.status === "deleted" ? "account_deleted" : "account_deletion_pending";
      if (res.logout_url) {
        // The IdP's logout returns to the bare app URL: keep the notice for the login page.
        rememberLoginNotice(notice);
        goTo(res.logout_url);
      } else {
        goTo(`${import.meta.env.BASE_URL}login?notice=${notice}`);
      }
    } catch (err) {
      if (err instanceof ApiError && err.reason === "reauth-required") {
        setReauthNeeded(true);
      } else {
        setError(errorMessage(err, t("account.err_generic")));
      }
      setBusy(false);
    }
  }

  return (
    <div className="card danger-zone">
      <h2>{t("account.delete_title")}</h2>
      <p className="hint" style={{ marginTop: "-0.6rem" }}>
        {t("account.delete_desc")}
      </p>
      {!open ? (
        <button ref={openRef} className="danger" onClick={() => show(true)}>
          {t("account.delete_open")}
        </button>
      ) : (
        <form
          ref={formRef}
          tabIndex={-1}
          onSubmit={submit}
          aria-label={t("account.delete_title")}
          aria-describedby={needsReauth ? "delete-reauth-needed" : undefined}
        >
          <div className="alert info">
            <p style={{ margin: "0 0 0.6rem" }}>{t("account.delete_export_hint")}</p>
            <button type="button" className="secondary small" disabled={exp.busy} onClick={exp.run}>
              {exp.busy ? t("account.export_busy") : t("account.export_button")}
            </button>
            <span role="status">{exp.started && <span className="small"> {t("account.export_started")}</span>}</span>
            {exp.error && <span className="small" role="alert" lang={exp.error.lang}> {exp.error.text}</span>}
          </div>
          {sso && <p className="small">{t("account.delete_sso_note", { provider })}</p>}
          {error && (
            <div className="alert error" role="alert" lang={error.lang}>
              {error.text}
            </div>
          )}

          {needsReauth ? (
            <>
              {openInitially && (
                <div className="alert error">{t("account.delete_reauth_failed")}</div>
              )}
              <p id="delete-reauth-needed">{t("account.delete_reauth_needed", { provider })}</p>
              <div className="row">
                <button type="button" onClick={() => goTo(reauthLoginUrl(DELETE_RETURN_PATH))}>
                  {t("account.delete_reauth_button", { provider })}
                </button>
                <button type="button" className="secondary" onClick={() => show(false)}>
                  {t("common.cancel")}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className="field">
                <label htmlFor="delete-email">{t("account.delete_email_label", { email: me.email })}</label>
                <input
                  id="delete-email"
                  type="email"
                  autoComplete="off"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>
              {!sso && (
                <div className="row">
                  <div className="field">
                    <label htmlFor="delete-password">{t("account.delete_password")}</label>
                    <input
                      id="delete-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                  </div>
                  {me.totp_enabled && (
                    <div className="field">
                      <label htmlFor="delete-code">{t("account.delete_code")}</label>
                      <input
                        id="delete-code"
                        inputMode="numeric"
                        autoComplete="one-time-code"
                        value={code}
                        onChange={(e) => setCode(e.target.value)}
                      />
                    </div>
                  )}
                </div>
              )}
              <div className="row">
                <button type="submit" className="danger" disabled={!ready || busy}>
                  {busy ? t("account.delete_busy") : t("account.delete_confirm")}
                </button>
                <button type="button" className="secondary" onClick={() => show(false)}>
                  {t("common.cancel")}
                </button>
              </div>
            </>
          )}
        </form>
      )}
    </div>
  );
}
