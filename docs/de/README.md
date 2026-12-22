[English](../../README.md) · **Deutsch** · [Français](../fr/README.md)

# Skriptor

**Selbst gehostete, mandantenfähige WhisperX-Transkription und Sprechererkennung — eine sichere Web-App mit lokalen Konten und Keycloak-SSO.**

Skriptor macht über eine aufgeräumte Weboberfläche aus Audio und Video genaue Transkripte auf
Wortebene mit Sprecherbezeichnungen (SRT · VTT · TXT · TSV · JSON). Es verpackt die
[WhisperX](https://github.com/m-bain/whisperX)-Pipeline (faster-whisper + Alignment +
Diarization mit [pyannote](https://github.com/pyannote/pyannote-audio)) in ein gehärtetes
FastAPI-Backend-for-Frontend, eine React-Single-Page-App und einen Docker-Compose-Stack, den du auf
eigener Hardware betreiben kannst.

Läuft zur Entwicklung lokal auf macOS (Apple Silicon, CPU) und in Produktion auf einer
**NVIDIA DGX Spark** (GB10 Grace-Blackwell) oder jedem anderen Host mit CUDA-GPU — derselbe
Compose-Stack, umgeschaltet über ein Profil.

[![CI](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml/badge.svg)](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](../../LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![React 18](https://img.shields.io/badge/react-18-61dafb)
[![NVIDIA Blackwell / DGX Spark ready](https://img.shields.io/badge/NVIDIA-Blackwell%20%2F%20DGX%20Spark%20ready-76B900?logo=nvidia&logoColor=white)](GPU.md)

---

## Was ist Skriptor?

Skriptor ist ein **selbst gehosteter Transkriptionsdienst** für Teams. Nutzer laden Aufnahmen im
Browser hoch; ein GPU- oder CPU-Worker transkribiert sie mit WhisperX, ordnet die Wörter
Zeitstempeln zu, erkennt auf Wunsch, wer wann gesprochen hat, und legt die Ergebnisse zum Download
ab. Skriptor ist für den Betrieb in deiner eigenen Infrastruktur gedacht, damit sensible
Audiodaten nie deine Kontrolle verlassen.

Die wichtigsten Eigenschaften:

- **Mandantenfähig mit Mandantentrennung** — jeder Nutzer sieht nur die eigenen Aufträge; Admins
  sehen alles und verwalten die Nutzer.
- **Zwei Authentifizierungsarten nebeneinander** — lokale Argon2id-Konten **und** Single Sign-on
  über Keycloak (OIDC), mit einem gemeinsamen serverseitigen Session- und RBAC-Modell
  (Backend-for-Frontend-/BFF-Muster; der Browser hält ein opakes Session-Cookie und ein
  CSRF-Cookie, OIDC-Access- und Refresh-Tokens bleiben serverseitig).
- **Sicherheit zuerst** — CSRF-Schutz, Rate-Limiting, Kontosperre, optionale TOTP-2FA, strikte
  Security-Header, Netzsegmentierung, Docker-Secrets, App-Container ohne Root und
  `cap_drop: ALL` plus ein schreibgeschütztes Root-Dateisystem für jeden Dienst außer Keycloak.
  Siehe [SECURITY.md](SECURITY.md).
- **Ein Stack, zwei Compute-Profile** — dasselbe Compose-Projekt betreibt einen CPU-Worker für die
  Entwicklung und einen CUDA-Worker für die DGX Spark.
- **Datenschutzfreundliche Voreinstellungen** — einstellbare Aufbewahrungsfristen mit einer
  Vorschau dessen, was ein Lauf löschen würde, Originalaufnahmen, die mit dem Ende ihres Auftrags
  gelöscht werden, Datenexport und Kontolöschung in Selbstbedienung und ein Datenschutz-Leitfaden
  für Betreiber. Siehe [Datenschutz](#datenschutz) unten.

## Funktionen

- 🎙️ **Transkription** mit WhisperX (faster-whisper) und wortgenauem **Alignment**.
- 👥 **Sprechererkennung** (Diarization) mit pyannote (erfordert ein HuggingFace-Token).
- 🎬 **Breite Formatunterstützung**: Audio (mp3, wav, m4a, flac, ogg, opus, …) und Video (mp4,
  mov, mkv, webm, …) — die Tonspur extrahiert ffmpeg.
- 📤 **Direkt-Uploads großer Dateien** (presigned, bis 5 GB) unmittelbar in den Objektspeicher; ein
  Proxy-Modus leitet Uploads über die API, für Deployments unter einer einzigen Origin.
- 📄 **Ausgabeformate**: SRT, VTT, TXT, TSV, JSON.
- 🔐 **Zwei Anmeldewege**: lokale Argon2id-Konten **und** Keycloak-OIDC (PKCE, confidential
  Client, opake Server-Sessions).
- 🛡️ **RBAC** (user/admin), CSRF-Schutz, Rate-Limiting je IP-Adresse, Sperre je Konto, optionale
  **TOTP-2FA** und ein strukturiertes Audit-Protokoll.
- 👤 **Mandantenfähig** mit Mandantentrennung und Nutzerverwaltung für Admins.
- 🚦 **Optionaler Pilotmodus**: Neue SSO-Konten warten auf die Freigabe durch einen Admin und sehen
  bis dahin nur eine Warteseite; Admins geben sie in der Nutzerverwaltung frei oder lehnen sie ab
  (Freigabe auch mit `make approve`). `OIDC_REQUIRED_ROLES` lässt optional nur SSO-Konten mit
  einer bestimmten Rolle zu.
- 🌗 **Darstellung Hell / Dunkel / Automatisch** umschaltbar (Wahl wird gespeichert) und
  **dreisprachige Oberfläche** (Deutsch/Englisch/Französisch) mit Sprachumschalter; alle UI-Texte
  liegen in YAML-Sprachdateien.
- 🎨 **White-Label-Branding** über `BRAND_*`-Umgebungsvariablen (Name, Organisation, Logos,
  Akzentfarben), an die SPA ausgeliefert unter `/api/branding` — Rebranding ohne Neukompilieren.
- ✉️ **Optionale E-Mail-Benachrichtigungen** — der Worker mailt dem Auftraggeber, wenn eine
  längere Transkription fertig ist (eingerichtet über `SMTP_*`): standardmäßig nur Status und
  Link, nur an verifizierte Adressen, für jeden Nutzer abschaltbar.
- 🖥️ **Bereit für NVIDIA DGX Spark / Blackwell** — ein eigenes CUDA-Worker-Image
  (`Dockerfile.gpu`, CTranslate2 aus dem Quellcode als Hopper-PTX (`9.0+PTX`) gebaut und per JIT
  vorwärts auf Blackwell `sm_121` kompiliert); siehe [GPU.md](GPU.md).
- 🐳 **Docker Compose** mit CPU-/GPU-Profilen, automatischem TLS (Caddy), Netzsegmentierung und
  Docker-Secrets.

Architektur, Auth-Design und Sicherheitskontrollen sind in [ARCHITECTURE.md](ARCHITECTURE.md) und
[SECURITY.md](SECURITY.md) beschrieben.

> **Sprachen:** Die README und die ausführlichen Anleitungen unter [`docs/`](../) (Architektur,
> Sicherheit, Betrieb, Runbooks, Datenschutz, GPU) sind auf Englisch verfasst, mit deutschen
> Fassungen in [`docs/de/`](./) und französischen in [`docs/fr/`](../fr/) (Umschalter oben auf
> jeder Seite). [CONTRIBUTING.md](../../CONTRIBUTING.md) und [CHANGELOG.md](../../CHANGELOG.md)
> gibt es nur auf Englisch.

## Screenshots

| Dashboard — Upload & Auftragsliste | Auftragsdetails — Transkript mit Sprecherbezeichnungen |
|---|---|
| ![Skriptor-Dashboard](../img/dashboard.png) | ![Skriptor-Auftragsdetails mit Transkript](../img/job-detail.png) |

| Admin — Nutzerverwaltung | Dashboard (dunkle Darstellung) |
|---|---|
| ![Skriptor-Nutzerverwaltung für Admins](../img/admin.png) | ![Skriptor-Dashboard, dunkle Darstellung](../img/dashboard-dark.png) |

| Anmeldung (hell · Deutsch) | Anmeldung (dunkel · Französisch) |
|---|---|
| ![Skriptor-Anmeldung, helle Darstellung](../img/login.png) | ![Skriptor-Anmeldung, dunkle Darstellung](../img/login-dark.png) |

Die Oberfläche ist dreisprachig (Deutsch/Englisch/Französisch) mit einem Umschalter für die
Darstellung (Hell/Dunkel/Automatisch) und White-Label-Branding — das neutrale Platzhalter-Logo
oben wird über `BRAND_*` ersetzt.

Die SPA liegt in `frontend/` (Seiten: Login, Dashboard, JobDetail, Account, Admin, ChangePassword)
und kommt ab Werk mit neutralem Branding.

## Schnellstart (lokal, macOS / CPU)

Voraussetzung: **Docker Desktop**.

```bash
make secrets       # starke lokale Secrets in ./secrets/ erzeugen (läuft auch bei `make up`)
make up            # .env aus .env.example anlegen, Stack bauen & starten
make trust-ca      # (macOS, einmalig) Caddys Dev-Root-CA vertrauen, damit *.localhost keine TLS-Warnung zeigt
```

Danach **https://app.localhost** im Browser öffnen.

- **Lokaler Admin**: E-Mail `admin@example.com` (aus `.env`), Passwort in
  `secrets/bootstrap_admin_password` (bei der ersten Anmeldung musst du es ändern).
- **SSO ausprobieren**: auf „Mit Keycloak SSO anmelden“ klicken → Dev-Nutzer `sso-admin`
  (Skriptor-Admin) oder `sso-user`, Passwort in `secrets/keycloak_demo_password` (von
  `make secrets` erzeugt, beim ersten Start von Keycloak importiert; ältere Dev-Volumes behalten
  ihre bisherigen Passwörter bis `make clean`).

> `*.localhost` (app/auth/s3) löst in allen gängigen Browsern automatisch auf `127.0.0.1` auf.
> Ohne `make trust-ca` siehst du Zertifikatswarnungen wegen Caddys Dev-CA.

Nützliche Befehle:

```bash
make logs S=worker                    # Logs eines Dienstes verfolgen
make ps                               # Status der Dienste
make create-admin EMAIL=you@example.com   # weiteren lokalen Admin anlegen
make down                             # stoppen (Daten bleiben erhalten)
make clean                            # stoppen + Volumes löschen (DATENVERLUST)
```

### Sprechererkennung aktivieren

Die Diarization braucht ein pyannote-Modell von HuggingFace:

1. Ein HuggingFace-Konto anlegen und einmalig die Modellbedingungen akzeptieren
   (`pyannote/speaker-diarization-*` und das zugehörige Segmentierungsmodell).
2. Ein Token mit Leserecht erstellen und den Workern auf einem von zwei Wegen übergeben:
   - In `.env` (`HF_TOKEN=hf_…`), danach `docker compose up -d` ausführen (erstellt die API neu,
     die damit die Checkbox freischaltet, und den Worker, der das Token nutzt). Das Token erreicht
     die Worker als Umgebungsvariable (sichtbar über `docker inspect`); `.env` privat halten
     (`chmod 600 .env`).
   - Als Docker-Secret: `HF_TOKEN` in `.env` leer lassen, das Token in `secrets/hf_token`
     schreiben (`printf '%s' 'hf_…' > secrets/hf_token`, die Datei hat `make secrets` angelegt),
     `DIARIZATION_ENABLED=true` in `.env` setzen und
     `docker compose up -d --force-recreate api worker` ausführen (Profil `gpu`:
     `api worker-gpu`).

   In beiden Fällen erhält die API nie das Token, nur den Schalter `DIARIZATION_ENABLED`.
3. In der Oberfläche wird die Checkbox „Sprechererkennung“ aktiv (mit optionaler Mindest- und
   Höchstzahl an Sprechern).

## Architektur

FastAPI ist der einzige (confidential) OIDC-Client; der Browser hält nur ein opakes Session-Cookie
(plus ein CSRF-Cookie). Uploads gehen über presigned URLs direkt in den Objektspeicher (im
Proxy-Modus über die API); ein warmer Celery-Worker führt die WhisperX-Pipeline aus. API und Worker
hängen an beiden Netzen (ausgehender Zugang für Modell-Downloads, IdP und SMTP); Host-Ports
veröffentlicht nur Caddy.

```mermaid
graph TB
  Browser["Browser (React SPA)"]
  subgraph public["Netz: public (ausgehend; Host-Ports nur über Caddy)"]
    Caddy["Caddy 2 · TLS · Security-Header · Upload-Cap"]
  end
  subgraph data["Netz: data (internal:true, keine Host-Ports)"]
    API["FastAPI · BFF · Auth · Job-API"]
    Worker["Celery Worker (c=1) · Warm WhisperX"]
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
```

Ausführliche Beschreibung, Datenmodell und Pipeline-Stufen: [ARCHITECTURE.md](ARCHITECTURE.md).

## Konfiguration

Die Konfiguration liegt in `.env` (Kopie von `.env.example`). Secrets erzeugt `make secrets` in
`./secrets/`; sie werden als Docker-Secrets eingebunden. Die optionalen `HF_TOKEN` und
`SMTP_PASSWORD` kommen entweder in `.env` (privat halten, `chmod 600 .env`) oder in
`secrets/hf_token` und `secrets/smtp_password` (leer angelegt). Ein nicht leerer Wert in `.env`
hat Vorrang; ein leerer gilt als nicht gesetzt, dann gilt die Secret-Datei. Das Token erreicht nur
die Worker, das SMTP-Passwort die Worker und die API (Freigabe-Mails im Pilotmodus). In die Images
wird nichts Vertrauliches eingebaut.

### Branding (White-Label)

Skriptor ist White-Label. Das Branding ist env-getrieben und wird der SPA unter
**`/api/branding`** bereitgestellt:

| Variable | Zweck | Standard |
|---|---|---|
| `BRAND_NAME` | Produktname | `Skriptor` |
| `BRAND_ORG` / `BRAND_ORG_SHORT` | Betreibende Organisation (optional) | _(leer)_ / `Skriptor` |
| `BRAND_ORG_URL` | Link zur Organisation | _(leer)_ |
| `BRAND_LOGO_LIGHT` / `BRAND_LOGO_DARK` | Logo-Dateien in `frontend/public/` | `logo.svg` / `logo-dark.svg` |
| `BRAND_PRIMARY` / `BRAND_PRIMARY_DARK` | Akzentfarben (helle / dunkle Darstellung) | `#2563eb` / `#5b7cfa` |
| `BRAND_SUPPORT_EMAIL` | Support-Kontakt | _(leer)_ |
| `DEFAULT_LOCALE` | Sprache der Oberfläche für Besucher, die keine eigene Sprache mitbringen (`de` \| `en` \| `fr`; Groß-/Kleinschreibung und Region zählen nicht, jeder andere Wert bedeutet `de`) | `de` |
| `PRIVACY_URL` / `IMPRINT_URL` | Startwerte der Links zu Datenschutzhinweisen und Impressum des Betreibers auf der Anmeldeseite und in der Fußzeile, die Admins unter Administration → „Rechtliche Links“ ändern (absolute http(s)-URL oder ein Pfad auf diesem Host) | _(leer)_ |
| `LEGAL_LINKS_LOCKED` | `true` macht `PRIVACY_URL` / `IMPRINT_URL` verbindlich; die Administration zeigt die Links dann nur an | `false` |

Die Akzentfarben füllen die Hauptschaltflächen, deren Text in der hellen Darstellung weiß (`#fff`)
und in der dunklen fast schwarz (`#0d0f13`) ist. Damit dieser Text lesbar bleibt (WCAG 1.4.3,
4,5:1), braucht `BRAND_PRIMARY` einen Kontrast von mindestens **4,5:1 gegen `#fff`** und
`BRAND_PRIMARY_DARK` mindestens **4,5:1 gegen `#0d0f13`**. Links nutzen dieselben Farben auf der
Seite und auf den Karten, also etwas Spielraum lassen: Die Standardwerte erreichen 5,17:1 und
5,21:1.

Zum Rebranding: die `BRAND_*`-Variablen setzen, eigene Logo-Dateien (hell + dunkel) in
`frontend/public/` ablegen und das Frontend neu bauen (`docker compose build frontend`). Die
mitgelieferte SPA kommt mit neutralem Branding. Die Oberfläche ist vollständig **dreisprachig
(Deutsch/Englisch/Französisch)** mit einem Sprachumschalter in der App. Ein Besucher sieht die
Sprache, die er im Umschalter gewählt hat (im Browser gespeichert), sonst die Sprache seines
Browsers, sofern die Oberfläche sie anbietet, sonst `DEFAULT_LOCALE` (`de`/`en`/`fr`); der
Standardwert wird nicht gespeichert, sodass ein neuer Wert jeden Besucher ohne eigene Wahl
erreicht. Die UI-Texte liegen in `frontend/src/i18n/{de,en,fr}.yaml` — eine weitere Sprache
braucht eine eigene Datei, registriert in `LOCALES` in `frontend/src/i18n/index.tsx`, und
ihren Code in `UI_LOCALES` in `backend/app/config.py`.

### Wichtige `.env`-Einstellungen

| Einstellung | Bedeutung |
|---|---|
| `COMPOSE_PROFILES` | Welche Dienste laufen — `cpu` **oder** `gpu` wählen, optional `keycloak`, `observability`, `backup` hinzunehmen. |
| `ENVIRONMENT` | `dev` \| `prod` (prod blendet die API-Doku aus, schreibt JSON-Logs und verweigert den Start mit Platzhalter- oder schwachen Secrets, dem Dev-OIDC-Client-Secret oder `COOKIE_SECURE=false`). |
| `CADDYFILE` | `Caddyfile` (Standard, Multihost: drei `*.localhost`-Hosts, presigned direkt zu MinIO) oder `Caddyfile.subpath` (eine einzige Origin hinter einem externen Proxy; zusätzlich `BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` und `STORAGE_PROXY_MODE=true` setzen, siehe `.env.subpath.example`). |
| `CADDY_BIND_ADDRESS` | Host-IP für die veröffentlichten Ports von Caddy; nicht gesetzt = alle Interfaces. Hinter einem äußeren Proxy `127.0.0.1` verwenden (von Docker veröffentlichte Ports umgehen ufw). |
| `HSTS_VALUE` | Wert von `Strict-Transport-Security`, den Caddy sendet; Standard `max-age=31536000` (nur dieser Host). `includeSubDomains` / `preload` sind opt-in (OPERATIONS.md, „TLS / Domains“). |
| `IMAGE_TAG` | Tag der selbst gebauten `skriptor/*`-Images; nicht gesetzt = die Release-Version. Ein neuer Tag je Update behält die vorherigen Images für einen Rollback ohne Neubau. |
| `WHISPERX_DEFAULT_MODEL` / `WHISPERX_ALLOWED_MODELS` | Auswahl der Whisper-Modelle (`tiny`…`large-v3`). |
| `WHISPERX_COMPUTE_TYPE` | `int8` (CPU) / `float16` (GPU). |
| `HF_TOKEN` | HuggingFace-Token — schaltet die Diarization frei (alternativ `secrets/hf_token`). |
| `DIARIZATION_ENABLED` | Bietet die Diarization in der Oberfläche an. Folgt `HF_TOKEN`; auf `true` setzen, wenn das Token in `secrets/hf_token` liegt. |
| `MAX_UPLOAD_SIZE` / `MAX_UPLOAD_BYTES` / `MAX_AUDIO_SECONDS` | Obergrenzen für Upload-Größe und Dauer (Byte-Wert und lesbaren Wert synchron halten). |
| `OIDC_*` | Keycloak-Issuer, Client, Zuordnung der Admin-Rolle, optionale Pflichtrolle (`OIDC_REQUIRED_ROLES`). |
| `PILOT_MODE` | Startwert des Pilotmodus-Schalters in der Admin-Oberfläche (neue SSO-Konten warten auf Freigabe). |
| `UPDATE_CHECK` / `UPDATE_CHECK_REPO` | Standardmäßig aus. `true`: Die Admin-Oberfläche zeigt auch, ob es eine neuere Version gibt; öffnet ein Admin sie, fragt die API `api.github.com` nach den Tags von `UPDATE_CHECK_REPO` (`owner/name`, Standard `nilsmodel/skriptor`), höchstens einmal am Tag (nach einem Fehler einmal pro Stunde; ein Neustart beginnt von vorn). GitHub sieht die IP-Adresse des Servers und das abgefragte Repository, der User-Agent `Skriptor-update-check` nennt die Software; keine Nutzerdaten, keine Version, nichts, was die Installation kennzeichnet (docs/de/PRIVACY.md, Abschnitt 3). Version, Build und der Release-Link erscheinen in jedem Fall (docs/de/OPERATIONS.md, „Version und Update-Prüfung“). |
| `SMTP_*` / `NOTIFY_MIN_SECONDS` / `NOTIFY_INCLUDE_FILENAME` | Optionale Fertig-Mails (aktiv, sobald `SMTP_HOST` + `SMTP_FROM` gesetzt sind; der Dateiname nur mit `NOTIFY_INCLUDE_FILENAME=true`). |
| `AUDIT_TRUNCATE_IP` | Im Audit-Protokoll nur das Netz der Client-IPs speichern (Standard: volle Adresse, nach der Aufbewahrungsfrist entfernt). |
| `RETENTION_*` | Startwerte der Aufbewahrungsfristen, die Admins zur Laufzeit ändern (`RETENTION_LOCKED=true` macht die `.env`-Werte verbindlich). |
| `BACKUP_*` | Profil `backup`: verschlüsselte Sicherungen der Datenbanken und Transkripte; `BACKUP_AGE_RECIPIENTS` (öffentlicher age-Schlüssel) ist Pflicht, von jeder Art werden `BACKUP_KEEP` Dateien behalten, ein Satz alle `BACKUP_INTERVAL_SECONDS`. Siehe [OPERATIONS.md](OPERATIONS.md#backups). |
| `ERASURE_JOURNAL_DAYS` | Das Löschjournal merkt sich Löschungen für das Backup-Fenster plus 7 Tage; höher setzen, wenn Sicherungen anderswo länger aufbewahrt werden. |

Die vollständige, kommentierte Liste steht in `.env.example`.

## Deployment

- **Lokal / Multihost (Standard):** drei `*.localhost`-Hostnamen, internes TLS von Caddy,
  presigned Uploads direkt zu MinIO — das liefert `make up`.
- **DGX-Spark-Subpath (Produktionstest):** Skriptor läuft unter einem Pfad
  (`your-host.example/whisperx/`) hinter einem **bestehenden** Caddy, der auch andere Dienste
  bedient, unter einer einzigen Origin: `STORAGE_PROXY_MODE=true` (Uploads/Downloads über die API,
  damit MinIO keine eigene Route braucht), `CADDYFILE=Caddyfile.subpath` und der Caddy dieses
  Stacks auf hohen Ports veröffentlicht und an Loopback gebunden (`CADDY_BIND_ADDRESS=127.0.0.1`).
- **GPU (DGX Spark / Blackwell):** Der GPU-Worker nutzt `Dockerfile.gpu` (NGC-CUDA-13-Basis +
  CTranslate2 aus dem Quellcode gebaut, weil es kein offizielles aarch64-CUDA-Wheel gibt). Siehe
  [GPU.md](GPU.md).
- **Keycloak in Produktion, echte TLS-Domains, Backups, Image-Pinning, Updates und Rollback,
  Härtung:**
  siehe [OPERATIONS.md](OPERATIONS.md).
- **Runbooks** (Worker drainen, Secrets rotieren, Wiederherstellung, Betriebsgrenzen): siehe
  [RUNBOOKS.md](RUNBOOKS.md).

## Sicherheit im Überblick

- BFF-Muster: OIDC-Access- und Refresh-Tokens liegen **ausschließlich** serverseitig; der Browser
  hält ein opakes Session-Cookie (`__Host-sid`; im Subpath-Modus `wx_sid`, beschränkt auf
  `BASE_PATH`). Das ID-Token erreicht den Browser nur einmal, als `id_token_hint` in der
  Logout-URL.
- Passwort-Hashing mit Argon2id; Passwort-Policy nach NIST; optionale HIBP-Prüfung mit
  k-Anonymität.
- Keycloak-OIDC mit Authorization Code + PKCE (S256), confidential Client, Identität über
  `(iss, sub)` ohne automatische Verknüpfung per E-Mail.
- Signierte Double-Submit-CSRF-Tokens + Origin-Allowlist bei jedem ändernden Request einer Session
  (die lokale Anmeldung läuft, bevor es eine gibt).
- Presigned Uploads (im Subpath-Modus Proxy-Uploads über die API) mit harten Größengrenzen am Edge,
  einer serverseitigen Nachprüfung und einer Byte-Grenze im Worker; Validierung mit `ffprobe` plus
  ein begrenzter Decode, der die Obergrenze für die Dauer auch bei fehlenden Metadaten durchsetzt (Dateiendung
  und MIME-Typ gelten nie als vertrauenswürdig).
- Netzsegmentierung; App-Container ohne Root; jeder Dienst mit `no-new-privileges` und
  `cap_drop: ALL` (Images, die als Root starten, bekommen nur zurück, was ihr Entrypoint braucht)
  und, außer Keycloak, einem schreibgeschützten Root-Dateisystem; Docker-Secrets (`HF_TOKEN` und
  `SMTP_PASSWORD` dürfen stattdessen aus `.env` kommen und erreichen dann nur die Dienste, die sie
  nutzen); Audit-Protokoll für Anmelde-, Konto-, 2FA- und Auftragsereignisse.

Details, bekannte Einschränkungen und die Historie der adversarialen Reviews:
[SECURITY.md](SECURITY.md).

## Datenschutz

Skriptor unterstützt Betreiber bei Datenminimierung, Speicherbegrenzung und Betroffenenrechten; die
rechtliche Verantwortung bleibt beim Betreiber. Was der Code heute tut:

- **Selbst gehostete Verarbeitung.** Aufnahmen und Transkripte werden auf deiner eigenen
  Infrastruktur verarbeitet und gespeichert; ein externer Transkriptionsdienst wird nicht
  verwendet. In der Standardkonfiguration baut Skriptor selbst ausgehende Verbindungen für
  Modell-Downloads auf (Hugging Face Hub; einzelne Alignment-Modelle von `download.pytorch.org`),
  optional außerdem zum Identitätsanbieter (SSO), zum E-Mail-Relay, zur Prüfung auf geleakte
  Passwörter, zu GitHub für die Update-Prüfung (standardmäßig aus) und für ACME-Zertifikate. Eine
  Egress-Allowlist gibt es nicht.
- **Kein Tracking.** Keine Analyse-Werkzeuge, keine Schriftarten oder CDNs von Dritten (CSP
  `default-src 'self'`); Cookies nur für die Session, den CSRF-Schutz und die SSO-Anmeldung;
  Darstellung und Sprache liegen im `localStorage` des Browsers. Die Telemetrie der ML-Bibliotheken
  (pyannote-Metriken, OpenTelemetry, Hugging Face Hub) ist in beiden Workern abgeschaltet.
- **Mandantentrennung.** Jeder Nutzer sieht nur die eigenen Transkriptionen; Administratoren können
  alle einsehen und verwalten.
- **Einstellbare Aufbewahrung.** Administratoren legen im Browser fest, wann Aufnahmen,
  Transkripte, Auftragseinträge und Audit-Einträge gelöscht werden. Die Admin-Oberfläche zeigt,
  was der nächste Lauf löschen würde, und fragt nach, bevor dort das Löschen eingeschaltet oder eine
  Frist verkürzt wird (in `.env` mit `RETENTION_LOCKED=true` festgelegte Fristen greifen beim
  Neustart); eine aktualisierte Installation löscht nichts nach Fristen, bis ein Admin die
  Aufbewahrung aktiviert.
- **Aufnahmen nach Abschluss gelöscht.** Bei aktiver Aufbewahrung (der Einstellung, die
  `.env.example` für neue Installationen vorsieht) wird die Originalaufnahme gelöscht, sobald ihr
  Auftrag endet.
- **Sichtbare Löschdaten.** Bei aktiver Aufbewahrung sehen Nutzer, wann ihre Transkripte gelöscht
  werden; eine öffentliche Seite (auch vor der Anmeldung) nennt die eingestellten Fristen.
- **Export und Löschung in Selbstbedienung.** Nutzer laden ihre Daten als JSON zusammen mit ihren
  Transkripten herunter und löschen ihr Konto mit allen Aufträgen und Dateien.
- **Sparsame Logs.** IP-Adressen im Audit-Protokoll werden nach einer einstellbaren Frist entfernt
  (bei aktiver Aufbewahrung), E-Mail-Adressen stehen dort nur als pseudonyme Referenz, und die API
  schreibt kein Access-Log mit IP-Adressen oder URLs. Fertig-Mails enthalten standardmäßig keine
  Dateinamen und lassen sich je Nutzer abschalten.
- **Nur Sprecherbezeichnungen.** Die Diarization speichert Sprecherbezeichnungen (`SPEAKER_00` …),
  keine Sprecher-Embeddings.
- **Backups und Restore.** Sicherungen werden mit age für den öffentlichen Schlüssel des Betreibers
  verschlüsselt, das Backup-Fenster ist einstellbar (`BACKUP_KEEP`), und ein Löschjournal erlaubt
  dem Betreiber, nach einem Restore erneut zu löschen, was die Sicherung zurückgebracht hat.
- **Transparenz-Links.** Admins verlinken die eigenen Datenschutzhinweise und das Impressum des
  Betreibers in der Administration (anfangs aus `PRIVACY_URL` und `IMPRINT_URL`); Skriptor
  erstellt keine Rechtstexte.

Nicht behauptet werden: Rechtskonformität oder Zertifizierung, Verschlüsselung ruhender Daten
(verschlüsselt sind nur TOTP-Secrets und Sicherungen), Anonymisierung (die Audit-Einträge
gelöschter Konten werden pseudonymisiert) oder Löschung über Skriptor selbst hinaus (Sicherungen
bis zu ihrer Rotation, der Identitätsanbieter, Postfächer, Container-Logs). Der Leitfaden für
Betreiber [PRIVACY.md](PRIVACY.md) enthält die Datenlandkarte, die Restkopien, die technischen und
organisatorischen Maßnahmen und eine Checkliste der Betreiberpflichten; er ist keine
Rechtsberatung.

## Tests

Die CI (`.github/workflows/ci.yml`) führt diese Jobs bei jedem Push auf `main`, bei jedem PR und
wöchentlich aus:

- **locks** — die gehashten Lock-Dateien (`backend/requirements.lock`,
  `backend/requirements-dev.lock` mit den Dev-Werkzeugen, die Lock-Dateien der CI-Werkzeuge in
  `ci/`, die Hashes des GPU-Locks), geprüft gegen ihre Quellen und PyPI, bevor die Jobs starten,
  die daraus installieren.
- **backend** — `ruff check` + `ruff format --check` + `pytest` (Zeilen- und Zweigabdeckung,
  mindestens 98 %) auf genau den gelockten Versionen: Unit-Tests für die sicherheitskritische reine
  Logik plus Integrationstests gegen echtes PostgreSQL 17 + Redis 7 über testcontainers (lokal
  braucht das Docker) — Login/Lockout, CSRF, RBAC, Mandantentrennung, Admin-Guards und die
  Jobs-API.
- **frontend** — `npm run typecheck` (tsc) + `npm run test:coverage` (Vitest, mindestens 95 % der
  Zeilen und der Zweige, z. B. die de/en-i18n-Paritätsprüfung) + `npm run build`
  (Vite-Produktions-Build).
- **compose** — `docker compose config` über alle Profile, eine Prüfung, dass jedes Fremd-Image per
  Digest gepinnt ist, `caddy validate` für beide Caddyfiles und `scripts/test-kc-admin-block.sh`
  (Keycloak-Admin-Sperre in beiden Caddyfiles) sowie eine Prüfung, dass der CTranslate2-Tag, aus
  dem das GPU-Image gebaut wird, noch auf den geprüften Commit zeigt.
- **audit** — `pip-audit` auf `backend/requirements.lock` und `backend/requirements-gpu.lock` +
  `npm audit --audit-level=moderate` (der gesamte Frontend-Baum, Dev-Abhängigkeiten
  eingeschlossen). Beim GPU-Lock akzeptiert pip-audit nur die nicht erreichbaren Advisories, die
  [SECURITY.md](SECURITY.md) unter „Bekannte Einschränkungen“ aufführt, jeweils nur, solange der
  Lock die betroffene Version pinnt.
- **images** — baut die Images für api, CPU-Worker, Frontend, Backup und MinIO (ohne Push) und
  scannt sie mit Trivy (HIGH/CRITICAL mit verfügbarem Fix; beim Worker nur als Bericht), dazu das
  PostgreSQL-Image am Digest, den docker-compose.yml pinnt (nur als Bericht, ohne Build). Das
  GPU-Image wird in der CI nicht gebaut ([GPU.md](GPU.md)); die Hashes seines Locks prüft der Job
  locks gegen PyPI.
- **sast** — statische Analyse, jedes nicht unterdrückte Finding lässt den Job scheitern: Bandit
  (Python, jede Prüfung in jedem Schweregrad), Semgrep (Registry-Regelsätze für Python,
  React/TypeScript, Dockerfiles, Compose und GitHub Actions, Tests eingeschlossen) und zizmor (die
  Workflows, offline). Lokale Läufe: siehe [SECURITY.md](SECURITY.md) und CONTRIBUTING.md.
- **secrets** — gitleaks über die gesamte Git-Historie.

### End-to-End-Smoke-Test

`scripts/e2e_smoke.py` steuert einen **laufenden** Stack mit Headless Chrome und prüft den gesamten
Weg eines Nutzers: Die SPA lädt unter ihrem Basispfad, Branding/Darstellung/Sprache funktionieren,
die lokale Anmeldung gelingt, aus einem Upload wird ein Auftrag, der Worker erzeugt ein Transkript,
das Artefakt lässt sich herunterladen, die Admin-Seite lädt, und die Abmeldung führt zurück zur
Anmeldeseite *unter dem Basispfad*.

```bash
pip install playwright && playwright install chromium
python3 scripts/e2e_smoke.py                            # liest ./.env + ./secrets/
python3 scripts/e2e_smoke.py --audio interview.mp3      # echte Sprache -> prüft das Transkript
python3 scripts/e2e_smoke.py --set-password 'S3cret…'   # Neuinstallation: erledigt den erzwungenen Passwortwechsel
```

Standardmäßig ist es ein **geschlossener** Test: Chromium startet mit `--host-resolver-rules`,
sodass `APP_HOSTNAME` direkt auf den eigenen Caddy-Port dieses Stacks auflöst, mit korrektem
Host-Header und TLS-SNI, aber an jedem Edge-Proxy vorbei. Das trennt „Ist Skriptor gesund?“ von
„Ist der Edge-Proxy richtig konfiguriert?“ — zwei Fehler, die im Browser identisch aussehen. Mit
`--base-url https://host/path/` wird stattdessen über den Edge getestet. Screenshots jedes Schritts
landen in `e2e-artifacts/`; der Exit-Code ist ungleich null, wenn eine Prüfung fehlschlägt.

Lokale Entwicklung, Stil und PR-Konventionen: siehe [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Danksagung

Skriptor baut auf WhisperX, faster-whisper, CTranslate2, pyannote.audio, PyTorch, FastAPI, React
und vielen weiteren Open-Source-Projekten auf und läuft neben PostgreSQL, Redis, MinIO, Caddy und
Keycloak. Die vollständigen Nachweise mit Lizenzkennungen — und eine Erklärung, warum Skriptor
unter Apache-2.0 steht, obwohl es von MinIO (AGPL-3.0) und dem source-available lizenzierten
Redis abhängt — stehen in [CREDITS.md](../../CREDITS.md).

## Lizenz

Skriptor steht unter der **Apache License 2.0** — siehe [LICENSE](../../LICENSE) und
[NOTICE](../../NOTICE). Copyright 2026 Skriptor contributors.
