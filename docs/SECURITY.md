# Sicherheitskonzept

Sicherheitskonzept für **Skriptor** (Stand der Technik, 2026). Diese Übersicht ordnet die
Kontrollen der Implementierung zu.

## Authentifizierung & Sessions (BFF-Muster)

- **Opake Server-Sessions** in Redis; der Browser hält nur ein `__Host-sid`-Cookie
  (`HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, kein `Domain`). OIDC-Tokens liegen
  **ausschließlich serverseitig** in der Session, nie im Browser/JS.
  → `app/security/sessions.py`
- **Argon2id** (m=64 MiB, t=3, p=1) via `pwdlib`, transparentes Rehashing beim Login.
  → `app/security/passwords.py`
- **Keycloak-OIDC**: Authorization-Code-Flow + **PKCE (S256)**, confidential Client. ID-Token-
  Validierung (Signatur via JWKS, `iss`/`aud`/`exp`/`nonce`). Front-/Backchannel-Trennung
  (Browser → öffentlicher Issuer, Backend → interne URL). Serverseitiger Token-Refresh; die
  App-Session ist an die Keycloak-Session gekoppelt. RP-initiated Logout.
  → `app/auth/oidc.py`, `app/auth/oidc_routes.py`
- **Kontenübernahme-Schutz**: OIDC-Identität über `(iss, sub)`, **nie nur E-Mail**; kein
  Auto-Linking in bestehende (lokale) Konten. → `app/auth/provisioning.py`
- **Session-Rotation** bei Login/Passwortänderung; **Invalidierung aller Sessions** bei
  Passwortänderung, Rollen-/Statuswechsel. → `sessions.py`, `admin/routes.py`
- **First-Run-Admin** ohne hartkodiertes Passwort; Passwortwechsel beim ersten Login erzwungen;
  Bootstrap deaktiviert sich, sobald ein Nutzer existiert. → `app/auth/bootstrap.py`
- **TOTP-2FA** (optional) für lokale Konten; Secret verschlüsselt at-rest (Fernet).
  → `app/security/totp.py`

## Autorisierung

- **Default-Deny, least privilege.** Rollen (`user`/`admin`) immer serverseitig aus dem
  Nutzerdatensatz, nie aus Client-Claims. DI-Guards `active_user` / `require_admin`.
  → `app/auth/deps.py`
- **Mandanten-Isolation**: jede Job-Abfrage ist per `user_id` gefiltert (Admins sehen alles),
  Presigned-URLs erst nach Ownership-Prüfung. → `app/jobs/repository.py`, `app/jobs/routes.py`
- Schutz gegen **Selbst-Aussperrung / letzten Admin** in der Nutzerverwaltung. → `app/admin/routes.py`

## CSRF / CORS / Header

- **Signiertes Double-Submit-CSRF-Token** (`__Host-csrftoken`, HMAC über sid+Secret) + Origin-
  Allowlist auf allen mutierenden Requests. → `app/security/csrf.py`, `deps.require_csrf`
- **CORS** exakt auf die App-Origin gepinnt, `allow_credentials=True` (nie `*` + Credentials).
- **Security-Header** am Edge (Caddy) und in der App: HSTS, CSP (`default-src 'self'`,
  `frame-ancestors 'none'`, `object-src 'none'`, …), `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, `Permissions-Policy`; `Cache-Control: no-store` auf API-Antworten.
  → `caddy/Caddyfile`, `app/security/headers.py`

## Brute-Force / Passwort-Policy

- **Per-IP-Rate-Limit** auf Login (Minute/Stunde; nur Fehlversuche zählen — ein bewiesenes Passwort
  wird zurückerstattet, damit sich Nutzer hinter einem gemeinsamen NAT/Proxy nicht gegenseitig sperren)
  + **Per-Account-Lockout** (Redis-Zähler; INCR+EXPIRE NX atomar per MULTI/EXEC, benötigt Redis ≥ 7.0);
  Per-IP-Limit auch auf den OIDC-Login-Start (`OIDC_LOGIN_RATE_PER_MINUTE`, 0 = aus).
  Entsperren: `python -m app.manage unlock --email … | --ip … | --all` (bzw. `make unlock …`).
  Generische Fehlermeldungen + Timing-Angleichung gegen User-Enumeration.
  → `app/security/ratelimit.py`, `app/auth/routes.py`, `app/manage.py`
- Policy: min. 12 Zeichen, keine Composition-Regeln/Rotation (NIST 800-63B); optional
  **HIBP-k-Anonymity-Screening** (`HIBP_CHECK_ENABLED`). → `app/security/passwords.py`, `hibp.py`

## Uploads / Daten

- **Presigned Direct-Uploads** zu MinIO (API puffert keine großen Bodies); harte Größen-Caps am
  Edge (Caddy) **und** Server-HEAD-Recheck vor Enqueue; strikte Format- und Ownership-Prüfung des
  Objekt-Keys (nur das von `POST /uploads` ausgestellte Schema).
- Job-Fehlertexte im UI sind feste deutsche Meldungen; Exception-Details nur im Worker-Log.
  → `app/transcription/tasks.py`
- **Server-seitige Validierung** per `ffprobe` (Audiospur vorhanden, Dauer-Cap) — Extension/MIME
  wird nie vertraut. → `app/transcription/validate.py`
- Kurzlebige Presigned-Downloads (15 min) erst nach Ownership-Check; Lifecycle-Retention in MinIO.
- **Per-User-Quoten** (Admins ausgenommen): max. unerledigte Jobs (`MAX_ACTIVE_JOBS_PER_USER`),
  Stundenfenster für Uploads/Jobs (`UPLOAD_RATE_PER_HOUR`, `JOB_RATE_PER_HOUR`), `batch_size`-Cap
  (`USER_MAX_BATCH_SIZE`); Proxy-Uploads nur auf von `POST /uploads` ausgestellte Keys.
  → `app/jobs/routes.py`, `app/security/ratelimit.py`

## Job-Zuverlässigkeit

- `task_acks_late` + `reject_on_worker_lost`, kooperatives Cancel-Flag (Redis), Soft/Hard-Timeouts,
  Idempotenz-Key, **kein Auto-Retry bei CUDA-OOM**, VRAM-Cleanup zwischen Jobs.
  → `app/transcription/celery_app.py`, `tasks.py`

## Infrastruktur

- **Netz-Segmentierung**: `public` (nur Caddy published 80/443) + `data` (`internal: true`, keine
  Host-Ports für Postgres/Redis/MinIO/Keycloak).
- **Container-Härtung**: non-root (uid 10001), `read_only`-Rootfs + tmpfs für API/Worker,
  `cap_drop: ALL`, `no-new-privileges`, `init: true`, Healthchecks, Log-Rotation, Ressourcenlimits.
- **Docker-Secrets** (`*_FILE`/Datei-Mounts), nichts Sensibles in Images oder `environment:`.
  Redis mit `requirepass` + `protected-mode` + deaktivierten Destruktiv-Kommandos; Postgres scram-sha-256.
- **Audit-Log** (strukturiert, eigene Transaktion) für Login/Logout/Lockout/Passwort-/Rollen-/2FA-/
  Job-Ereignisse; nie Passwörter/Session-IDs/CSRF/TOTP im Log. → `app/audit.py`
- **Metrics** nur intern (am Edge geblockt).

## Bekannte, dokumentierte Punkte

- **Dev-Keycloak** nutzt `start-dev` + im Realm eingebettete Test-Passwörter — **nur für Dev**;
  Produktion: externe Keycloak (siehe OPERATIONS.md).
- **Dev-OIDC-Client-Secret** ist ein fixer Platzhalter (muss für Prod ersetzt werden).
- **TOTP-Erzwingung** für Admins ist vorbereitet, aber nicht hart erzwungen (Enrollment-UX);
  bei Bedarf aktivierbar.
- **Image-Pinning**: Fremd- und Basis-Images sind als `name:tag@sha256:…` (Multi-Arch-Index-
  Digest) gepinnt, `minio/minio` und `minio/mc` nur per Digest; die CI lehnt ungepinnte Images
  ab. Aktualisieren und Rückweg: OPERATIONS.md, „Image-Pinning“.
- **Python-Abhängigkeiten**: Vollständig gelockt und gehasht ist die Basis-Schicht
  (`backend/requirements.lock`, nur Wheels, `pip --require-hashes`): das API-Image und die Basis
  des CPU-Workers. Die CI lässt im Lock nur Pins, Hashes und Kommentare zu, prüft die Pins gegen
  `pyproject.toml` und jeden Hash gegen PyPI und testet mit genau diesen Versionen; der API-Build
  scheitert an einem veralteten Lock (`pip check`). **Nicht** gehasht, transitive Versionen werden
  beim Build aufgelöst: torch und der `[worker]`-Stack im CPU-Worker sowie im GPU-Image alles unter
  den direkten Pins, auch die Basis-Abhängigkeiten (`backend/Dockerfile.gpu`, bewusst unverändert);
  den CTranslate2-Quell-Tag prüft die CI gegen den geprüften Commit. Weitere Restrisiken: Das
  Build-Backend setuptools ist weder gepinnt noch gehasht, und Dependabot sowie GitHub-Alerts lesen
  `requirements.lock` nicht — die transitiven Pins bewegen sich nur mit
  `make lock UV_ARGS=--upgrade` (Rhythmus: CONTRIBUTING.md). Dafür auditiert die CI den Lock
  (pip-audit) und die Frontend-Laufzeitabhängigkeiten (npm audit) bei jedem Push und wöchentlich,
  scannt die api-, Worker- und Frontend-Images mit Trivy (api/Frontend blockierend, Worker nur
  berichtend) und die gesamte Git-Historie mit gitleaks. Das API-Laufzeit-Image enthält kein pip.

## Adversariale Reviews & Restrisiken

Zwei mehragentige, adversariale Security-Reviews (Find → unabhängige Verifikation) wurden gefahren.
**Runde 1:** 12 bestätigte Findings — alle behoben. **Runde 2** (nach Subpath/Storage-Proxy/OIDC-State):
6 bestätigte Findings — behoben:

- **OIDC-Login-CSRF/Fixation**: State an den Browser gebunden (HttpOnly-State-Cookie, im Callback geprüft).
- **X-Forwarded-For-Spoofing**: Edge-Caddy überschreibt XFF mit echter Client-IP; Subpath-Caddy übernimmt XFF
  nur von `TRUSTED_PROXIES` (Default `private_ranges`, im Betrieb auf das Netz des äußeren Proxys einengen) und
  reicht genau eine Client-IP (`{client_ip}`) an API/Keycloak weiter; der äußere Proxy überschreibt XFF.
- **Upload-Größenlimit (TOCTOU)**: Worker kappt beim Download (Re-Stat + gestreamtes Byte-Limit).
- **TOTP-Replay**: Codes sind einmalig (Redis-Timestep-Tracking).
- **Poison-Pill**: Redelivery-Zähler bricht Endlos-Crash-Loops nach 3 Versuchen ab.
- **GPU-Worker**: `cap_drop: ALL` ergänzt.

**Bewusst akzeptierte Restrisiken (niedrig):**
- **HF-Token via `.env`** statt Docker-Secret — auf ausdrücklichen Betreiberwunsch; nur intern (API/Worker),
  nie exponiert. Für höhere Anforderungen in `secrets/hf_token` legen.
- **SMTP-Zugangsdaten via `.env`** (`SMTP_PASSWORD`) — wie der HF-Token nur intern; für Produktion als
  Docker-Secret hinterlegen. Der Mailversand ist best-effort und beeinflusst nie das Job-Ergebnis;
  die E-Mails enthalten keine Transkripte, Zugangsdaten oder Session-Daten (`app/notifications.py`).
- **Redis `CONFIG` aktiviert** — Missbrauch erfordert bereits das Redis-Passwort (Secret, internes Netz).
  Für Prod `rename-command CONFIG ""` (Kommentar in `redis/redis.conf`).
- **`FORWARDED_ALLOW_IPS`** (Default: private Bereiche statt `*`) — uvicorn übernimmt `X-Forwarded-*` nur von
  privaten (Docker-)Peers und wählt die rechteste nicht vertrauenswürdige XFF-Adresse; nur ein bereits
  kompromittierter Container im internen Netz (z. B. Worker) könnte weiterhin direkt spoofen.

## Tests & CI

Backend-Tests (`backend/tests/`, pytest) decken die sicherheitskritische Pure-Logik ab
(Passwort-Hashing/-Policy, CSRF-Token, TOTP-Code-Prüfung, Cookie-Scoping/CORS-Ableitung, Schema-Validierung,
Header-Sanitisierung) und prüfen die API zusätzlich als Integrationstests gegen echtes PostgreSQL 17 +
Redis 7 (testcontainers): Login/Lockout, CSRF-/Origin-Durchsetzung, RBAC, Mandantentrennung (IDOR),
Admin-Schutzregeln (letzter Admin, Selbstlöschung) und Jobs-API. CI (`.github/workflows/ci.yml`):
ruff-Lint + Format, pytest (Unit + Integration), Frontend-Typecheck, Vitest, Frontend-Build,
Compose-Validierung über alle Profile. Der Browser-E2E-Smoke-Test `scripts/e2e_smoke.py` läuft manuell
gegen einen laufenden Stack (nicht in CI).
