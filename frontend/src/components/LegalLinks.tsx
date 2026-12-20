// Transparency links (decision D15): the operator's privacy notice and imprint
// (set in the admin area, initially PRIVACY_URL / IMPRINT_URL; only when configured)
// and the retention periods the app applies. Shown on the login page, the waiting
// page and in the footer. The app writes no legal text of its own.
import { Fragment } from "react";
import { Link } from "react-router-dom";
import { useBranding } from "../branding";
import { useI18n } from "../i18n";

// The server accepts only these (app/config.py, is_safe_link); checked again here
// because the value ends up in an href.
export function safeLink(url: string | undefined): string | null {
  const value = (url ?? "").trim();
  if (!value || /[\s\\]/.test(value)) return null;
  if (value.startsWith("/")) return value.startsWith("//") ? null : value;
  return /^https?:\/\/[^/]/i.test(value) ? value : null;
}

export function LegalLinks({ className, retention = true }: { className?: string; retention?: boolean }) {
  const { branding } = useBranding();
  const { t } = useI18n();
  const privacy = safeLink(branding.privacy_url);
  const imprint = safeLink(branding.imprint_url);

  const links = [
    privacy && (
      <a key="privacy" href={privacy} target="_blank" rel="noopener noreferrer">
        {t("legal.privacy")}
      </a>
    ),
    imprint && (
      <a key="imprint" href={imprint} target="_blank" rel="noopener noreferrer">
        {t("legal.imprint")}
      </a>
    ),
    retention && (
      <Link key="retention" to="/retention">
        {t("legal.retention")}
      </Link>
    ),
  ].filter(Boolean);
  if (!links.length) return null;

  return (
    <nav className={className ? `legal-links ${className}` : "legal-links"} aria-label={t("legal.label")}>
      {links.map((link, i) => (
        <Fragment key={i}>
          {i > 0 && <span aria-hidden="true"> · </span>}
          {link}
        </Fragment>
      ))}
    </nav>
  );
}
