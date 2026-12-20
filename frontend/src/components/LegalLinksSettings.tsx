// Admin card "Rechtliche Links": the links to the operator's privacy notice and
// imprint (decision D15), stored in the runtime settings. PRIVACY_URL / IMPRINT_URL
// in .env are only their initial values, unless LEGAL_LINKS_LOCKED=true keeps them
// binding (then the card only shows them).
import { useEffect, useState } from "react";
import { api, errorMessage, type AdminSettings, type LegalLinksUpdate, type Message } from "../api";
import { refreshBranding } from "../branding";
import { useI18n } from "../i18n";
import { safeLink } from "./LegalLinks";

type Field = keyof LegalLinksUpdate;
const FIELDS: Field[] = ["privacy_url", "imprint_url"];
// The server's limit (app/config.py, LEGAL_LINK_MAX_LENGTH).
const MAX_LENGTH = 2048;
// The two forms a link may take, as examples (the same in every language).
const PLACEHOLDER = { url: "https://…", path: "/datenschutz.html" };

// Empty means no link; anything else must have the form the server accepts
// (safeLink, the same check the footer applies before rendering).
function problem(value: string): "too_long" | "invalid" | null {
  const v = value.trim();
  if (!v) return null;
  if (v.length > MAX_LENGTH) return "too_long";
  return safeLink(v) ? null : "invalid";
}

const stored = (s: AdminSettings): LegalLinksUpdate => ({ privacy_url: s.privacy_url, imprint_url: s.imprint_url });

export default function LegalLinksSettings() {
  const { t } = useI18n();
  const [settings, setSettings] = useState<AdminSettings | null>(null);
  const [draft, setDraft] = useState<LegalLinksUpdate>({ privacy_url: "", imprint_url: "" });
  // Field errors show after a save attempt (not while the first characters are
  // typed), and then follow the input.
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Message | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const s = await api.adminSettings();
        setSettings(s);
        setDraft(stored(s));
      } catch (e) {
        setError(errorMessage(e, t("legal_links.load_error")));
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const problems = FIELDS.flatMap((f) => {
    const p = problem(draft[f]);
    return p ? [{ field: f, code: p }] : [];
  });
  const locked = settings?.legal_links_locked ?? false;

  async function save() {
    setError(null);
    setInfo(null);
    if (problems.length) {
      setChecked(true);
      document.getElementById(`legal-${problems[0].field}`)?.focus();
      return;
    }
    setBusy(true);
    try {
      const saved = await api.saveLegalLinks({
        privacy_url: draft.privacy_url.trim(),
        imprint_url: draft.imprint_url.trim(),
      });
      setSettings(saved);
      setDraft(stored(saved));
      setChecked(false);
      setInfo(t("legal_links.saved"));
      // The footer (and the login page after sign-out) link the new targets.
      refreshBranding();
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    } finally {
      setBusy(false);
    }
  }

  const shown = checked ? problems : [];
  return (
    <div className="card">
      <h2>{t("legal_links.title")}</h2>
      <p className="hint">{t("legal_links.intro")}</p>
      {locked && <div className="alert info">{t("legal_links.locked")}</div>}
      {error && (
        <div className="alert error" role="alert" lang={error.lang}>
          {error.text}
        </div>
      )}
      {/* Mounted before the message appears, so screen readers announce it. */}
      <div role="status">{info && <div className="alert success">{info}</div>}</div>
      {settings && (
        <form
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <fieldset className="plain" disabled={locked || busy}>
            <legend className="sr-only">{t("legal_links.title")}</legend>
            <p className="hint" id="legal-format">
              {t("legal_links.format_hint")}
            </p>
            {FIELDS.map((f) => {
              const env = f === "privacy_url" ? settings.privacy_url_env : settings.imprint_url_env;
              // Locked, the fields show the .env values themselves (see the notice above).
              const envHint = locked ? null : `legal-${f}-env`;
              return (
                <div className="field" key={f}>
                  <label htmlFor={`legal-${f}`}>{t(`legal_links.${f}`)}</label>
                  {/* Paths on this host are allowed too, so no type="url". */}
                  <input
                    id={`legal-${f}`}
                    type="text"
                    inputMode="url"
                    autoComplete="off"
                    spellCheck={false}
                    placeholder={t("legal_links.placeholder", PLACEHOLDER)}
                    value={draft[f]}
                    aria-invalid={shown.some((p) => p.field === f)}
                    aria-describedby={envHint ? `legal-format ${envHint}` : "legal-format"}
                    onChange={(e) => setDraft({ ...draft, [f]: e.target.value })}
                  />
                  {envHint && (
                    <div className="hint" id={envHint}>
                      {t(`legal_links.env_${f}`, { value: env || t("legal_links.env_empty") })}
                    </div>
                  )}
                </div>
              );
            })}
            {shown.length > 0 && (
              <div className="alert error" role="alert">
                {shown.map((p) => (
                  <div key={p.field}>{t(`legal_links.error_${p.code}`, { field: t(`legal_links.${p.field}`) })}</div>
                ))}
              </div>
            )}
            {!locked && <button type="submit">{t("legal_links.save")}</button>}
          </fieldset>
        </form>
      )}
    </div>
  );
}
