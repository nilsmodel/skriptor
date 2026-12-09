import { useI18n } from "../i18n";

// The CSS spinner alone is an empty span: screen readers found an empty page or
// card and no cue that it was loading (WCAG 1.1.1, 4.1.3). It is a status that
// says "Loading …".
export function Spinner() {
  const { t } = useI18n();
  return (
    <span className="spinner" role="status">
      <span className="sr-only">{t("common.loading")}</span>
    </span>
  );
}
