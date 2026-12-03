import { useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";

export default function Account() {
  const { me, setMe } = useAuth();
  const { t } = useI18n();
  const [setup, setSetup] = useState<{ secret: string; provisioning_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const local = me?.auth_method === "local";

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
    </>
  );
}
