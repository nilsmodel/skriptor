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
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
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
          {error && <div className="alert error">{error}</div>}
          <form onSubmit={submit}>
            <div className="field">
              <label>{t("changepw.current")}</label>
              <input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
            </div>
            <div className="field">
              <label>{t("changepw.new")}</label>
              <input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} required />
              <div className="hint">{t("changepw.new_hint")}</div>
            </div>
            <div className="field">
              <label>{t("changepw.confirm")}</label>
              <input type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required />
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
