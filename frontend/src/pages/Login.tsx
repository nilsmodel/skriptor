import { useEffect, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { api, API_BASE, ApiError, errorMessage, type Message } from "../api";
import { useAuth } from "../auth";
import { useBranding } from "../branding";
import { useTheme } from "../theme";
import { useI18n } from "../i18n";
import { Controls } from "../components/Controls";
import { LegalLinks } from "../components/LegalLinks";
import { goTo } from "../navigation";
import { clearLoginNotice, storedLoginNotice } from "../notices";

const NOTICES = ["account_deleted", "account_deletion_pending"];

// The page that sent the browser here (App.tsx, Protected), if it is one of ours.
function returnPath(state: unknown): string {
  const from = (state as { from?: unknown } | null)?.from;
  if (typeof from !== "string" || !from.startsWith("/") || from.startsWith("//")) return "/";
  return from.startsWith("/login") ? "/" : from;
}

export default function Login() {
  const { me, config, setMe, loading } = useAuth();
  const { branding, logoSrc } = useBranding();
  const { resolved } = useTheme();
  const { t } = useI18n();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const from = returnPath(useLocation().state);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [needTotp, setNeedTotp] = useState(false);
  // The server's refusals are German, also in the English interface (lang).
  const [error, setError] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);
  // After the account deleted itself (?notice=…, or kept across the identity
  // provider's logout); only known notices are shown.
  const [storedNotice] = useState(storedLoginNotice);
  useEffect(() => {
    if (storedNotice) clearLoginNotice();
  }, [storedNotice]);
  const notice = params.get("notice") ?? storedNotice;
  const noticeText = notice && NOTICES.includes(notice) ? t(`login.notices.${notice}`) : null;
  // The password form is hidden only when the server explicitly switches it off
  // (SSO-only operation); if /auth/config failed it stays (the API enforces anyway).
  // It appears once loading is done, so SSO-only pages never flash it.
  const localLoginAllowed = config?.local_login_enabled !== false;
  const localLogin = !loading && localLoginAllowed;

  useEffect(() => {
    if (!loading && me) nav(from, { replace: true });
  }, [me, loading, nav, from]);

  useEffect(() => {
    const e = params.get("error");
    if (!e) return;
    // t() answers an unknown key with the key itself: never show the URL's text.
    const key = `login.errors.${e}`;
    const text = t(key);
    setError({ text: text === key ? t("login.errors.generic") : text });
  }, [params, t]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const user = await api.login(email, password, totp || undefined);
      setMe(user);
      nav(user.must_change_password ? "/change-password" : from, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.reason === "totp-required") {
        setNeedTotp(true);
        setError({ text: t("login.errors.totp_required") });
      } else {
        setError(errorMessage(err, t("login.errors.unexpected")));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="center-page">
      <div className="login-card">
        <div className="login-controls">
          <Controls />
        </div>
        <div className="card">
          <div className="login-brand">
            <img className="brand-logo" src={logoSrc(resolved)} alt={branding.org_short} />
            <span className="t">{branding.name}</span>
          </div>
          <h1>{t("login.title")}</h1>
          <p className="sub">{t("login.subtitle")}</p>

          {noticeText && !error && <div className="alert success">{noticeText}</div>}
          {error && (
            <div className="alert error" role="alert" lang={error.lang}>
              {error.text}
            </div>
          )}

          {localLogin && (
            <form onSubmit={submit}>
              <div className="field">
                <label htmlFor="email">{t("login.email")}</label>
                <input
                  id="email"
                  type="email"
                  autoComplete="username"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="pw">{t("login.password")}</label>
                <input
                  id="pw"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </div>
              {needTotp && (
                <div className="field">
                  <label htmlFor="totp">{t("login.totp_label")}</label>
                  {/* Appears after the first submit: focus goes straight to it. */}
                  <input
                    id="totp"
                    autoFocus
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    value={totp}
                    onChange={(e) => setTotp(e.target.value)}
                    placeholder={t("login.totp_placeholder")}
                  />
                </div>
              )}
              <button className="btn-block" disabled={busy}>
                {busy ? t("login.submitting") : t("login.submit")}
              </button>
            </form>
          )}

          {config?.oidc_enabled && (
            <>
              {localLogin && <div className="divider">{t("login.or")}</div>}
              {/* One control (a button inside a link would be two tab stops). */}
              <button
                type="button"
                className={localLoginAllowed ? "secondary btn-block" : "btn-block"}
                onClick={() => goTo(`${API_BASE}/auth/oidc/login?return_to=${encodeURIComponent(from)}`)}
              >
                {t("login.sso_button", { provider: config.oidc_display_name })}
              </button>
            </>
          )}
        </div>
        <LegalLinks />
      </div>
    </div>
  );
}
