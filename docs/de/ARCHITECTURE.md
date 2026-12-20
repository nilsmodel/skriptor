[English](../ARCHITECTURE.md) · **Deutsch** · [Français](../fr/ARCHITECTURE.md)

# Architektur

**Skriptor** ist eine selbst-gehostete, mandantenfähige Weboberfläche für die
WhisperX-Transkription mit Sprecher-Erkennung. Dieses Dokument beschreibt den
Stack, den Datenfluss und das Datenmodell. Auth-Design und Sicherheitskontrollen:
siehe [SECURITY.md](SECURITY.md).

## Stack

| Schicht | Wahl | Begründung |
|---|---|---|
| API (BFF) | FastAPI (Python 3.13) | Async, DI-Auth-Guards, reifer OIDC/JWT-Support |
| Worker | Celery, Prefork `--concurrency=1` | GPU-compute-bound; Modell bleibt warm, 1:1 auf GPU |
| Frontend | React + Vite + TypeScript (SPA) | statischer Build, „dummer" Client im BFF-Muster |
| Datenbank | PostgreSQL 17 | JSONB für Job-Params, Alembic-Migrationen |
| Queue/Cache/Sessions | Redis 7 | Broker + opake Sessions + Rate-Limit + Cancel-Flags |
| Objektspeicher | MinIO (S3) | presigned Direct-Uploads; Lifecycle-Regeln als Sicherheitsnetz der Aufbewahrung |
| Wartung | `python -m app.maintenance` (API-Image) | Aufbewahrungsläufe, ausstehende Kontolöschungen, hängende Jobs, verwaiste Objekte, Löschjournal |
| Reverse-Proxy/TLS | Caddy 2 | automatisches HTTPS + Security-Header |
| IdP | Keycloak 26 | OIDC (Dev gebündelt / Prod extern) |

## Services & Datenfluss

```mermaid
graph TB
  Browser["Browser (React SPA)"]
  subgraph public["Netz: public (ausgehend; Host-Ports nur über Caddy)"]
    Caddy["Caddy 2 · TLS · Security-Header · Upload-Cap"]
  end
  subgraph data["Netz: data (internal:true, keine Host-Ports)"]
    API["FastAPI · BFF · Auth · Job-API"]
    Worker["Celery Worker (c=1) · Warm WhisperX"]
    Maint["Maintenance · Aufbewahrung"]
    PG[("PostgreSQL 17")]
    Redis[("Redis 7")]
    MinIO[("MinIO")]
    KC["Keycloak 26 (Dev)"]
  end
  Browser -->|"HTTPS: SPA + /api/*"| Caddy
  Browser -->|"Presigned PUT/GET"| Caddy
  Caddy --> API & KC & MinIO
  API --> Redis & PG & MinIO
  API -->|"OIDC (Code/JWKS)"| KC
  Worker -->|"consume"| Redis
  Worker -->|"Audio/Ergebnisse"| MinIO
  Worker -->|"Status/Progress"| PG
  Maint --> PG & Redis & MinIO
```

API und Worker hängen an beiden Netzen (ausgehender Zugang für Modell-Downloads, IdP, SMTP und die
optionale, standardmäßig abgeschaltete Update-Prüfung der API); Host-Ports veröffentlicht nur Caddy. Der Wartungsdienst (`maintenance`) hängt nur am Netz `data`.

**Aufbewahrung:** Der Wartungsdienst führt standardmäßig stündlich einen Lauf aus
(`app/privacy/retention.py`):
hängende Jobs beenden, ausstehende Kontolöschungen abschließen, die zeitbasierten Fristen anwenden
(nur im Modus `on`), Objekte ohne Konto oder Job entfernen und die Lifecycle-Regeln der Buckets
abgleichen. Ein Postgres-Advisory-Lock hält Läufe von Dienst und CLI auseinander. Details:
[OPERATIONS.md](OPERATIONS.md), „Wartungsdienst & Löschläufe“.

**Löschjournal:** Jede Löschung eines Kontos oder Auftrags landet als UUID in `erasure_journal`
(gleiche Transaktion). Der Wartungsdienst spiegelt die Einträge in eine Datei auf seinem Volume
`erasurejournal` (außerhalb von `pgdata`), der Backup-Dienst kopiert sie neben die Sicherungen. Nach
dem Einspielen eines Dumps löscht `python -m app.manage erasure-journal replay` erneut, was der Dump
zurückgebracht hat (`app/privacy/journal.py`; OPERATIONS.md, „Backups“). Welche Daten wo liegen und
wann sie gelöscht werden: [PRIVACY.md](PRIVACY.md).

**Transkriptions-Fluss:** Browser holt Presigned-PUT von der API → lädt die Datei direkt zu MinIO →
API validiert Größe (HEAD) und enqueued den Job → Worker lädt Audio, validiert (ffprobe),
transkribiert (warm), aligned, optional diarisiert, schreibt Artefakte nach MinIO, aktualisiert
Status in Postgres → Browser pollt `GET /api/jobs/{id}` und lädt Ergebnisse per Presigned-GET
(bzw. über die API im Storage-Proxy-Modus). Optional mailt der Worker dem Auftraggeber nach
Abschluss (SMTP, siehe unten).

## Pipeline (WhisperX)

1. **ASR** — `whisperx.load_model` (warm gecacht) + `transcribe(batch_size, language?)`
2. **Alignment** — `load_align_model` + `align` (Wort-Zeitstempel; unsichere Sprachen werden übersprungen)
3. **Diarization** (optional) — `whisperx.diarize.DiarizationPipeline` + `assign_word_speakers` (HF-Token)
4. **Writer** — `whisperx.utils.get_writer` → SRT/VTT/TXT/TSV/JSON → MinIO

Fortschritt/Cancel werden zwischen den Stufen gemeldet (Polling; kooperatives Cancel-Flag in Redis).

## Datenmodell (Kern)

- **users**: id, email (unique), email_verified, display_name (nur lokale Konten, z. B.
  „Administrator“; für SSO-Konten wird kein Anzeigename gespeichert), identity_provider
  (`local`/`keycloak`), external_issuer/subject
  (unique), app_role, password_hash (Argon2id, nur lokal), totp_* (totp_setup_at: Beginn einer
  noch nicht bestätigten 2FA-Einrichtung), must_change_password, disabled,
  last_login_at, last_activity_at (letzte Anmeldung, lokal oder SSO), deletion_requested_at
  (Konto wird gelöscht: keine Anmeldung, nicht wieder aktivierbar) und deletion_requested_by
  (`admin`/`self`/`retention`/`restore`), notify_on_completion,
  approval_status (`pending`/`approved`/`rejected`, Pilotmodus: `app/auth/approval.py`; ein
  wartendes Konto sieht nur `/auth/me` und die Warteseite der SPA).
- **jobs**: id, user_id, original_filename (geht mit den Transkripten), status, params (JSONB),
  input_key (ein Upload gehört zu genau einem Auftrag), output_keys, progress, stage,
  detected_language, error, idempotency_key (unique je user), Zeitstempel, media_purged_at,
  artifacts_purged_at.
- **transcript_artifacts**: job_id, kind, object_key, bytes.
- **audit_events**: ts, actor_user_id, event_type, source_ip, user_agent, correlation_id, detail
  (E-Mail-Adressen nur als Referenz `email_ref`, `app/security/pseudonym.py`).
- **runtime_settings**: genau eine Zeile mit den zur Laufzeit änderbaren Einstellungen
  (Aufbewahrungsfristen und -modus, Markierung „Vorschau ausstehend“, Pilotmodus, die Links zu
  Datenschutzhinweisen und Impressum des Betreibers); Regeln in `app/privacy/policy.py`, Zugriff
  über `app/runtime_settings.py`.
- **retention_runs**: Verlauf der Aufbewahrungsläufe (nur Zahlen, keine personenbezogenen Daten);
  Admin-Oberfläche und -API dazu: `app/admin/retention_routes.py`,
  `frontend/src/components/RetentionSettings.tsx`. Die wirksamen Fristen liefert öffentlich
  `GET /api/privacy/policy` (`app/privacy/routes.py`); Aufträge und `GET /api/auth/me` tragen die
  daraus berechneten Löschdaten.
- **erasure_journal**: gelöschte Konten (`user`) und Aufträge (`job`) als UUID mit Zeitpunkt und
  `mirrored_at` (in die Journaldatei geschrieben); eindeutig je Art und UUID. Gehört nicht zum
  Audit-Protokoll; Einträge verfallen nach dem Backup-Fenster plus 7 Tage.

Betroffenenrechte: Datenexport (`app/privacy/export.py`, ZIP beim Senden erzeugt) und
Selbstlöschung (`app/privacy/account_routes.py`, `/api/account`; Admin-Export in
`app/admin/routes.py`); die Löschung selbst übernimmt `app/privacy/erasure.py`.

## Auth-Design

Siehe [SECURITY.md](SECURITY.md). Kern: FastAPI ist der einzige (confidential) OIDC-Client; der
Browser hält ein opakes Session-Cookie und ein CSRF-Cookie. OIDC-Access- und Refresh-Tokens bleiben
serverseitig; das ID-Token erreicht den Browser nur beim Logout als `id_token_hint`. Lokale Konten
(Argon2id) und Keycloak-Konten teilen sich denselben Session-/RBAC-Mechanismus.

## Frontend, Branding & i18n

- Die SPA (React + Vite) ist ein statischer Build; sie holt zum Start ihre Auth-Konfiguration
  (`GET /api/auth/config`) und die White-Label-Marke (`GET /api/branding`).
- **Branding** ist env-getrieben (`BRAND_*`) und wird serverseitig über `/api/branding`
  ausgeliefert (Name, Organisation, Logos, Akzentfarben, `default_locale`, dazu die Links
  `privacy_url`/`imprint_url` aus den Laufzeit-Einstellungen, die Admins in der Administration
  setzen; anfangs und solange `LEGAL_LINKS_LOCKED=true` gilt aus `PRIVACY_URL`/`IMPRINT_URL`, die
  auch einspringen, wenn die Datenbank nicht lesbar ist). Rebranding ohne Backend-Neubau;
  Logo-Assets liegen in `frontend/public/`. Nach einer Änderung der Links lässt die Admin-Karte die
  SPA das Branding neu holen. → `app/meta.py`, `frontend/src/branding.tsx`
- **Transparenz**: Anmeldeseite, Warteseite und Fußzeile verlinken Datenschutzhinweise und
  Impressum des Betreibers (falls gesetzt) und die öffentliche Seite `/retention` mit den
  eingestellten Fristen (`GET /api/privacy/policy`, ohne Anmeldung).
  → `frontend/src/components/LegalLinks.tsx`, `components/LegalLinksSettings.tsx` (Admin-Karte),
  `pages/RetentionInfo.tsx`, `components/RetentionCard.tsx`
- **Dark-Mode**: umschaltbar (Hell / Dunkel / Automatisch) mit Persistenz in `localStorage`;
  „Automatisch" folgt `prefers-color-scheme`. Eigene Akzentfarbe je Theme und ein separates
  Dark-Logo-Asset. → `frontend/src/theme.tsx`, `components/Controls.tsx`
- **i18n**: Dreisprachig (Deutsch/Englisch/Französisch) mit Sprachumschalter; alle UI-Texte liegen
  in YAML-Sprachdateien (`frontend/src/i18n/{de,en,fr}.yaml`), beim Build von einem kleinen
  YAML-Loader in `frontend/vite.config.ts` (js-yaml) in reine Objekte übersetzt. Die
  gewählte Sprache wird im Browser gespeichert; sonst gilt die Browsersprache, wenn die Oberfläche
  sie anbietet, sonst `DEFAULT_LOCALE`. → `frontend/src/i18n/`

## Benachrichtigungen (optional)

Sind `SMTP_HOST` + `SMTP_FROM` gesetzt (`notifications_enabled`), mailt der Worker dem Auftraggeber,
sobald eine Transkription fertig ist, die länger als `NOTIFY_MIN_SECONDS` lief. Der Versand ist
best-effort (ein Fehler wird geloggt, beeinflusst aber nie das Job-Ergebnis). → `app/notifications.py`

## Ein Stack, zwei Compute-Profile

CPU (Apple Silicon, `int8`) und GPU (DGX Spark, CUDA `float16`) über Compose-Profile `cpu`/`gpu`.
Der GPU-Worker nutzt ein eigenes Image (`Dockerfile.gpu`, NGC-CUDA-13 + CTranslate-Source-Build),
siehe [GPU.md](GPU.md).
