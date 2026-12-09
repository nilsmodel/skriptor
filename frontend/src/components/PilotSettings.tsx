// Admin card "Pilotbetrieb": the runtime switch of pilot mode (stored with the
// retention settings; PILOT_MODE in .env is only its initial value).
import { useEffect, useState } from "react";
import { api, errorMessage, type AdminSettings, type Message } from "../api";
import { useI18n } from "../i18n";

// ``ssoEnabled`` false: pilot mode only gates SSO accounts, so it has no effect.
export default function PilotSettings({ ssoEnabled }: { ssoEnabled?: boolean }) {
  const { t } = useI18n();
  const [settings, setSettings] = useState<AdminSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        setSettings(await api.adminSettings());
      } catch (e) {
        setError(errorMessage(e, t("pilot.load_error")));
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function toggle(next: boolean) {
    setBusy(true);
    setError(null);
    setInfo(null);
    try {
      const saved = await api.savePilotMode(next);
      setSettings(saved);
      setInfo(t(saved.pilot_mode ? "pilot.saved_on" : "pilot.saved_off"));
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>{t("pilot.title")}</h2>
      <p className="hint">{t("pilot.intro")}</p>
      {ssoEnabled === false && <div className="alert info">{t("pilot.no_sso")}</div>}
      {error && (
        <div className="alert error" role="alert" lang={error.lang}>
          {error.text}
        </div>
      )}
      {/* Mounted before the message appears, so screen readers announce it. */}
      <div role="status">{info && <div className="alert success">{info}</div>}</div>
      {settings && (
        <>
          <label className="check">
            <input
              type="checkbox"
              checked={settings.pilot_mode}
              disabled={busy}
              aria-describedby="pilot-hint"
              onChange={(e) => toggle(e.target.checked)}
            />
            <span>{t("pilot.label")}</span>
          </label>
          <p className="hint" id="pilot-hint">
            {t("pilot.mail_hint")} {t("pilot.off_note")}
          </p>
          <p className="small muted" style={{ marginBottom: 0 }}>
            {t("pilot.env", { value: t(settings.pilot_mode_env ? "pilot.state_on" : "pilot.state_off") })}
          </p>
        </>
      )}
    </div>
  );
}
