// Footer of the signed-in pages: product, operator, tagline, and the transparency
// links (privacy notice, imprint, retention periods; decision D15).
import { useBranding } from "../branding";
import { useI18n } from "../i18n";
import { LegalLinks } from "./LegalLinks";

export function Footer() {
  const { branding } = useBranding();
  const { t } = useI18n();
  const parts = [branding.name, branding.org, t("footer.tagline")].filter(Boolean);
  return (
    <footer className="footer">
      <div>{parts.join(" · ")}</div>
      <LegalLinks />
    </footer>
  );
}
