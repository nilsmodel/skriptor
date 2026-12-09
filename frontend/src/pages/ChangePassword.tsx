import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";

export default function ChangePassword() {
  const { me, setMe } = useAuth();
  const { t } = useI18n();
  const nav = useNavigate();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  // Each submit shows its error as a new alert, so the same message is announced again.
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setAttempt((n) => n + 1);
    setError(null);
    if (next !== confirm) {
      setError(t("changepw.mismatch"));
      return;
    }
    setBusy(true);
    try {
      const updated = await api.changePassword(current, next);
      setMe(updated);
      nav("/", { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(Array.isArray(err.detail) ? err.detail.join(" ") : err.message);
      } else setError(t("changepw.unexpected"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="center-page">
      <div className="login-card">
        <div className="card">
          <h1>{t("changepw.title")}</h1>
          <p className="sub">
            {me?.must_change_password ? t("changepw.subtitle_forced") : t("changepw.subtitle")}
          </p>
          {error && (
            <div key={attempt} className="alert error" role="alert">
              {error}
            </div>
          )}
          <form onSubmit={submit}>
            <div className="field">
              <label htmlFor="cpw-current">{t("changepw.current")}</label>
              <input
                id="cpw-current"
                type="password"
                autoComplete="current-password"
                value={current}
                onChange={(e) => setCurrent(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="cpw-new">{t("changepw.new")}</label>
              <input
                id="cpw-new"
                type="password"
                autoComplete="new-password"
                aria-describedby="cpw-new-hint"
                value={next}
                onChange={(e) => setNext(e.target.value)}
                required
              />
              <div className="hint" id="cpw-new-hint">{t("changepw.new_hint")}</div>
            </div>
            <div className="field">
              <label htmlFor="cpw-confirm">{t("changepw.confirm")}</label>
              <input
                id="cpw-confirm"
                type="password"
                autoComplete="new-password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                required
              />
            </div>
            <button className="btn-block" disabled={busy}>
              {busy ? t("changepw.submitting") : t("changepw.submit")}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
