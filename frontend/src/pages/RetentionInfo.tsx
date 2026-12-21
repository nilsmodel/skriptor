// Public page "/retention": the retention periods in plain words, reachable before
// the sign-in (decision D15). Data comes from the public GET /api/privacy/policy;
// legal information is the operator's privacy notice (admin area), linked below.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type PrivacyPolicy } from "../api";
import { useAuth } from "../auth";
import { useBranding } from "../branding";
import { useTheme } from "../theme";
import { useI18n } from "../i18n";
import { Controls } from "../components/Controls";
import { LegalLinks } from "../components/LegalLinks";
import { RetentionCard } from "../components/RetentionCard";
import { Spinner } from "../components/Spinner";

export default function RetentionInfo() {
  const { me } = useAuth();
  const { branding, logoSrc } = useBranding();
  const { resolved } = useTheme();
  const { t } = useI18n();
  const [policy, setPolicy] = useState<PrivacyPolicy | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    api
      .privacyPolicy()
      .then(setPolicy)
      .catch(() => setFailed(true));
  }, []);

  return (
    <div className="center-page">
      <div className="login-card wide">
        <div className="login-controls">
          <Controls />
        </div>
        <div className="card">
          <div className="login-brand">
            <img className="brand-logo" src={logoSrc(resolved)} alt={branding.org_short} />
            <span className="t">{branding.name}</span>
          </div>
          <h1>{t("retention_page.title")}</h1>
          <p className="sub">{t("retention_page.intro", { app: branding.name })}</p>
          {failed && (
            <div className="alert error" role="alert">
              {t("retention_page.load_error")}
            </div>
          )}
          {!policy && !failed && <Spinner />}
        </div>
        <RetentionCard me={me} policy={policy} title={t("retention_page.card_title")} />
        <p className="small">
          <Link className="touch-link" to={me ? "/" : "/login"}>
            {t(me ? "retention_page.back_app" : "retention_page.back_login")}
          </Link>
        </p>
        <LegalLinks className="page-legal" retention={false} />
      </div>
    </div>
  );
}
