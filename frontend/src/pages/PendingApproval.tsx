// Pilot mode: what a signed-in account sees until an admin approves it. The API
// answers every other call with 403 pending_approval, so this page needs only
// /auth/me (status), /auth/logout and the public branding (support address).
import { useState } from "react";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { useBranding } from "../branding";
import { useTheme } from "../theme";
import { useI18n } from "../i18n";
import { Controls } from "../components/Controls";
import { LegalLinks } from "../components/LegalLinks";

export default function PendingApproval() {
  const { me, setMe, logout } = useAuth();
  const { branding, logoSrc } = useBranding();
  const { resolved } = useTheme();
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  async function check() {
    setBusy(true);
    setNote(null);
    try {
      const next = await api.me();
      if (next.approval_status === "pending") {
        setNote(t("pending.still_pending"));
        setBusy(false);
      }
      // Approved: the app replaces this page.
      setMe(next);
    } catch (e) {
      setBusy(false);
      if (e instanceof ApiError && e.status === 401) setMe(null);
      else setNote(t("account.err_generic"));
    }
  }

  const support = branding.support_email;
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
          <h1>{t("pending.title")}</h1>
          <p className="sub">{t("pending.text", { email: me?.email ?? "", app: branding.name })}</p>
          <p className="small">
            {support ? (
              <>
                {t("pending.support")} <a href={`mailto:${support}`}>{support}</a>
              </>
            ) : (
              t("pending.no_support")
            )}
          </p>
          {note && (
            <div className="alert info" role="status">
              {note}
            </div>
          )}
          <div className="stack">
            <button className="btn-block" onClick={check} disabled={busy}>
              {busy ? t("pending.checking") : t("pending.check")}
            </button>
            <button className="secondary btn-block" onClick={logout}>
              {t("nav.logout")}
            </button>
          </div>
        </div>
        <LegalLinks />
      </div>
    </div>
  );
}
