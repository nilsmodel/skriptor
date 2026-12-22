[English](../SECURITY.md) · **Deutsch** · [Français](../fr/SECURITY.md)

# Sicherheitskonzept

Sicherheitskonzept für **Skriptor** (Stand der Technik, 2026). Diese Übersicht ordnet die
Kontrollen der Implementierung zu; Grenzen stehen unter „Bekannte Einschränkungen“.

## Authentifizierung & Sessions (BFF-Muster)

- **Opake Server-Sessions** in Redis; als Sitzungsnachweis hält der Browser nur eine zufällige
  Session-ID (256 Bit) in `__Host-sid` (`HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, kein
  `Domain`), dazu das CSRF-Cookie und beim SSO-Login ein State-Cookie. Im Subpath-Modus
  (`BASE_PATH`) ist `__Host-` nicht möglich: dort `wx_sid`, `wx_csrf`, `wx_oidc_state` mit
  `Path=<BASE_PATH>`. Idle-Timeout 8 h (gleitend), absolut 24 h. OIDC-Access- und Refresh-Tokens
  liegen **ausschließlich serverseitig**; das ID-Token erreicht den Browser nur beim Logout (als
  `id_token_hint` in der Logout-URL des IdP). → `app/security/sessions.py`, `app/config.py`
- **Argon2id** (m=64 MiB, t=3, p=1) via `pwdlib`, transparentes Rehashing beim Login (erst nach
  allen Prüfungen, damit eine spätere Ablehnung keinen zweiten Hash-Lauf kostet).
  In Requests (Login, Passwortwechsel, 2FA-Deaktivierung) läuft Argon2 in Worker-Threads,
  höchstens 2 gleichzeitig: Der Event-Loop bedient währenddessen andere Requests, und das
  Hashing belegt höchstens 128 MiB, weit unter dem Speicherlimit der API (`API_MEM_LIMIT`).
  → `app/security/passwords.py`
- **Keycloak-OIDC**: Authorization-Code-Flow + **PKCE (S256)**, confidential Client; `state`
  (einmalig, 10 min, per HttpOnly-Cookie an den Browser gebunden), `nonce`, `return_to` nur als
  relativer Pfad. ID-Token-Validierung (JWKS-Signatur, nur RS256, `iss`/`aud`/`exp`/`iat`/`nonce`).
  Front-/Backchannel-Trennung (Browser → öffentlicher Issuer, Backend → interne URL).
  Serverseitiger Token-Refresh kurz vor Ablauf des Access-Tokens; scheitert er (Keycloak-Session
  beendet, Nutzer gesperrt), endet die App-Session. RP-initiated Logout. Ein in der App
  deaktiviertes Konto weist schon der Callback ab: keine Session, keine Übernahme von Rolle oder
  E-Mail, Audit `login_failure`, Rückkehr auf die Login-Seite mit Hinweis (`/login?error=disabled`).
  → `app/auth/oidc.py`, `app/auth/oidc_routes.py`, `app/auth/provisioning.py`, `app/auth/deps.py`
- **Kontenübernahme-Schutz**: OIDC-Identität über `(iss, sub)` (eindeutig in der DB), **nie nur
  E-Mail**; kein Auto-Linking: Kollidiert die E-Mail eines neuen SSO-Kontos mit einem bestehenden
  Konto, wird der Login abgelehnt. E-Mail-Adressen nur mit `email_verified` (sonst Platzhalter
  `<sub>@sso.local`). Das Feld `email_verified` beschreibt die gespeicherte Adresse: Es ist nur
  gesetzt, solange sie die Adresse ist, die der IdP aktuell als verifiziert meldet. Der Platzhalter
  gilt nie als verifiziert, ebenso eine alte Adresse, die bleibt, weil die neue verifizierte schon
  einem anderen Konto gehört (Log `oidc_email_not_synced`). SSO-Konten können sich nicht per
  Passwort anmelden; `create-admin` lehnt sie ab. → `app/auth/provisioning.py`,
  `app/auth/routes.py`, `app/manage.py`
- **Session-Rotation**: neue Session-ID bei jedem Login; eine vom Browser mitgeschickte ältere
  Session verwirft die App dabei serverseitig (lokal und SSO). **Invalidierung aller Sessions** bei
  Passwortänderung, bei Rollenwechsel oder Deaktivierung durch einen Admin und beim Löschen eines
  Nutzers. → `sessions.py`, `app/auth/routes.py`, `admin/routes.py`, `app/privacy/erasure.py`
- **First-Run-Admin** ohne hartkodiertes Passwort; Passwortwechsel beim ersten Login erzwungen;
  Bootstrap deaktiviert sich, sobald ein Nutzer existiert. → `app/auth/bootstrap.py`
- **TOTP-2FA** (optional) für lokale Konten (SSO-Konten: 2FA im IdP). Aktivieren (Bestätigung des
  Setups) und Deaktivieren nur mit Passwort + gültigem Code. Jeder Code gilt nur einmal, egal ob er
  beim Login, Aktivieren, Deaktivieren oder beim Löschen des Kontos verwendet wurde (zuletzt verbrauchter Zeitschritt je
  Nutzer in Redis, atomar geprüft und gesetzt). Fehlversuche beim Login, Aktivieren, Deaktivieren
  und Kontolöschen zählen auf den Account-Lockout. Secret verschlüsselt at-rest (Fernet) mit einem eigenen HKDF-Subkey
  von `app_secret_key`, getrennt vom CSRF-Schlüssel. Vor der Schlüsseltrennung gespeicherte Secrets
  (Schlüssel per SHA-256 aus `app_secret_key`) bleiben lesbar; die Migration `0002` schlüsselt sie
  um, ihr Downgrade zurück. Authenticator verloren: `python -m app.manage reset-totp --email …` (bzw.
  `make reset-totp …`) schaltet die 2FA des lokalen Kontos ab, mit Audit-Eintrag.
  → `app/security/totp.py`, `app/security/keys.py`, `app/auth/routes.py`, `app/manage.py`

## Autorisierung

- **Default-Deny, least privilege.** Jede geschützte Route deklariert ihren Guard (`active_user`,
  `require_admin`; `active_user` sperrt auch bei ausstehender Passwortänderung). Rolle
  (`user`/`admin`) und Status liest die App bei jedem Request aus dem Nutzerdatensatz, nie aus
  Request-Daten. → `app/auth/deps.py`
- **SSO-Rollen**: Bei jedem OIDC-Login übernimmt die App die Rolle aus dem Access-Token (Signatur,
  `iss`, `exp` geprüft); für `OIDC_ADMIN_ROLES` zählen nur Realm-Rollen und Rollen des eigenen
  Clients. Rollenänderungen an SSO-Konten lehnt die Admin-API mit `409` ab; Deaktivieren bleibt
  möglich. → `app/auth/oidc.py`, `app/auth/provisioning.py`, `app/admin/routes.py`
- **Pflichtrolle für SSO** (optional, `OIDC_REQUIRED_ROLES`): Ohne eine der Rollen (oder eine
  Admin-Rolle; gezählt wie bei `OIDC_ADMIN_ROLES`) weist der Callback die Anmeldung ab
  (`/login?error=role`), bevor ein Konto angelegt oder synchronisiert wird und bevor eine Sitzung
  entsteht. Bei jeder Erneuerung des Access-Tokens wird erneut geprüft; fehlt die Rolle dann,
  endet die Sitzung.
  → `app/auth/oidc.py`, `app/auth/oidc_routes.py`
- **Pilotmodus** (optional, Laufzeitschalter): Neue SSO-Konten ohne Admin-Rolle starten als
  `pending`. Der Guard `approved_user` (Teil von `active_user` und damit von `require_admin`)
  beantwortet für sie jeden Aufruf mit Sitzung mit `403 pending_approval`; nur `/auth/me`,
  `/auth/csrf` und `/auth/logout` nutzen ihn nicht, ein Test hält diese Liste geschlossen
  (`tests/test_pilot_mode.py`). Freigeben und Ablehnen (= Deaktivieren, Sitzungen enden) nur durch
  Admins oder die CLI, jeweils mit Audit-Eintrag in derselben Transaktion; ein Konto, dessen
  Löschung läuft, kann dabei nicht wieder zugelassen werden. → `app/auth/approval.py`,
  `app/auth/deps.py`, `app/admin/routes.py`, `app/manage.py`
- **Mandanten-Isolation**: Jede Job-Abfrage ist per `user_id` gefiltert (fremde Jobs: `404`).
  Admins können jeden Job lesen, herunterladen, abbrechen und löschen; alle Jobs listet die API nur
  mit `scope=all`. Jobs nur aus Objekt-Keys im Schema von `POST /uploads` unter der eigenen
  Nutzer-ID; Downloads erst nach Ownership-Prüfung. Die Trennung liegt allein in der Anwendung
  (keine Postgres-Row-Level-Security). → `app/jobs/repository.py`, `app/jobs/routes.py`
- **Admin-Schutzregeln**: Der letzte aktive Admin (SSO-Admins zählen mit) kann nicht herabgestuft,
  deaktiviert oder gelöscht werden, auch nicht über die Kontoseite; in der Nutzerverwaltung ist
  Selbstlöschung gesperrt (das eigene Konto löscht man auf der Kontoseite). Notzugang:
  `python -m app.manage create-admin` (im Nur-SSO-Betrieb vorher `LOCAL_LOGIN_ENABLED=true`).
  → `app/admin/routes.py`, `app/manage.py`
- **Nur-SSO-Betrieb** (optional, `LOCAL_LOGIN_ENABLED=false`): Die API lehnt `POST /auth/login`
  ohne Passwortprüfung mit `403` ab, beendet offene Passwort-Sitzungen beim nächsten Request, und
  `GET /auth/config` meldet `local_login_enabled: false`, sodass die Anmeldeseite nur SSO anbietet.
  Ohne `OIDC_ENABLED=true` bleibt die lokale Anmeldung an (kein Aussperren). Bootstrap-Admin und
  `create-admin` legen lokale Konten weiter an; anmelden können sie sich erst nach dem
  Zurückschalten. → `app/config.py`, `app/auth/routes.py`, `app/auth/deps.py`

## CSRF / CORS / Header

- **Signiertes Double-Submit-CSRF-Token** (`__Host-csrftoken`, Subpath `wx_csrf`; HMAC-SHA256 mit
  einem eigenen HKDF-Subkey von `app_secret_key` über Session-ID und Pro-Session-Secret; Header
  `X-CSRF-Token`, Vergleich in konstanter Zeit) + Origin-Allowlist (Origin aus `APP_PUBLIC_URL`;
  ohne `Origin`-Header entscheidet das Token) auf allen mutierenden Requests einer Session.
  Ausgenommen ist nur `POST /auth/login` (noch keine Session). Die Session speichert die
  Schlüsselversion ihres Tokens: Sessions aus einem Release vor der Schlüsseltrennung behalten ihr
  Token bis zum Ablauf (höchstens 24 h), neue Sessions akzeptieren nur Tokens unter dem Subkey.
  → `app/security/csrf.py`, `app/security/keys.py`, `deps.require_csrf`
- **CORS** exakt auf die App-Origin gepinnt, `allow_credentials=True` (nie `*` + Credentials).
- **Security-Header** am Edge (Caddy): HSTS (Default `max-age=31536000`, nur dieser Host;
  `includeSubDomains`/`preload` nur per `HSTS_VALUE`), CSP (`default-src 'self'`,
  `frame-ancestors 'none'`, `object-src 'none'`, …), `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, `Permissions-Policy`; `Server` und `Via` entfernt. Im Multihost-Modus nur für
  die App-Site, nicht für die Keycloak- und die S3-Site. Die App setzt zusätzlich
  `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` und auf `/api/`-Antworten
  `Cache-Control: no-store`. → `caddy/Caddyfile`, `caddy/Caddyfile.subpath`, `app/security/headers.py`
- **Links des Betreibers** (Datenschutzhinweise und Impressum; Anmeldeseite, Warteseite,
  Fußzeile): von Admins in der Administration gesetzt, anfangs aus `PRIVACY_URL` und `IMPRINT_URL`.
  Nur absolute `http(s)`-URLs mit Host oder Pfade auf diesem Host (`/…`, nicht `//…`), ohne Leer-
  und Steuerzeichen oder Backslashes, höchstens 2048 Zeichen. Die Admin-API prüft das beim
  Speichern eines Links (`422` für `javascript:`, `data:` …; die Spalte fasst nicht mehr als 2048
  Zeichen), und mit einem solchen Wert in der `.env` startet die Konfiguration nicht. Jede Änderung
  wird protokolliert (`legal_links_changed`, alter und neuer Link); `LEGAL_LINKS_LOCKED=true` lehnt
  Änderungen ab (`409`) und liefert die `.env`-Werte. `/api/branding` liefert die gespeicherten
  Links ohne Anmeldung (sie sind ohnehin öffentlich) und greift auf die `.env`-Werte zurück, wenn
  die Datenbank nicht lesbar ist. Die SPA prüft dieselbe Form vor dem Rendern noch einmal und
  öffnet die Links mit `rel="noopener noreferrer"`. → `app/config.py`,
  `app/admin/settings_routes.py`, `app/runtime_settings.py`, `frontend/src/components/LegalLinks.tsx`

## Brute-Force / Passwort-Policy

- **Per-IP-Rate-Limit** auf Login (Standard 10/min, 100/h; nur Fehlversuche zählen — ein bewiesenes
  Passwort wird zurückerstattet, damit sich Nutzer hinter einem gemeinsamen NAT/Proxy nicht
  gegenseitig sperren) + **Per-Account-Lockout** (10 Fehlversuche inkl. falscher 2FA-Codes sperren
  die E-Mail-Adresse bis 15 min nach dem ersten, auch für unbekannte Adressen; Redis-Zähler unter
  der pseudonymen Referenz der Adresse (`lockout:<email_ref>`, HMAC), nicht der Adresse selbst,
  INCR+EXPIRE NX atomar per MULTI/EXEC, benötigt Redis ≥ 7.0); Per-IP-Limit auch auf den
  OIDC-Login-Start (`OIDC_LOGIN_RATE_PER_MINUTE`, Standard 60, 0 = aus).
  Dieselben Grenzen gelten für Passwort- und Code-Prüfungen in einer Session (Passwortänderung,
  2FA an/aus): Sie verbrauchen das Per-IP-Budget (Erstattung nach bewiesenem Passwort bzw. Code),
  jeder Fehlversuch zählt auf den Account-Lockout, ein gesperrtes Konto erhält `429`. Ein Erfolg
  in der Session setzt den Zähler nicht zurück (das tut nur ein vollständiger Login).
  Entsperren: `python -m app.manage unlock --email … | --ip … | --all` (bzw. `make unlock …`).
  Generische Fehlermeldungen + Timing-Angleichung gegen User-Enumeration; ein deaktiviertes Konto
  antwortet auch mit korrektem Passwort wie bei einem falschen (Grund nur im Audit-Log).
  → `app/security/ratelimit.py`, `app/auth/routes.py`, `app/manage.py`
- Policy: 12–128 Zeichen, keine Composition-Regeln/Rotation (NIST 800-63B); optional
  **HIBP-k-Anonymity-Screening** (`HIBP_CHECK_ENABLED`); geprüft bei jeder Passwortänderung
  (Start-Passwörter aus Bootstrap/`create-admin` sind beim ersten Login zu ändern).
  → `app/security/passwords.py`, `hibp.py`

## Uploads / Daten

- **Uploads**: Multihost per Presigned-PUT direkt zu MinIO (API puffert keine großen Bodies). Im
  Storage-Proxy-Modus (`STORAGE_PROXY_MODE=true`, im Subpath-Modus nötig) zählt die API die Bytes
  gegen `MAX_UPLOAD_BYTES` (sonst `413`), legt den Body auf dem Platten-Volume `apicache` ab und lädt
  ihn nach MinIO; `PUT /api/uploads/blob` nur für Keys, die `POST /uploads` diesem Nutzer
  ausgestellt hat, und nur einmal (danach `403`). Harte Größen-Caps am Edge (Caddy) **und**
  Server-HEAD-Recheck vor Enqueue, dazu ein Byte-Cap beim Download im Worker; strikte Format- und
  Ownership-Prüfung des Objekt-Keys; ein Upload gehört zu genau einem Auftrag (ein zweiter
  `POST /jobs` mit demselben Key: `409`). Upload-URLs gelten 1 h.
  → `app/jobs/routes.py`, `app/jobs/repository.py`, `app/storage/minio_client.py`
- **Originalaufnahme nach Abschluss gelöscht**: Ist die Aufbewahrung aktiv (Modus `on`) und
  „nach Abschluss löschen“ gesetzt, löscht der Worker die Aufnahme, sobald der Auftrag endet
  (erfolgreich, fehlgeschlagen, abgebrochen); der Löschlauf holt Fehlschläge nach. Kopien, die ein
  hart beendeter Prozess in den Temp-Verzeichnissen von API und Worker hinterlassen hat, entfernt
  der nächste Start. → `app/transcription/tasks.py`, `app/privacy/retention.py`, `app/tempfiles.py`
- Job-Fehlertexte im UI sind feste deutsche Meldungen; Exception-Details nur im Worker-Log.
  → `app/transcription/tasks.py`
- Validierungsfehler (`422`) nennen je Fehler nur `type`, `loc` und `msg`; `input` (der
  eingereichte Wert, bei fehlendem Feld der ganze JSON-Body) und `ctx` aus FastAPIs
  Standardantwort entfallen. Einzelne Surrogates in JSON-Strings (`"\ud800"`) ergeben `422` statt
  HTTP 500. → `app/errors.py`
- **Server-seitige Validierung** per `ffprobe` (Audiospur vorhanden, Dauer-Cap) — Extension/MIME
  wird nie vertraut. Zusätzlich ist das Dekodieren begrenzt (`ffmpeg -t`, `-fs`, Timeout), weil
  Metadaten fehlen oder lügen können; Dateien ohne ermittelbare Dauer (z. B. WebM aus
  Browser-Aufnahmen) werden erst dort gekappt. → `app/transcription/validate.py`, `pipeline.py`
- Downloads erst nach Ownership-Check (Presigned-GET 15 min; im Proxy-Modus streamt die API).
  Presigned-GETs tragen `Cache-Control: no-store`, damit gelöschte Transkripte nicht im
  Browser-Cache bleiben. Hat die Aufbewahrung die Ergebnisse gelöscht oder fehlt das Objekt im
  Speicher, antworten Download und Stream mit `410 Gone`.
- **Aufbewahrung** setzt der Dienst `maintenance` um (Läufe standardmäßig stündlich,
  Postgres-Advisory-Sperre, Objekte vor Datenbankeinträgen, Daten unbeendeter Aufträge nie):
  zeitbasierte Löschungen nur im Modus `on`, nach einem Update erst nach der Aktivierung durch einen
  Admin, auch mit `RETENTION_LOCKED=true`. In jedem Modus beendet er hängende Aufträge, schließt
  ausstehende Kontolöschungen ab und entfernt Objekte, die kein Auftrag mehr braucht (älter als 24
  h). Die Lifecycle-Regeln der Buckets verwaltet die App als Sicherheitsnetz (Uploads mindestens so
  lange, wie ein Auftrag unbeendet sein kann; Transkripte Frist + 7 Tage), außerhalb von `on` keine.
  Lauf-Protokoll und Audit-Ereignis `retention_run` enthalten nur Anzahlen. Die Admin-Oberfläche
  zeigt vor dem Einschalten oder Verkürzen, was der nächste Lauf löschen würde; Vorschau und
  „Jetzt ausführen“ (`retention_run_requested`) löschen selbst nichts. Die Vorschau nennt die wegen
  Inaktivität betroffenen Konten nur in der Antwort an den Admin, nie im Log.
  → `app/privacy/retention.py`, `app/maintenance.py`, `app/admin/retention_routes.py`,
  docs/de/OPERATIONS.md
- **Löschen ohne Reste**: Beim Löschen eines Jobs entfernt die API zuerst seine Objekte (Upload-Ordner
  und Transkripte; die Quelldatei bleibt, solange ein anderer Job desselben Nutzers sie nutzt) und
  erst danach die Zeile; ist der Speicher nicht erreichbar, bleibt der Job (`503`). Lädt ein Worker
  nach dem Löschen noch Transkripte hoch, entfernt er sie wieder. Löschfunktionen des Speichers
  wiederholen vorübergehende Fehler und melden bleibende, statt sie zu verschlucken; sie löschen
  nie einen ganzen Bucket oder Bereich, nur `<bereich>/<id>/…`.
  → `app/storage/minio_client.py`, `app/privacy/erasure.py`, `app/transcription/tasks.py`
- **Löschjournal gegen Restores**: Jede Löschung eines Kontos (Phase 2) oder Auftrags (API,
  Fristen) schreibt in derselben Transaktion die UUID in `erasure_journal` (nie E-Mail-Adresse
  oder Dateiname, nie best-effort). Der Wartungsdienst spiegelt neue Einträge alle 30 s in eine
  Datei auf dem eigenen Volume `erasurejournal` (außerhalb von `pgdata`, Dateirechte `0640`), der
  Backup-Dienst kopiert sie nach jedem Dump der App-Datenbank und zwischen den Läufen alle 5 min
  neben die Sätze (Volume nur lesend eingebunden). Nach einem
  Restore löscht `erasure-journal replay` jedes journalisierte Konto bzw. jeden Auftrag, die wieder
  existieren (Audit `erasure_replayed`); automatisch geschieht das nicht. Einträge verfallen nach
  dem Backup-Fenster plus 7 Tage (`ERASURE_JOURNAL_DAYS`). → `app/privacy/journal.py`,
  OPERATIONS.md „Backups“
- **Konto löschen** (Admin, `DELETE /api/admin/users/{id}`) in zwei Phasen: Phase 1 sperrt das
  Konto (`disabled`, `deletion_requested_at`; keine Anmeldung, nicht wieder aktivierbar), bricht
  wartende Jobs ab, setzt laufenden das Cancel-Flag und beendet alle Sessions. Phase 2 läuft erst,
  wenn kein Job des Kontos mehr läuft (ein Job, der länger als das harte Task-Zeitlimit plus 1 h
  „läuft“, hat keinen Worker mehr und hält nicht auf): Sessions erneut beenden, beide
  Objekt-Präfixe des Kontos löschen, dann in einer Transaktion die Audit-Einträge
  pseudonymisieren (IP, User-Agent, Request-ID und E-Mail bzw. E-Mail-Referenz entfernt; auch
  Einträge ohne Akteur, die eine frühere Adresse des Kontos tragen), Konto samt Jobs löschen und
  `user_deleted` schreiben; zuletzt Lockout-, Stunden- und TOTP-Zähler in Redis. Beide Phasen
  laufen unabhängig vom Aufbewahrungsmodus. Der letzte aktive Admin kann nicht gelöscht werden
  (auch nicht durch zwei Admins, die sich gleichzeitig gegenseitig löschen).
  → `app/privacy/erasure.py`, `app/admin/routes.py`
- **Konto selbst löschen** (Kontoseite, `DELETE /api/account`, Session + CSRF): endgültig und
  ohne Wartefrist über dieselben zwei Phasen (`deletion_requested_by: self`). Verlangt die E-Mail-Adresse
  als Bestätigung und eine erneute Anmeldung: lokale Konten das Passwort und bei aktiver 2FA einen
  (einmal gültigen) Code, mit den Login-Limits (Per-IP-Budget, Account-Lockout, `reauth_failure`);
  SSO-Konten eine Anmeldung beim IdP, die höchstens 15 Minuten zurückliegt. Maßgeblich ist das
  `auth_time` des ID-Tokens (wann die Person sich beim IdP angemeldet hat), nicht das Alter der
  App-Session; die SPA holt eine neue Anmeldung mit `/api/auth/oidc/login?reauth=1`
  (`prompt=login`, `max_age=0`). Ein IdP, der das ignoriert und still seine Sitzung weiterverwendet,
  liefert das alte `auth_time`; die Löschung bleibt dann abgelehnt (`403`, `X-Reason:
  reauth-required`). Der letzte aktive Admin bekommt `409`. Danach enden alle Sessions, die Cookies
  werden gelöscht, SSO-Sitzungen erhalten die Logout-URL des IdP. Deaktivierte Konten und Konten in
  Löschung können sich nicht anmelden; für sie exportiert oder löscht ein Admin.
  → `app/privacy/account_routes.py`, `app/auth/reauth.py`, `app/auth/oidc.py`
- **Datenexport** (Art. 15/20; Kontoseite, für Admins pro Konto in der Nutzerverwaltung): ZIP mit
  Kontodaten, Aufträgen, noch gespeicherten Transkripten und den Audit-Einträgen, die das Konto
  ausgelöst hat, plus den Admin-Aktionen am Konto ohne Admin-Identität. Nie enthalten:
  Passwort-Hash, TOTP-Secret, Originalaufnahmen, Daten anderer Konten. Bei fehlgeschlagenen
  Anmeldungen und Sperren fehlen IP-Adresse und User-Agent (`network_data_withheld`), weil sie von
  Dritten stammen können, die die E-Mail-Adresse eingegeben haben. Zwei Schritte, damit ein
  fremder Link keinen Export auslöst (das Session-Cookie reist bei `SameSite=Lax` mit): `POST`
  (Session + CSRF) zählt das Stundenlimit (5 je Konto, 30 je Admin) und gibt ein zufälliges,
  einmaliges Token für 60 s aus (Redis speichert nur dessen SHA-256); `GET` mit diesem Token und
  derselben Anmeldung liefert das Archiv (`Cache-Control: no-store`). Das Archiv entsteht beim
  Senden (kein Temp-File, höchstens ein Transkript im Speicher; Transkripte über 256 MiB werden
  nur aufgelistet). Audit `data_exported` mit Anzahlen (Admin: mit `target`).
  → `app/privacy/export.py`, `app/privacy/account_routes.py`, `app/admin/routes.py`
- **Per-User-Quoten** (Admins ausgenommen): max. unerledigte Jobs (`MAX_ACTIVE_JOBS_PER_USER`,
  schon bei `POST /uploads` geprüft), Stundenfenster für Uploads/Jobs (`UPLOAD_RATE_PER_HOUR`,
  `JOB_RATE_PER_HOUR`), `batch_size`-Cap (`USER_MAX_BATCH_SIZE`).
  → `app/jobs/routes.py`, `app/security/ratelimit.py`

## Job-Zuverlässigkeit

- `task_acks_late` + `reject_on_worker_lost`, kooperatives Cancel-Flag (Redis), Soft/Hard-Timeouts,
  Idempotenz-Key, **kein Auto-Retry bei CUDA-OOM**, VRAM-Cleanup zwischen Jobs.
  → `app/transcription/celery_app.py`, `tasks.py`
- `visibility_timeout` über dem harten Zeitlimit, Lease je Job mit Heartbeat: Ein erneut zugestellter
  Auftrag startet nicht doppelt, solange ein lebender Worker ihn bearbeitet; laufende Jobs ohne
  Worker zeigen nach spätestens 2 min `whisperx_jobs_stuck` und `app.manage stuck-jobs`
  (`--fail` setzt sie sofort auf „fehlgeschlagen“). → `app/transcription/lease.py`
- Hängende Jobs (nie eingereiht, Broker-Nachricht verloren, Worker abgestürzt) setzt der
  Wartungsdienst auf „fehlgeschlagen“: `pending` nach 1 h, `queued` nach 7 Tagen, `running` nach
  dem harten Zeitlimit plus 1 h. Sie belegen danach kein Job-Kontingent mehr und halten keine
  Kontolöschung auf. → `app/privacy/retention.py`

## Infrastruktur

- **Netz-Segmentierung**: `data` (`internal: true`, kein Internet) trägt Postgres, Redis, MinIO,
  Keycloak, Prometheus und den Wartungsdienst (`maintenance`, nur in diesem Netz). `public` ist ein normales Bridge-Netz mit ausgehendem Zugang für Caddy,
  API und Worker (ACME, Modell-Downloads, IdP, HIBP, SMTP, die optionale Update-Prüfung). Host-Ports veröffentlicht nur Caddy
  (`CADDY_HTTP_PORT`/`CADDY_HTTPS_PORT`, Default 80/443, ohne `CADDY_BIND_ADDRESS` auf allen
  Schnittstellen); hinter einem äußeren Proxy `CADDY_BIND_ADDRESS=127.0.0.1` setzen (Docker-Ports
  umgehen die Host-Firewall). Über Caddy erreichbar sind außerdem die gebündelte Keycloak in beiden
  Modi (Multihost: eigene Site, Subpath: `/<BASE_SEG>/auth`) und die S3-API nur im Multihost-Modus.
  Eine Egress-Allowlist gibt es nicht. → `docker-compose.yml`, `caddy/`
- **Telemetrie der ML-Bibliotheken aus**: pyannote.audio 4.0.7 sendet standardmäßig
  Nutzungsmetriken an `otel.pyannote.ai`; beide Worker setzen `PYANNOTE_METRICS_ENABLED=false`,
  `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` und `DO_NOT_TRACK=1` (Compose und als
  Vorgabe im Code). → `app/transcription/__init__.py`
- **Version nur für Admins**: `GET /api/admin/system` (`require_admin`) meldet Version und Build
  (`backend/app/REVISION`, von `git archive` geschrieben); `/api/branding` und der Footer nennen
  beides nicht, und `/api/docs` und `/api/openapi.json`, die die Version tragen, sind in Prod aus.
  Anonymen Besuchern nennt die App selbst die laufende Version so nicht.
  → `app/admin/system_routes.py`, `app/version.py`
- **Update-Prüfung** (optional, `UPDATE_CHECK=true`, Default aus): nur wenn ein Admin die
  Administration öffnet, höchstens einmal am Tag (nach einem Fehler einmal pro Stunde, immer nur
  eine Abfrage zugleich), fragt die API `api.github.com` nach den Tags von `UPDATE_CHECK_REPO` (beim
  Start als `owner/name` geprüft): HTTPS, Timeout 5 s, keine Weiterleitungen, keine Zugangsdaten
  oder Cookies, ein allgemeiner User-Agent, die Antwort bei 1 MiB abgeschnitten. Verwendet werden
  nur einfache Release-Tags (`v1.2.3`), und jeder angezeigte Link entsteht aus dem Repository und
  einem solchen Tag, nie aus der Antwort; ein Fehler zeigt „Prüfung fehlgeschlagen“ und
  protokolliert nichts von der Antwort. → `app/admin/update_check.py`, `app/config.py`
- **Edge (Caddy)**: `admin off`; Body-Limits 10 MB für `/api/*`, `MAX_UPLOAD_SIZE` für die S3-Site
  bzw. `/api/uploads/blob`; Body-Idle-Timeouts 5 min (Multi-GB-Uploads); im Subpath-Modus
  Request-Header bis 64 KiB (geteilter Host). `/api/metrics` → `404`; die API prüft dort keine
  Anmeldung, Prometheus scrapt sie im internen Netz. Logs (Access-Log und Handler-Fehler) als JSON
  ohne Query-Strings (OIDC `code`/`state`, presigned Signaturen, Upload-Keys) und ohne Request- und
  Response-Header, Client-IPs auf `/24` bzw. `/48` gekürzt; `scripts/test-caddy-log-redaction.sh`
  prüft das in der CI.
  Auf der S3-Site (Multihost) `/minio/*` (Admin-, Health- und Metrics-API von MinIO) → `403`,
  auch in Groß-, Prozent- und Punkt-Segment-Schreibweise; ebenso `403` für Unsigned-Trailer-Uploads
  (`X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER`, als Header oder Query) und S3
  Select (`?select`, `?select-type`), und MinIOs eigene `X-Minio-*`-Header entfernt Caddy vor der
  Weitergabe (Gegenmaßnahmen zu offenen MinIO-Advisories, siehe „Bekannte Einschränkungen“);
  `scripts/test-s3-minio-block.sh` prüft das in der CI.
- **Objektspeicher mit Least Privilege**: api, migrate, maintenance und Worker nutzen einen
  Bucket-gebundenen MinIO-Service-User (Policy `skriptor-app`: Objekte in `uploads`/`transcripts`
  lesen, schreiben, löschen, deren Lifecycle lesen, setzen und entfernen; kein Admin-API, keine
  anderen Buckets, kein Anlegen oder Löschen von Buckets, keine Bucket-Policies). Die
  Root-Zugangsdaten mounten nur `minio` und `minio-init`; Presigned-URLs tragen die Access-Key-ID
  des Service-Users. `minio-init` legt nur Buckets, Service-User und Policy an (keine
  Lifecycle-Regeln), bricht bei jedem Fehler ab (api, maintenance und Worker starten dann nicht),
  entsperrt keinen vom Betreiber gesperrten Service-User und verweigert einen, der mehr als
  `skriptor-app` hat (weitere Policies, Gruppen). Root-Zugangsdaten und App-Keys erhält `mc` über
  stdin, nicht über die Kommandozeile.
  → `docker-compose.yml` (`minio-init`), `backend/tests/test_minio_service_user.py`
- **Gebündelte Keycloak** (Profil `keycloak`): Admin-Konsole/-API und Master-Realm → `403` außer für
  `KC_ADMIN_ALLOW` (Default `private_ranges`), Pfade mit `;` → `400` (sonst Umgehung über
  Pfadparameter); `scripts/test-kc-admin-block.sh` prüft das in der CI. Die Sperre braucht wie die
  Per-IP-Login-Limits die echte Client-IP an Caddy. Erscheinen Clients mit einer privaten
  Gateway-Adresse (äußerer Proxy ohne passendes `TRUSTED_PROXIES`, Dockers Userland-Proxy z. B. bei
  IPv6 oder unter Docker Desktop), lässt der Default `private_ranges` alle durch; dann
  `KC_ADMIN_ALLOW` auf die konkreten Admin-Netze setzen. Das Realm erlaubt keine
  Selbstregistrierung und aktiviert den Brute-Force-Schutz (temporäre Sperre ab 10 Fehlversuchen,
  1 bis 15 min); für `master` und bereits importierte Realms per `kcadm.sh` (OPERATIONS.md,
  „Gebündelte Keycloak härten“). Der Client `skriptor` bekommt per Scope-Mapping nur die
  Realm-Rollen `skriptor-admin` und `skriptor-user` ins Access-Token (*Full Scope Allowed* aus,
  ab Keycloak 26.8 veraltet); bereits importierte Realms stellt derselbe Abschnitt um.
- **SMTP-TLS** (optionale Benachrichtigungen: Fertig-Mails des Workers, Freigabe-Mails der API):
  STARTTLS und implizites TLS mit `ssl.create_default_context()`, also Zertifikatskette gegen die
  System-CAs des Images, Hostname gegen `SMTP_HOST`, TLS ab 1.2. smtplibs eigener Default prüft
  weder das eine noch das andere. Ohne STARTTLS-Angebot des Servers bricht der Versand ab;
  Zugangsdaten gehen nur über die geprüfte Verbindung. → `app/notifications.py`, OPERATIONS.md
  („E-Mail-Benachrichtigungen“)
- **Container-Härtung**: alle Dienste `no-new-privileges`, `cap_drop: ALL` und Log-Rotation; Images,
  die als root starten, bekommen nur die Capabilities ihres Entrypoints zurück (Caddy
  `NET_BIND_SERVICE`, Postgres/Keycloak-DB/Redis für Datenverzeichnis und Nutzerwechsel, `pg-backup`
  `DAC_OVERRIDE`; Matrix: OPERATIONS.md, „Container-Härtung“). App-Container (api, migrate,
  maintenance, Worker) non-root (uid 10001); Redis, Postgres und Keycloak-DB wechseln nach dem Start
  zu ihrem Dienstnutzer. `read_only`-Rootfs für alle Dienste außer Keycloak (GPU-Worker abschaltbar
  per `WORKER_GPU_READ_ONLY`), `/tmp` bzw. das Postgres-Socket-Verzeichnis als tmpfs; api,
  maintenance und Worker `init: true`. Healthchecks: Postgres, Keycloak-DB, Redis, Keycloak, API
  (Liveness), maintenance (Heartbeat), MinIO, Worker (Heartbeat-Datei) und Caddy (eigene Site
  `:8099`, nur auf dem Loopback des Containers, Admin-API bleibt aus; OPERATIONS.md, „Health /
  Betrieb“). Ressourcenlimits für api, maintenance und Worker per `.env` (GPU-Speicher opt-in),
  feste PID-Limits für die übrigen Dauerdienste (OPERATIONS.md, „Ressourcenlimits“).
- **Docker-Secrets** (`/run/secrets`, `*_FILE`) für App-Schlüssel und alle Zugangsdaten von
  Postgres, Redis, MinIO, OIDC und Keycloak; nichts Sensibles in Images. `HF_TOKEN` und
  `SMTP_PASSWORD` wahlweise als Secret-Datei (`secrets/hf_token`, `secrets/smtp_password`) oder aus
  `.env` (siehe Restrisiken); der Token erreicht nur die Worker, das SMTP-Passwort Worker und API.
  Redis mit `requirepass` + `protected-mode` + deaktivierten Destruktiv-Kommandos; sein Healthcheck
  übergibt das Passwort per `REDISCLI_AUTH` statt `-a`, also nicht in der Prozessliste des Hosts;
  Postgres scram-sha-256.
- **DB-Rechte** (optional, `POSTGRES_APP_USER`): api, maintenance und Worker verbinden sich als
  Rolle mit reinen Zeilenrechten (`SELECT`/`INSERT`/`UPDATE`/`DELETE`; kein DDL, kein `TRUNCATE`,
  kein Superuser, z. B. kein `COPY … TO PROGRAM`) und erhalten das Owner-Passwort nicht; nur
  `migrate` und `pg-backup` nutzen den Owner. `migrate` setzt Rolle und Rechte nach jedem Upgrade
  neu. Ohne die Variable bleibt es beim gemeinsamen Owner-Konto (OPERATIONS.md, „Eingeschränkte
  DB-Rolle“). → `app/db_roles.py`, `alembic/env.py`, `docker-compose.yml`
- **Prod-Fail-Fast**: Mit `ENVIRONMENT=prod` starten api, migrate, Worker und `app.manage` nicht bei
  `app_secret_key` < 32 Zeichen, leeren/Platzhalter-Passwörtern bzw. MinIO-Schlüsseln,
  `COOKIE_SECURE=false` oder (mit `OIDC_ENABLED=true`) dem früher mitgelieferten, öffentlich
  bekannten Dev-Client-Secret; die Meldung nennt nur Feldnamen. `/api/docs` und `/api/openapi.json`
  sind dann aus.
  → `app/config.py`, `app/main.py`
- **Audit-Log** (eigene Transaktion, zusätzlich als Logzeile) für lokale Anmeldung (Erfolg,
  Fehlschlag mit Grund, Sperre), Logout, Passwortänderung, 2FA an/aus und Kontolöschung (auch
  falsche Passwörter und Codes dabei: `reauth_failure`; 2FA auch per CLI `reset-totp`, dort ohne
  Logzeile), SSO-Login und -Provisionierung, Anlegen von Konten (`user_created`: Bootstrap,
  `create-admin`, SSO), Rollen-/Statuswechsel durch Admins (auch per `create-admin`, `via: cli`),
  Datenexporte (`data_exported`), Downloads fremder Transkripte durch Admins
  (`foreign_artifact_accessed`) und Job-Ereignisse. Mit Client-IP (optional nur das Netz,
  `AUDIT_TRUNCATE_IP`), User-Agent und Request-ID (der vom Client steuerbare `X-Request-ID` nur,
  wenn er genau einmal kommt und ID-förmig ist: 8–64 Zeichen aus `A-Za-z0-9._:-`; sonst eine
  zufällige UUID; alle Einträge eines Requests tragen dieselbe); E-Mail-Adressen nur als
  pseudonyme Referenz `email_ref` (HMAC-SHA256 mit eigenem HKDF-Schlüssel aus `app_secret_key`;
  `app.manage audit-ref --email …` findet die Einträge), nie Passwörter/Session-IDs/CSRF/TOTP.
  Die Logzeile enthält weder IP noch User-Agent. Migration `0006` hat ältere Einträge mit
  Klartext-Adresse umgestellt. Lücken: „Bekannte Einschränkungen“.
  → `app/audit.py`, `app/security/pseudonym.py`
- **Logs ohne personenbezogene Daten**: kein uvicorn-Access-Log (Client-IP, volle URL mit Query);
  stattdessen eine Zeile je Anfrage mit Routen-Vorlage, Status und Dauer. Benachrichtigungen
  loggen keinen Empfänger. → `app/request_log.py`, `app/logging_config.py`

## Lieferkette

- **Images**: Fremd- und Basis-Images als `name:tag@sha256:…` (Multi-Arch-Index-Digest) in Compose
  und `FROM`-Zeilen, ebenso das BuildKit-Frontend (`# syntax=` in `backend/Dockerfile`); die CI
  (`scripts/check-image-pins.py`) lehnt Fremd-Images ohne Digest ab, auch in `COPY --from` und `RUN
  --mount=…,from=…` und ohne Tag oder Registry-Pfad (`redis`), denn als Build-Stage gilt nur ein
  Name, den ein vorheriges `FROM … AS` deklariert (ob Tag und Digest zusammenpassen, prüft sie
  nicht). Aktualisieren und Rückweg: OPERATIONS.md, „Image-Pinning“. Auch die CI startet
  Fremd-Images nur per Digest (Caddy und Prometheus nimmt sie aus `docker-compose.yml`, den
  BuildKit-Daemon der Image-Builds pinnt `ci.yml`). Einzige Ausnahme: Der wöchentliche und der
  manuelle Lauf prüfen die Caddyfiles zusätzlich mit dem ungepinnten `caddy:2-alpine`, als
  Frühwarnung vor Dependabots Anhebung (Caddyfiles nur lesend eingehängt, ohne Secrets); Pushes
  und Pull Requests nutzen nur das gepinnte Image.
- **Python**: Die Basis-Schicht (API-Image, Basis des CPU-Workers) kommt aus
  `backend/requirements.lock` (vollständiger Baum, nur Wheels, `pip --require-hashes`). Die CI lässt
  im Lock nur Pins, Hashes und Kommentare zu, prüft die Pins gegen `pyproject.toml` und jeden Hash
  gegen PyPI und testet mit genau diesen Versionen; der API-Build scheitert an einem veralteten
  Lock (`pip check`). Die Laufzeit-Images von API und CPU-Worker enthalten kein pip (das GPU-Image
  behält das pip der NGC-Basis). Die Hashes des GPU-Locks (`requirements-gpu.lock`) prüft die CI
  ebenfalls gegen PyPI; das GPU-Image baut sie nicht. Auch ihre eigenen Python-Werkzeuge
  installiert die CI nur mit Hashes und nur als Wheels: ruff, pytest und testcontainers samt
  Abhängigkeiten aus `backend/requirements-dev.lock` (der Basis-Lock plus die Dev-Werkzeuge, ohne
  das Projekt selbst zu bauen), pip-audit und die SAST-Werkzeuge aus `ci/requirements-*.txt`
  (`make lock-ci`: nur Releases, die mindestens 7 Tage alt sind; jüngere Pins lehnt die CI ab).
  Alle diese Locks prüft der Job `locks`, bevor ein anderer Job aus ihnen installiert: pip befolgt
  Optionszeilen wie `--extra-index-url`, und der Code eines installierten Pakets läuft im Job. Der
  Branch-Schutz muss auch `locks` verlangen, denn einen übersprungenen Job meldet GitHub als
  erfolgreich. Dependabot kompiliert die `.txt` in `ci/` mit pip-compile statt mit uvs
  universeller Auflösung; auf dem Branch eines solchen PRs deshalb `make lock-ci` ausführen.
- **Frontend**: Image und CI installieren per `npm ci --ignore-scripts` genau den Baum aus
  `package-lock.json`, ohne Lifecycle-Skripte der Abhängigkeiten.
- **GPU-Image**: Basis per `NGC_TAG` + `NGC_DIGEST`; den CTranslate2-Quell-Tag prüft die CI für die
  Werte aus `.env.example`/`.env.subpath.example` gegen den geprüften Commit (der Build selbst nicht;
  manuelle Prüfung: docs/de/GPU.md).
- **Scans** (bei Push auf `main`, Pull Requests und wöchentlich): pip-audit über beide Locks
  (`requirements.lock`, `requirements-gpu.lock`; beim GPU-Lock ignoriert es genau die Advisories
  von Pillow und transformers aus der Übersicht unter „Bekannte Einschränkungen“, jeweils nur,
  solange der Lock die betroffene Version pinnt), `npm audit` über den ganzen Frontend-Baum samt
  Dev-Abhängigkeiten (ab `moderate`; läuft auch, wenn ein pip-audit-Schritt fehlschlug), Trivy über
  api-, CPU-Worker-, Frontend-, Backup- und MinIO-Image sowie das PostgreSQL-Image (HIGH/CRITICAL
  mit Fix; api, Frontend, Backup und MinIO blockierend, Worker und PostgreSQL nur berichtend), gitleaks über die gesamte Git-Historie (Fehlalarme stehen mit Fingerprint und
  Begründung in `.gitleaksignore`). Die CLIs von Trivy und gitleaks lädt die CI aus dem Release und
  prüft sie gegen einen gepinnten SHA-256; Trivy nimmt weder sein Programm noch seine Datenbank aus
  dem Actions-Cache, in den Code eines früheren Laufs hätte schreiben können. Trivy prüft die
  Go-Module von Programmen nicht, die ein Alpine-Paket installiert (MinIO-Server und -Client, age):
  Diese Gates decken nur die Alpine-Pakete selbst ab. Von den Fremd-Images aus Compose scannt die CI
  nur PostgreSQL, und zwar den Digest, den docker-compose.yml pinnt; Redis, Caddy, Prometheus und
  Keycloak scannt sie nicht. Ihre offenen Findings stehen unter „Bekannte Einschränkungen“. Die CI läuft mit
  `contents: read` und per SHA gepinnten Actions, jeder Job mit Zeitlimit; ein neuer Push auf
  einen Pull Request bricht dessen älteren Lauf ab (Läufe auf `main`, wöchentliche und manuelle
  nie). Auch der Pages-Workflow (`.github/workflows/pages.yml`), der die Projekt-Website
  veröffentlicht, gibt dem Token standardmäßig keine Rechte: Sein Build-Job liest das
  Repository und die Pages-Einstellungen (`contents: read`, `pages: read`), nur sein
  Deploy-Job bekommt `pages: write` und `id-token: write`. Dependabot schlägt wöchentlich
  Updates vor (frühestens 7 Tage nach Erscheinen,
  Minor/Patch je Ökosystem gebündelt); Majors bleiben Handarbeit. In einem öffentlichen
  Repository schaltet GitHub den wöchentlichen Lauf nach 60 Tagen ohne Aktivität stillschweigend
  ab (Workflow-Status `disabled_inactivity`, kein fehlschlagender Lauf). Ohne ihn prüft niemand
  mehr die Images, den GPU-Lock und den CTranslate2-Tag auf neue Advisories (die Dependabot-Alerts
  laufen weiter): monatlich mit `gh workflow list --all` prüfen und mit `gh workflow enable ci.yml`
  wieder einschalten.

## Statische Analyse (SAST)

Der CI-Job `sast` prüft den Quellcode bei jedem Push auf `main`, jedem Pull Request, wöchentlich
und manuell; jedes nicht unterdrückte Finding lässt ihn scheitern. Bandit, Semgrep und zizmor
kommen aus `ci/requirements-sast.txt` (feste Versionen mit Hashes, nur Wheels, nur Releases, die
mindestens 7 Tage alt sind; `make lock-ci`). Dazu prüft ruff im Job `backend` `backend/app` und
`backend/tests` mit den `S`-Regeln (flake8-bandit).

- **Bandit** (Python): `backend/app`, `backend/alembic`, `backend/tests` und `scripts/`, alle
  Prüfungen, jede Schwere und jede Konfidenz (`--severity-level all --confidence-level all`).
  Konfiguration: `[tool.bandit]` in `backend/pyproject.toml`. Ein zweiter Lauf ohne
  Unterdrückungen (`--ignore-nosec`) prüft mit `scripts/check-bandit-suppressions.py`, dass jedes
  `# nosec` genau die Findings seiner eigenen Zeile nennt (siehe „Unterdrückungen“), und
  lässt den Job auch an jeder Datei scheitern, die Bandit nicht prüfen konnte: Eine Datei, die
  sich mit dem Python der CI (3.13) nicht parsen lässt, überginge Bandit sonst ohne Fehler.
- **Semgrep** (Python, TypeScript/React, Dockerfiles, Compose, GitHub Actions, Shell): die
  Registry-Regelsätze `p/python`, `p/fastapi`, `p/react`, `p/typescript`, `p/javascript`,
  `p/dockerfile`, `p/docker-compose`, `p/secrets`, `p/owasp-top-ten`, `p/security-audit` und
  `p/github-actions` über alle versionierten Dateien, die Tests eingeschlossen (`--error`;
  `--metrics=off`: keine Nutzungsdaten an Semgrep; `--max-target-bytes=0`: keine Größengrenze, über
  der Semgrep eine Datei ohne Fehlermeldung überginge). `backend/Dockerfile.gpu` erkennt Semgrep
  wegen der Endung nicht als Dockerfile; dort laufen im ersten Scan nur die sprachunabhängigen
  Regeln, ein zweiter Scan prüft die Datei namentlich mit `p/dockerfile` (ein Test verlangt das
  für jedes Dockerfile, das Semgrep nicht erkennt; es erkennt nur Namen, die auf `Dockerfile`
  oder `dockerfile` enden). `.semgrepignore` nimmt nur erzeugte
  und fremde Inhalte aus (`node_modules/`, Build-Ausgaben, virtuelle Umgebungen); es ersetzt
  Semgreps eingebaute Liste, die Tests übersprungen hätte. Die Registry-Regelsätze sind nicht
  versioniert: Eine neu veröffentlichte Regel kann einen Lauf scheitern lassen, auch den
  wöchentlichen, wie eine neue Trivy-Datenbank; dann das Finding prüfen und beheben oder begründet
  unterdrücken. Semgrep lädt sie bei jedem Lauf von semgrep.dev (HTTPS, ohne Integritäts-Pin); ist
  die Registry nicht erreichbar oder drosselt sie, scheitert der Job, auch für Dependabot-PRs: dann
  den Lauf wiederholen. Ins Repository kopieren lassen sie sich nicht, ihre Lizenz (Semgrep Rules
  License v1.0) erlaubt keine Weitergabe. `--error` scheitert nur an Findings; was Semgrep nicht
  parsen oder prüfen konnte, steht nur als Warnung im Bericht. `scripts/check-semgrep-errors.py`
  liest deshalb die JSON-Berichte beider Scans und lässt den Job an jedem solchen Fehler scheitern,
  außer an der bekannten Lücke: In `backup/restore-probe.sh` überspringt Semgreps Bash-Parser die
  Arithmetik mit Basis-Präfix (`$((10#$days))` in `journal_days`), der Rest der Datei wird geprüft.
  Das Skript vergleicht jeden übersprungenen Bereich, den Semgrep meldet, mit dem Text `10#`;
  überspringt Semgrep in der Datei noch etwas anderes, scheitert der Job.
- **zizmor** (GitHub Actions): `.github/workflows/` und `.github/dependabot.yml`, offline (ohne
  Token und ohne die Online-Audits), Persona `auditor` (alle Audits); jedes Finding, auch ein
  `informational`, lässt den Job scheitern. Konfiguration: `.github/zizmor.yml`.

**Unterdrückungen** stehen an der Fundstelle, mit Regel-ID und Begründung:

- Bandit: `# nosec B603  # <Grund>`, der Grund nach einem zweiten `#`, sonst liest Bandit seine
  Wörter als Test-IDs. Ein `# nosec` gilt nicht nur für seine Zeile, sondern für das ganze Dict
  oder den ganzen Aufruf, der den Wert enthält. Test-IDs, die Bandit nicht kennt, lässt es weg,
  und ein `# nosec` ohne verbliebene ID schaltet alle Tests für alles ab, was es abdeckt. Deshalb steht es in
  der Zeile seines Findings und nennt genau deren Test-IDs, durch Leerzeichen getrennt (aus
  `B603,B607` liest Bandit nur B607); ein unterdrücktes Literal steht in einer kurzen eigenen
  Anweisung, nicht in einem mehrzeiligen Dict oder Aufruf. Ein Finding in einem mehrzeiligen
  String wird in der Zeile unterdrückt, in der der String endet, wenn Bandits Bereich für das
  Finding bis dorthin reicht und davor in diesem Bereich kein anderes `# nosec` steht (Bandit
  liest dort nur das erste). `scripts/check-bandit-suppressions.py` prüft das im Job `sast`
  gegen den Lauf ohne Unterdrückungen und meldet auch ein überflüssiges `# nosec`. B106 meldet je
  Aufruf nur das erste passwortähnliche Argument, B107 je Funktion nur den ersten
  passwortähnlichen Standardwert; beide bekommen deshalb höchstens ein Passwort als Literal
  (`backend/tests/test_sast_suppressions.py`).
- Semgrep: `# nosemgrep: <Regel-ID>` in der Zeile oder als eigene Zeile direkt darüber, mit dem
  Grund im Kommentar davor; in Dockerfiles immer als eigene Zeile, denn ein Kommentar hinter
  `CMD [...]` machte aus der Exec- eine Shell-Form. Semgrep erkennt die Markierung ohne Rücksicht
  auf Groß- und Kleinschreibung, auch als Teil eines längeren Worts und mitten in Prosa, und liest
  Regel-IDs nur direkt dahinter; ohne sie gilt sie für alle Regeln.
  `backend/tests/test_sast_suppressions.py` verlangt deshalb in jeder versionierten Datei genau
  die Form `# nosemgrep: <Regel-ID>`.
- zizmor: `# zizmor: ignore[<Audit>]`.

Zulässig ist das nur für einen geprüften Fehlalarm oder ein hier beschriebenes, akzeptiertes Risiko
(etwa die root-Container unter „Bekannte Einschränkungen“, „Container“): Der Grund sagt, warum die
Stelle nicht ausnutzbar ist („feste argv-Liste, keine Shell“, „Testwert“), und jede neue
Unterdrückung wird im Review geprüft. Ausnahmen per Konfiguration gibt es nur für systematische
Fälle, mit Begründung in der Datei: `assert` (B101) in `backend/tests` (`backend/pyproject.toml`)
und zizmors `anonymous-definition` (`.github/zizmor.yml`: Die Job-IDs sind die Namen der
Statuschecks).

Lokal ausführen: CONTRIBUTING.md, „Static analysis (SAST)“.

**CodeQL** (GitHub Code Scanning): Das öffentliche Repository nutzt das Default Setup von GitHubs
CodeQL, eingerichtet in den Repository-Einstellungen, nicht in einem Workflow: die Sprachen GitHub
Actions, JavaScript/TypeScript und Python mit den Standardabfragen, bei jedem Push auf `main`, bei
Pull Requests auf `main` aus Branches dieses Repositorys (Pull Requests aus Forks überspringt das
Default Setup; ihre Änderungen werden nach dem Merge gescannt) und wöchentlich. Die Ergebnisse
stehen unter Security → Code scanning; die CI-Jobs laden keine eigenen SARIF-Ergebnisse hoch. Jeder
Befund wird behoben oder in GitHub mit schriftlicher Begründung verworfen, nach derselben Regel wie
eine Unterdrückung: nur ein geprüfter Fehlalarm oder ein akzeptiertes Risiko, und die Begründung
sagt, warum die Stelle nicht ausnutzbar ist. Von den ersten Befunden wurde einer behoben: Ein Test
suchte in Audit-Einträgen nach dem Hostnamen `example.com`
(`py/incomplete-url-substring-sanitization`) und sucht jetzt nach `@example.com`; ein Unit-Test
(`backend/tests/test_sast_suppressions.py`) hält Hostnamen aus Teilstring-Prüfungen im Python-Code
heraus. Drei wurden verworfen:

- `py/clear-text-storage-sensitive-data` (won't fix): Mit `--set-password` schreibt der manuelle
  E2E-Test `scripts/e2e_smoke.py` das neue Passwort in das bestehende Docker-Secret
  `secrets/bootstrap_admin_password`, das es bestimmungsgemäß im Klartext enthält.
- `py/clear-text-logging-sensitive-data` (won't fix): `make create-admin` gibt ein im selben Lauf
  erzeugtes Passwort einmal im Terminal des Betreibers aus, nicht in ein Log, als einzigen Weg zum
  Betreiber, und das Konto muss es bei der ersten Anmeldung ändern.
- `py/weak-sensitive-data-hashing` (false positive): Die HIBP-Prüfung
  (`backend/app/security/hibp.py`) nutzt SHA-1, weil die Range-API von Pwned Passwords nach dem
  SHA-1-Hash sucht; nur die ersten 5 Hex-Zeichen verlassen den Prozess, und gespeicherte Passwörter
  nutzen Argon2id.

## Bekannte Einschränkungen

- **Gebündelte Keycloak** läuft im Produktionsmodus (`start --optimized`, vorgebautes Image aus
  `keycloak/Dockerfile`, `KC_HOSTNAME_STRICT`), aber als einzelner Knoten ohne Cluster
  (`KC_CACHE=local`). Das mitgelieferte Realm ist ein Dev-Realm
  (Callbacks auf `app.localhost`, Demo-Nutzer `sso-admin` mit Admin-Rolle und `sso-user`; Secret und
  Demo-Passwort füllt Keycloak beim **ersten** Import aus `secrets/`). `scripts/patch-keycloak-realm.py`
  erzeugt ein eigenes Realm (Callbacks ersetzt, Demo-Nutzer entfernt; `--keep-demo-users` behält sie
  mit dem Demo-Passwort als SSO-Passwort). Importierte Realms werden nie aktualisiert. Für
  Produktion: externe Keycloak (OPERATIONS.md).
- **Früheres Dev-Client-Secret**: `keycloak/realm-skriptor.json` lieferte früher das
  OIDC-Client-Secret `dev-whisperx-oidc-secret-please-change` mit; es ist öffentlich bekannt. Steht es noch in
  `secrets/oidc_client_secret`, warnt `make secrets`, und `scripts/patch-keycloak-realm.py` schreibt
  dort ein neues Zufalls-Secret hinein. Ein bereits importiertes Realm behält das alte Secret, bis es
  am Client in Keycloak geändert wird (Admin-Konsole oder `kcadm.sh`). `ENVIRONMENT=prod` mit
  `OIDC_ENABLED=true` startet mit dem alten Wert nicht.
- **SSO-Rollen und -Sessions**: Die Rolle übernimmt die App nur beim SSO-Login, nicht beim Refresh;
  wer im IdP die Admin-Rolle verliert, bleibt bis zum nächsten SSO-Login Admin (Session bis 24 h),
  daher im IdP auch seine Sessions beenden. Logout oder Sperre im IdP beenden die App-Session erst
  mit Ablauf des Access-Tokens (kein Backchannel-Logout).
- **TOTP-2FA** wird auch für Admins nicht erzwungen (kein Schalter); keine Recovery-Codes und kein
  Reset per UI. Bei Verlust des Faktors schaltet nur jemand mit Shell-Zugriff auf den api-Container
  die 2FA ab (`app.manage reset-totp`); bestehende Sessions des Kontos bleiben dabei gültig. Für
  SSO-Konten gilt die MFA-Richtlinie des IdP (das mitgelieferte Realm verlangt keine).
- **Keine nahtlose Rotation von `app_secret_key`**: CSRF-, TOTP- und `email_ref`-Schlüssel sind
  getrennte HKDF-Subkeys desselben Master-Schlüssels. Ein neuer Master-Schlüssel macht gespeicherte
  2FA-Secrets unlesbar (diese Konten können sich nicht mehr anmelden) und die CSRF-Tokens offener
  Sitzungen ungültig, und die `email_ref` älterer Audit-Einträge lassen sich keiner Adresse mehr
  zuordnen (`audit-ref`); ein Umschlüsseln ist nicht vorgesehen. Die Notfall-Rotation (RUNBOOKS.md,
  „Secrets rotieren“) schaltet deshalb die 2FA aller Konten ab und beendet alle Sitzungen. Der
  Lese-Fallback für TOTP-Secrets vor der Schlüsseltrennung bleibt im Code.
- **Mandantentrennung nur in der Anwendung**: keine Postgres-Row-Level-Security. Ohne
  `POSTGRES_APP_USER` (Default) nutzen API, Wartungsdienst, Worker und Migrationen ein gemeinsames
  DB-Konto (`POSTGRES_USER`, im Postgres-Image Superuser); Codeausführung in der api oder im Worker
  (der fremde Mediendateien dekodiert) reicht dann bis zu DDL und `COPY … TO PROGRAM` im
  Postgres-Container. Auch mit der eingeschränkten Rolle können api, Wartungsdienst und Worker alle
  App-Daten lesen und ändern, einschließlich Rollen und Audit-Log (das brauchen Löschläufe und
  Pseudonymisierung).
- **Subpath-Modus = geteilte Origin**: Skriptor teilt sich die Origin mit allen Apps hinter demselben
  äußeren Proxy-Host; `Path=`, Origin-Allowlist, CORS und `SameSite` trennen diese Apps nicht.
  Skript-Code einer Nachbar-App (oder eine XSS darin) kann im Namen angemeldeter Nutzer handeln.
  Nur vertrauenswürdige Apps auf dieselbe Origin legen, sonst Multihost-Modus.
- **Gezielte Kontosperre**: Wer eine E-Mail-Adresse kennt, kann das lokale Konto mit 10
  Fehlversuchen für 15 min sperren (Entsperren: `app.manage unlock --email …`). Die Sperre gilt
  auch für Passwortänderung und 2FA an/aus in laufenden Sessions; diese bleiben aber gültig.
- **Lockout bei parallelen Versuchen**: Der Sperrstatus wird vor der Passwort- bzw. Code-Prüfung
  gelesen, ein Fehlversuch erst danach gezählt (Login wie Prüfungen in der Session). Versuche, die
  beim Erreichen der Schwelle schon laufen, werden noch entschieden; wer parallel aus vielen
  IP-Adressen rät, kommt so um einige Versuche über die Schwelle hinaus.
- **Audit-Lücken**: nicht auditiert werden `unlock`, beim SSO-Login übernommene Rollenwechsel,
  abgelehnte SSO-Logins, Per-IP-Limit-Treffer, Uploads, Downloads eigener Transkripte und das
  Ansehen fremder Aufträge in Liste und Metadaten durch Admins (Dateiname, Status). Jeder Abruf
  eines fremden Transkripts durch Admins wird dagegen protokolliert (`foreign_artifact_accessed`),
  der Download ebenso wie die Vorschau auf der Auftragsseite, die das Transkript automatisch lädt. Von den abgelehnten SSO-Logins
  protokolliert der Callback nur den eines deaktivierten Kontos (`login_failure`); dieses bekommt
  keine Session. `audit_events` werden nach `audit_days` gelöscht, IP-Adresse und User-Agent darin
  nach `audit_network_days`, aber nur im Aufbewahrungsmodus `on` (nach einem Update erst nach der
  Aktivierung durch einen Admin).
- **Objektspeicher**: API, migrate, maintenance und Worker teilen sich einen MinIO-Service-User mit
  denselben Rechten (keine Trennung je Dienst, z. B. bräuchte der Worker keine Lifecycle-Rechte);
  Presigned-URLs enthalten seine Access-Key-ID, nicht das Secret. Im Multihost-Modus ist die S3-API
  öffentlich und nur per Signatur geschützt. Presigned Upload-URLs sind bis zum Ablauf (1 h)
  mehrfach beschreibbar (im Proxy-Modus nur einmal): Ein erneuter PUT nach dem Löschen der
  Originalaufnahme legt sie wieder an, bis der Löschlauf sie als verwaistes Objekt entfernt (nach
  24 h); parallele Proxy-Uploads und der Speicher pro Nutzer sind nicht begrenzt (nur die
  Stundenlimits).
- **Container**: Als root im Container, aber ohne Capabilities außer den in OPERATIONS.md
  („Container-Härtung“) genannten, laufen Caddy, MinIO, `minio-init`, der Backup-Dienst
  `pg-backup` (liest das Volume `erasurejournal` nur lesend; `restore-probe` bekommt in seinem
  einmaligen Container zusätzlich `CHOWN`, `SETUID` und `SETGID`) und der einmalige Kopierjob
  `frontend` (Images ohne `USER`; bei MinIO und `minio-init` ersetzt `sh -c` den Entrypoint).
  Außer Caddy selbst verarbeitet von ihnen nur MinIO Anfragen aus dem Internet (über Caddy die
  S3-API im Multihost-Modus, siehe „Objektspeicher“), und das ungepflegte MinIO-Release hat
  offene Advisories: Eine Lücke im Server liefe als root, ohne Capabilities, mit
  read-only-Rootfs und nur im internen Netz `data`. Ein fester Nutzer für MinIO ist offen; er
  braucht eine Migration der Eigentümer im Volume `miniodata` und einen Rückweg dafür.
  Ohne root laufen api, migrate, maintenance und Worker (`USER app`, uid 10001), Redis (der
  Entrypoint wechselt zu uid 999), Postgres und Keycloak-DB (der Entrypoint wechselt zum Nutzer
  `postgres`), Keycloak (uid 1000) und Prometheus (`nobody`). Keycloak hat kein `read_only`-Rootfs
  (im Produktionsmodus noch nicht read-only geprüft). Den read-only-Betrieb des GPU-Workers kann die CI nicht
  prüfen (Rückfall `WORKER_GPU_READ_ONLY=false`); sein Image enthält die Compiler-Toolchain
  (torch.compile/Triton), und die CI kann es weder bauen noch scannen. Postgres, Redis, MinIO und
  Keycloak haben kein Speicherlimit. Prometheus hat keinen Healthcheck; ein
  `unhealthy` Container wird nicht automatisch neu gestartet. `/api/readyz` ist wie `/api/healthz`
  ohne Anmeldung erreichbar und meldet je Dienst nur `ok` oder den Fehlertyp.
- **GPU-Speicher bei Unified Memory**: GPU-Allokationen zählen nach Berichten nicht zum
  cgroup-Limit; dort begrenzen nur `MAX_AUDIO_SECONDS`, `WHISPERX_BATCH_SIZE` (Worker-Default),
  `USER_MAX_BATCH_SIZE`, die Quoten und ein Job pro Worker den Speicherbedarf.
- **Ein Host, keine Hochverfügbarkeit**: Postgres, Redis und MinIO laufen je einmal ohne
  Replikation. Backups (Profil `backup`) sichern App-Datenbank, Bucket `transcripts` und
  optional die Keycloak-DB, mit age verschlüsselt, nach `./backups/` auf **demselben Host**; eine
  Kopie außer Haus richtet der Betreiber selbst ein. Nicht gesichert werden der Bucket `uploads`,
  Redis und `secrets/` (ohne `app_secret_key` sind die TOTP-Secrets eines Restores unlesbar). Der
  Backup-Dienst liest den Bucket mit dem MinIO-Service-User der App (dessen Rechte auch Schreiben
  und Löschen in beiden Buckets umfassen); wer den privaten age-Schlüssel hat, kann alle Backups
  lesen. Während eines Laufs liegt die Kopie des Buckets unverschlüsselt im Container, auf einem
  tmpfs (Arbeitsspeicher), nach einem harten Abbruch bis zum Stopp des Containers.
  Gelöschte Daten bleiben in der Regel bis zu `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS` in den
  Sätzen (Standard 14 Tage; die Admin-Oberfläche zeigt das Fenster und warnt, wenn es das
  Audit-Protokoll überdauert), bei andauernd ausfallenden Teilen eines Satzes länger (die
  `BACKUP_KEEP` neuesten vollständigen Sätze bleiben). Geht das Volume `erasurejournal` zusammen
  mit `pgdata` verloren, enthält die unverschlüsselte Kopie des Löschjournals in `./backups` (nur
  mit Profil `backup`) alle Löschungen bis auf die der letzten 5 Minuten (während eines
  Backup-Laufs bis zu dessen Dump der App-Datenbank).
- **Verschlüsselung ruhender Daten**: nur das TOTP-Secret (Fernet) und die Sätze des Profils
  `backup` (age). Postgres, MinIO, Redis und Logs liegen im Klartext auf dem Host;
  Datenträgerverschlüsselung ist Sache des Betreibers ([PRIVACY.md](PRIVACY.md),
  Abschnitt 6).
- **Lieferkette**: Nicht gehasht, transitive Versionen löst der Build auf: torch (`TORCH_SPEC`) und
  der `[worker]`-Stack im CPU-Worker (gegen diesen torch aufgelöst, whisperx ohne Abhängigkeiten;
  ein `pip check` im Build prüft nur, dass alles zusammenpasst), im GPU-Image die
  Basis-Abhängigkeiten aus `pyproject.toml` (die ML-Schicht installiert es dagegen gehasht und ohne
  Auflösung aus `backend/requirements-gpu.lock`; dessen aktueller Stand mit urllib3 2.8.1 wurde am
  2026-12-21 auf der Zielhardware geprüft, Alignment und Diarization eingeschlossen, siehe GPU.md),
  überall das Build-Backend setuptools.
  Dependabot und GitHub-Alerts lesen die beiden Locks nicht; transitive Pins bewegen sich nur mit
  `make lock UV_ARGS=--upgrade` (Rhythmus: CONTRIBUTING.md). pip-audit prüft die beiden Locks, nicht
  die Pakete, die der CPU-Worker beim Build auflöst, und nicht die übrigen Pakete des NGC-Images.
  apt-Pakete, NLTK-Daten und Modellgewichte (beim ersten Gebrauch vom HF-Hub) sind nicht versions-
  bzw. prüfsummengepinnt; `backend/Dockerfile`, `frontend/Dockerfile`, `backup/Dockerfile` und
  `minio/Dockerfile` spielen beim Build die Debian- bzw. Alpine-Sicherheitsupdates ein (`apt-get
  upgrade`, `apk upgrade`), `backup/Dockerfile` installiert zudem `age` und den MinIO-Client,
  `minio/Dockerfile` MinIO-Server und -Client aus Alpine; diese Schichten hängen also vom Stand der
  Paketquellen ab und sind nicht bitgenau reproduzierbar. Die CI baut sie bei jedem Lauf neu
  (`OS_UPGRADE_CACHE_BUST`), lokal bleiben sie im Build-Cache, bis ein neuer Wert in der `.env` oder
  `--no-cache` sie erneuert ([OPERATIONS.md](OPERATIONS.md), „Sicherheitsupdates beim Neubau“); das
  GPU-Basisimage, das BuildKit-Frontend (`# syntax=` in `backend/Dockerfile`, Dependabot liest die
  Zeile nicht), torch und der ML-Stack werden von Hand aktualisiert.
- **MinIO ohne Upstream**: Das Projekt ist archiviert, und seine Images `minio/minio` und `minio/mc`
  lassen sich nicht mehr laden (Docker Hub: „repository does not exist“); Fixes nach Oktober 2025
  gibt es nur im kommerziellen Nachfolger. Skriptor baut deshalb `skriptor/minio`
  (`minio/Dockerfile`) aus den Alpine-3.25-Paketen `minio` (RELEASE.2025-10-15T17-29-55Z, der letzte
  Community-Stand; behebt GHSA-jjjj-jwhf-8rgr, CVE-2025-62506, hoch: Rechteausweitung über
  Session-Policies) und `minio-client` (`mcli`, als `mc` verlinkt), unverändert und mit Go 1.27.3
  gebaut. Diesen Weg haben wir gewählt, weil er den Code-Stand von MinIO kaum ändert und dem Muster
  von `backup/` folgt; ein Wechsel auf einen gepflegten S3-Server (oder einen gepflegten Fork)
  bleibt offen, er würde auch die Lücken ohne Fix schließen. Offen für diesen Stand:
  GHSA-xh8f-g2qw-gcm7 (mittel, Pfad-Traversal in der internen Storage-REST-API, behoben erst in
  einem Quellstand von April 2026, den kein Community-Release enthält) und ohne Fix
  GHSA-9c4q-hq6p-c237 und GHSA-hv4r-mvr4-25vw (hoch, Schreiben von Objekten ohne gültige Signatur
  über Unsigned-Trailer-Uploads), GHSA-3rh2-v3gr-35p9 (hoch, SSE-Metadaten über Replikations-Header)
  und GHSA-h749-fxx7-pwpg (hoch, Speicher-DoS über S3 Select). Im Multihost-Modus ist die S3-API
  über Caddy öffentlich (Presigned-PUT); jede Presigned-URL enthält die Access-Key-ID des
  Service-Users, also kennt sie jeder angemeldete Nutzer. Caddy weist dort deshalb ab, was diese
  Lücken auslöst und Skriptor nie sendet (die Umgehungen aus den Advisories selbst): Uploads mit
  `X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER` (GHSA-9c4q-hq6p-c237,
  GHSA-hv4r-mvr4-25vw), S3 Select (`?select`, `?select-type`; GHSA-h749-fxx7-pwpg), und es entfernt
  alle `X-Minio-*`-Header, darunter die Replikations-Header (GHSA-3rh2-v3gr-35p9).
  GHSA-xh8f-g2qw-gcm7 betrifft die interne Storage-REST-API unter `/minio/` (dort `403`) und braucht
  zudem das Root-JWT. Aus dem internen Netz (api, Worker, `minio-init`, Backup) bleiben die Lücken
  erreichbar; im Subpath-Modus (`STORAGE_PROXY_MODE=true`) erreicht nur dieses Netz MinIO. Die
  kritischen GHSA-5cx5-wh4m-82fh (OIDC) und GHSA-jv87-32hw-hh99 (LDAP) betreffen Skriptor nicht,
  MinIO läuft hier ohne OIDC und LDAP. Die Go-Module, mit denen Alpine MinIO baut (Stand des
  Releases), haben bekannte Advisories, die Trivy nicht meldet, weil ein Alpine-Paket die Programme
  installiert: im Server rund 20 Module (die Zahl hängt vom Scanner ab), u. a. golang.org/x/crypto 0.37.0, golang.org/x/net 0.39.0,
  google.golang.org/grpc 1.72.0, go-jose v4.1.0 und das OpenTelemetry-SDK 1.35.0, im Client (`mcli`,
  ebenso im Backup-Image) 8 Module, u. a. x/crypto 0.40.0, x/net 0.42.0 und grpc 1.71.0 (darunter
  das kritische GHSA-p77j-4mvh-x3m3, das gRPC-Server betrifft; `mcli` ist nur Client), dazu
  die Advisories der Standardbibliothek von Go 1.27.3: GO-2026-6859 (behoben in Go 1.27.4) sowie
  GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051 und GO-2026-7052 (behoben in
  Go 1.27.5). Alpine 3.25 hat Go 1.27.4 seit 2026-11-13 und Go 1.27.5 seit 2026-12-09, hat die
  beiden Pakete seit Go 1.27.3 aber nicht neu gebaut (Stand 2026-12-19). Sie schließen sich erst mit
  einem neuen Alpine-Build (dann `OS_UPGRADE_CACHE_BUST` neu setzen) oder mit dem Wechsel des
  S3-Servers.
- **Pakete des NGC-Basisimages (GPU-Worker)**: Das NGC-Image bringt Werkzeuge mit, die der Worker
  nie importiert und die im Container kein Prozess startet (er startet nur Celery): Jupyter
  (jupyter-server, jupyterlab, notebook, nbconvert, mistune, tornado, bleach, soupsieve), black,
  pytest, werkzeug (TensorBoard), onnx, uv, pip, setuptools, wheel, fonttools, pygments und
  flash-attn. Für ihre Versionen sind Advisories bekannt, teils ohne Fix (mistune
  GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn
  GHSA-7g5w-pq96-8c5w). `requirements-gpu.lock` ersetzt die Pakete, die der Worker lädt (urllib3,
  certifi, anyio, filelock, fsspec, requests, protobuf, Pillow und msgpack, das kombu beim Start
  importiert, obwohl Celery hier nur JSON annimmt); die übrigen anzuheben oder zu entfernen ändert
  die NGC-Schicht und gehört zur nächsten Prüfung auf der Spark. Sein urllib3 ist 2.8.1 wie in der
  API und im CPU-Worker und schließt damit GHSA-3964-798m-7ccq, GHSA-8qhf-47q9-4g2j,
  GHSA-rhw4-jf8v-p749 und GHSA-c576-wqhc-7pm8. 2.8.1 wurde am 2026-12-21 übernommen, vor Ablauf der
  Karenz von 7 Tagen (veröffentlicht am 2026-12-15), auf Entscheidung des Maintainers, weil zwei der
  hohen Advisories hier erreichbar sind: GHSA-3964-798m-7ccq und GHSA-8qhf-47q9-4g2j (eine negative
  Chunk-Größe oder eine gzip-Antwort aus mehreren Teilen ließ einen gestreamten Lesevorgang
  unbegrenzt puffern oder seine Daten wiederholen, bis der Speicher ausging), und der Worker liest
  das Audio darüber aus MinIO. Das NGC-torch 2.9.0a0 hat ebenfalls bekannte Advisories (behoben in
  torch 2.9.0 bis 2.13, PYSEC-2026-139 ohne Fix; der Worker lädt nur Modelle aus ihren üblichen
  Quellen und kompiliert kein TorchScript); ein neueres torch braucht ein neues NGC-Image, das auf
  der Hardware geprüft ist (docs/de/GPU.md). Die CI kann das GPU-Image weder bauen noch scannen.
- **Pillow und transformers (GPU- und CPU-Worker)** (Stand 2026-12-22): Zwei Advisories, die kein
  Weg in Skriptor erreicht, bleiben in beiden Workern offen. Der GPU-Lock pinnt Pillow 13.0.0 und
  transformers 5.24.1; der CPU-Worker bekommt dieselben Versionen (Pillow ungepinnt über
  pyannote.audio und matplotlib, transformers über den Pin in `[worker]`). Pillow:
  GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, mittel; Pillow stuft es als niedrig ein): Eine
  Ganzzahl-Division oder ein Modulo von `INT32_MIN` durch `-1` in `ImageMath` auf einem Bild im
  Modus `I` lässt den Prozess abstürzen (SIGFPE). Betroffen sind alle Releases bis 13.0.0; der Fix
  ist upstream gemergt, aber noch in keinem Release. Nur `PIL.ImageMath` lädt das betroffene
  C-Modul, und weder Skriptor noch eine Bibliothek des Worker-Stacks ruft es auf; der Worker nimmt
  nur Audio an (ffprobe weist eine Datei ohne Audiospur ab, ffmpeg dekodiert sie). transformers:
  GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808, hoch): Der optionale HTTP-Server `transformers serve`
  ignoriert seinen `force_model`-Pin bei `/load_model` und `/v1/audio/transcriptions`, sodass ein
  Client jedes Modell laden kann (Codeausführung nur mit `trust_remote_code`). Nichts startet
  `transformers serve`: Beide Worker führen nur Celery aus und veröffentlichen keine Ports, und das
  api-Image hat kein transformers. 5.25.0 behebt es, braucht aber das neue Paket `kernels`, das
  `from_pretrained` standardmäßig nutzt; da das GPU-Image seinen Lock mit `--no-deps` installiert,
  würde ein bloßes Anheben das Wort-Alignment stillschweigend überspringen (`align_skipped`), und
  zwar für jede Sprache, deren Alignment-Modell ein Wav2Vec2-Modell von Hugging Face ist (alle außer
  en, fr, de, es und it). Das pip-audit der CI ignoriert beide Advisories für den GPU-Lock,
  jeweils nur, solange der Lock die betroffene Version pinnt; die Pakete, die der CPU-Worker beim
  Build auflöst, prüft es nicht, und dessen Trivy-Scan blockiert nie (er berichtet nur, und nur
  Findings mit Fix). Schließen: transformers 5.25.0 oder neuer mit `kernels` und `tomlkit` im Lock
  (und `USE_HUB_KERNELS=NO`), auf der Spark geprüft, dann ein Release; Pillow 13.1.0, sobald es
  erschienen und 7 Tage alt ist, ebenfalls auf der Spark geprüft, dann ein Release (der CPU-Worker,
  der Pillow beim Build auflöst, nimmt es mit seinem nächsten Build). Jedes Anheben entfernt die
  zugehörige Ausnahme aus der CI.
- **Fremd-Images aus Compose** (Stand 2026-12-19): Die CI scannt nur das PostgreSQL-Image (nur
  berichtend, am gepinnten Digest), Dependabot und GitHub-Alerts sehen ihre Pakete nicht. Gepinnt ist jeweils der neueste Digest ihres Tags, der
  älter als 7 Tage ist (die Karenz, die auch Dependabot einhält), außer bei PostgreSQL und Keycloak,
  beide am 2026-12-19 übernommen, vor Ablauf der Karenz: der Digest von PostgreSQL vom 2026-12-16 (der
  neuere Digest des Tags vom 2026-12-17 unterscheidet sich nur im riscv64-Image) und Keycloak 26.8.3
  vom 2026-12-15. Was offen ist, schließt erst ein
  neuer Upstream-Build oder ein eigener Neubau.
  - **Caddy** `caddy:2.11.9-alpine@sha256:003a9780…`, der einzige Dienst mit Host-Ports: Das
    Caddy-Binary ist mit Go 1.27.3 gebaut und hat GO-2026-6859 (CVE-2026-97054): Laut Advisory kann
    ein Wettlauf im `MaxBytesReader` von `net/http` den HTTP/1-Server abstürzen lassen, und
    `request_body max_size` setzt diesen Reader auf der S3-Site und für `/api/*` ein, beide aus
    dem Internet erreichbar, ein Client aus dem Internet kann Caddy also zum Absturz bringen (Docker startet es neu, `restart: unless-stopped`; laufende
    Uploads brechen ab). Wie `minio` und `mcli` fehlen dem Binary zudem die Fixes der Standardbibliothek von
    Go 1.27.5 (GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052:
    net/http, mime/multipart, encoding/json). Dazu golang.org/x/net 0.60.0 (CVE-2026-78661, GO-2026-6860, GO-2026-6866),
    klauspost/compress 1.20.1 (GO-2026-6865), OpenTelemetry 1.46.0 (GO-2026-6974, GO-2026-6975),
    go-jose v3.0.5 (GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4) und im
    Alpine-3.24.4-Basisimage noch nicht eingespielte Updates: OpenSSL 3.5.10 (CVE-2026-107494,
    CVE-2026-124709), busybox bis 1.37.0-r35 (das Image hat 1.37.0-r31: CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755), zlib 1.4, zstd, apk-tools.
    Von diesen busybox-CVEs sind die beiden in `wget` (CVE-2025-60876, CVE-2026-124747) nicht
    erreichbar: busybox-`wget` ruft nur der Compose-Healthcheck auf, mit der festen URL
    `http://127.0.0.1:8099/` (HTTP ohne TLS) auf dem Loopback des Containers selbst; diese Site
    antwortet ohne Weiterleitung mit `ok` (keine URL von außen, keine Steuerzeichen, kein FTP).
    Ein Caddy 2.11.10 oder ein neu gebautes Image gibt es nicht (letzter Build
    2026-11-13). Ein selbst gebautes Caddy (offizielles Builder-Image mit Go 1.27.5 und `xcaddy`,
    darauf `apk upgrade` wie in `backup/`) würde das beheben, ersetzt aber das Upstream-Binary
    des Ingress und ist nicht umgesetzt; bis dahin kommt der Fix mit dem nächsten Caddy-Release
    oder Neubau über Dependabot.
  - **PostgreSQL** `postgres:17.12-alpine@sha256:af0fdbc8…` (Dienste `postgres` und
    `keycloak-db`, Basis von `backup/Dockerfile`, Testcontainer in `backend/tests/conftest.py`; die
    CI scannt es, nur berichtend): der Upstream-Neubau des Tags vom 2026-12-16, auf Alpine 3.25.1.
    PostgreSQL bleibt 17.12; ICU 78.1 → 78.3 ändert keine Collation, die die Datenbanken nutzen
    (sie nutzen den Standard-Provider libc, der unter musl keine Collation-Version hat). Die Neubauten
    vom 2026-12-08 und 2026-12-16 haben die Alpine-Findings der früheren Digests geschlossen:
    OpenSSL 3.5.10 (CVE-2026-107494, CVE-2026-124709 u. a.), busybox 1.38.0-r9 (CVE-2026-140044),
    libxml2 2.13.9-r5 und krb5 1.22.4 (CVE-2026-131917, CVE-2026-131918, CVE-2026-137717,
    CVE-2026-138338, CVE-2026-144713, CVE-2026-144714, CVE-2026-144716, drei davon laut NVD hoch).
    Offen bleiben, Stand 2026-12-19 (SBOM des Images gegen die Sicherheitsdatenbank von Alpine
    geprüft; was Trivy meldet, zeigt der CI-Scan; für OpenSSL 3.5.10 ist dort nichts offen):
    busybox 1.38.0-r9 fehlen die Fixes von 1.38.0-r10 bis 1.38.0-r13: CVE-2026-38753
    (Use-after-free in `awk`, Denial of Service durch ein präpariertes AWK-Skript), CVE-2026-38755
    (Absturz der `ash` durch ein präpariertes Skript, das Funktionsaufrufe ohne Grenze
    verschachtelt), CVE-2025-60876 (`wget` übernimmt Steuerzeichen einer URL unverändert in die
    Anfrage, eine präparierte URL kann so Header einschleusen) und CVE-2026-124747 (Heap-Überlauf,
    wenn `wget` einen FTP-Download von einem bösartigen Server fortsetzt). Die Dienste führen kein
    AWK- oder Shell-Skript von außen aus und rufen `wget` nie auf. krb5 1.22.4 fehlt der Fix von
    1.22.5 (CVE-2026-155441, veröffentlicht am 2026-12-19: Ein authentifizierter Client kann kadmind
    bei einer Passwortänderung einen ungültigen Zeiger freigeben lassen); das Image betreibt kein
    kadmind, und beide Dienste authentifizieren Clients aus dem Netz mit Passwörtern
    (`scram-sha-256`), nicht mit Kerberos. `gosu` 1.20 ist
    mit Go 1.24.6 gebaut (u. a. das kritische CVE-2025-68121, insgesamt rund 60 Advisories der
    Standardbibliothek); es läuft nur im Entrypoint, um von root zum Nutzer `postgres` zu wechseln,
    und verarbeitet keine Eingaben von außen. Beide Dienste hängen nur am internen Netz `data`. Ein
    neueres busybox oder krb5 steckt noch in keinem Build des Tags; gosu bleibt offen, bis ein
    gosu-Release mit neuerem Go erscheint.
    `skriptor/backup` spielt die Alpine-Updates selbst
    ein und entfernt gosu.
  - **Redis** `redis:7.4.12-alpine@sha256:7f7d30b7…` (Alpine 3.22.8, gebaut 2026-11-12): Es fehlen
    OpenSSL 3.5.10 (CVE-2026-107494, CVE-2026-124709), die busybox-Fixes bis 1.37.0-r24 (das Image
    hat 1.37.0-r20: CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876,
    CVE-2026-124747, CVE-2026-38755) und zlib 1.4. Ein Redis 7.4.13 oder einen neueren Build gibt
    es nicht. Redis hängt nur am internen Netz `data` und verlangt ein Passwort. Schließen: neuer
    Upstream-Build über Dependabot oder ein dünnes Image `FROM <Pin>` mit `apk upgrade` wie
    `backup/`.
  - **Keycloak** `quay.io/keycloak/keycloak:26.8.3-0@sha256:d4b6ba7b…` (Profil `keycloak`): Keycloak
    26.8.3 (Image vom 2026-12-15) behebt 23 Keycloak-Advisories, darunter CVE-2026-127227 (kritisch:
    Kontoübernahme nach einer Anmeldung über einen IdP; der mitgelieferte Realm hat keinen) und
    CVE-2026-112206 (Speichererschöpfung ohne Anmeldung über den PAR-Endpunkt, den Caddy
    durchreicht). Seine Bibliotheken schließen mit Guava 33.7.2-jre aus der BOM von Quarkus 3.40.2
    GHSA-xxph-c9ww-hj94 (CVE-2026-102554) sowie die Advisories von jackson-databind 2.21.7, dem
    PostgreSQL-JDBC-Treiber 42.7.13, ASM 9.10.1 und Vert.x 4.5.35 (CHANGELOG); der MariaDB-Treiber
    3.5.11 schließt GHSA-fhx5-2xqw-2cgm, GHSA-h599-m3w5-9m7x, GHSA-grfq-r75j-rw9x,
    GHSA-4jq2-8v3c-97w8 und GHSA-wfxr-v78w-p49r von 3.5.10, einem Treiber, den Keycloak hier nicht nutzt, da `keycloak-db`
    PostgreSQL ist (`KC_DB=postgres`). Seine RHEL-Pakete sind die des Neubaus 26.8.2-5 (2026-12-14):
    Gegenüber 26.8.2-4 ändert sich nur glibc, auf 2.34-290.el9_9.2 (RHSA-2026:110819,
    CVE-2026-136270), und sqlite-libs behält den Fix 3.34.1-12.el9_9 (aus der Paketdatenbank des
    Images gelesen). Wie jede neue Keycloak-Version migriert es beim ersten Start die Realm-Daten;
    zurück zu 26.8.2 geht es nur mit dem vorher gezogenen Dump (OPERATIONS.md, „Image-Pinning“).
    OpenJDK CVE-2026-91403 (Zwischen-CA-Zertifikate von eMudhra mit schwachen Schlüsseln galten
    weiter als vertrauenswürdig) ist in diesem Image geschlossen: Das OpenJDK von RHEL hat keinen
    eigenen CA-Speicher, sondern nutzt den Systemspeicher aus ca-certificates, und das Image hat
    ca-certificates 2026.2.92_v9.0.319-90.3.el9_8 (RHSA-2026:88459, CVE-2026-114406), das die
    Stamm-CAs dieser Zwischen-CAs entfernt. Red Hat behebt das Problem für das OpenJDK von RHEL mit
    diesem Update und stuft java-21-openjdk in RHEL 9 für CVE-2026-91403 als „Will not fix“ ein,
    java-21-openjdk-headless 21.0.13.1.2-1.2.el9 im Image bleibt also, wie es ist. Weiter offen:
    RHEL-9-Pakete, für die Red Hat noch keinen Fix hat. Clair von quay.io hat 26.8.3 noch nicht
    gescannt; für 26.8.2-5, das dieselben Pakete hat, führt es pcre2 10.40-7.el9_8 mit drei hohen
    Findings (CVE-2026-89161, CVE-2026-86145, CVE-2026-103111) sowie mittlere und niedrige in glibc,
    libgcc, sqlite-libs, coreutils, sed, ncurses und zlib. Nur libselinux bindet pcre2 ein, und
    coreutils, findutils und sed nutzen libselinux; das Startskript `kc.sh` ruft sie nur mit seiner
    eigenen Befehlszeile und seinen Einstellungen auf, und die Java-Laufzeit hängt von keiner der
    beiden Bibliotheken ab. Ebenfalls weiter offen, wie in 26.8.2: OpenTelemetry API 1.62.0
    (GHSA-ccrj-gw8r-854m, mittel: quadratische CPU-Zeit beim Parsen eines W3C-Headers `tracestate`;
    behoben in 1.67.0). Das Tracing von Keycloak ist eine Build-Option, die keycloak/Dockerfile auf
    ihrem Standard lässt, also aus.
  - **Prometheus** `prom/prometheus:v3.13.7@sha256:51c6c8c4…` (nur Profil `observability`, nur
    internes Netz): Wie 3.13.6 ist dieses Release mit Go 1.26.11 gebaut, ihm fehlen also die Fixes
    von Go 1.26.12 (GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; die
    letzten beiden auch in golang.org/x/net 0.62.0). Seine Modulliste enthält außerdem
    go-openapi/swag/yamlutils 0.26.0 (GHSA-hwp8-w8pv-xq8f: YAML-Aliase werden ohne Grenze
    expandiert); YAML liest Prometheus nur aus den beiden eingebundenen Dateien. Ein 3.13-Release
    mit diesen Fixes gibt es noch nicht; Dependabot schlägt das nächste Patch-Release vor. 3.13.6
    wurde übersprungen: Es existiert nur als `v3.13.6-distroless`, dessen Index jede Plattform als
    `linux/amd64` ausweist; arm64-Hosts können es daher nicht ziehen.
  - **Backup-Image** (`skriptor/backup`, wie seine PostgreSQL-Basis auf Alpine 3.25): `age` 1.4.0
    aus Alpine ist mit Go 1.27.4 gebaut und enthält golang.org/x/crypto 0.55.0 (GO-2026-6354,
    GO-2026-6355: DoS über SSH-Kanäle; age liest nur SSH-Schlüssel, öffnet aber keine
    SSH-Verbindung) sowie die Advisories der Standardbibliothek, die Go 1.27.5 behebt
    (GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052: net/http,
    mime/multipart, encoding/json; age öffnet keine Netzwerkverbindung und verarbeitet nur die
    Daten des Backups selbst). `mcli` ist dasselbe Paket wie in `skriptor/minio` (siehe „MinIO ohne
    Upstream“), mit Go 1.27.3 gebaut: Ihm fehlen dieselben Fixes der Standardbibliothek und zudem
    der von GO-2026-6859 (behoben in Go 1.27.4). Neuere Pakete hat Alpine 3.25 nicht (Stand
    2026-12-19). Trivy meldet beides nicht (Alpine-Pakete), das blockierende Gate des Images
    ist also grün, ohne dass diese Programme frei von Advisories sind. `skriptor/frontend`,
    `skriptor/minio` und dieses Image spielen beim Bauen die Alpine-Updates ein (`apk upgrade`).
    Auf amd64 (dafür baut die CI) bekommen sie busybox 1.38.0-r13, das die vier CVEs des
    1.38.0-r9 ihrer Basisimages behebt; auf arm64 bekommen sie weiter busybox 1.38.0-r9, weil
    Alpine seinen aarch64-Paketindex für 3.25 seit 2026-12-15 nicht aktualisiert hat (Stand
    2026-12-19). Von den dreien ruft nur `skriptor/minio` busybox-`wget` auf: in seinem
    Compose-Healthcheck, mit der festen URL `http://127.0.0.1:9000/minio/health/live` (HTTP ohne
    TLS) auf dem Loopback des Containers selbst; die beiden `wget`-CVEs (CVE-2025-60876,
    CVE-2026-124747) sind daher auf arm64 nicht erreichbar. Die Basis dieses Images hat bereits krb5
    1.22.4; auf amd64 bekommt es zudem krb5 1.22.5 (CVE-2026-155441, siehe PostgreSQL), auf arm64
    noch nicht. Ein Neubau mit neuem `OS_UPGRADE_CACHE_BUST` holt die busybox- und krb5-Fixes,
    sobald der Index sie hat.
- **Debian-Pakete ohne Fix im CPU-Worker**: Für Pakete aus Debian 13 (trixie) gibt es Findings
  ohne Fix, darunter ffmpeg/libav*-CVEs, die Debian für trixie zurückstellt (kein DSA), und
  CVE-2026-6653 in libxml2 sowie mehrere HIGH-Findings. Das Trivy-Gate übergeht Findings ohne Fix
  absichtlich (`--ignore-unfixed`; der Worker-Scan ist ohnehin nur berichtend), und Dependabot und
  GitHub-Alerts sehen Debian-Pakete nicht. ffmpeg dekodiert die hochgeladenen Dateien fremder
  Nutzer; der Worker begrenzt das (`-t`, `-fs` und ein Timeout,
  `app/transcription/pipeline.py`) und läuft ohne root (uid 10001), ohne Capabilities, mit
  `no-new-privileges` und read-only Rootfs. Schließen: Sobald trixie-security einen Fix bringt,
  holt ihn ein Neubau mit neuem `OS_UPGRADE_CACHE_BUST` ([OPERATIONS.md](OPERATIONS.md),
  „Sicherheitsupdates beim Neubau“); die CI baut so bei jedem Lauf. So schließt sich das kritische
  CVE-2026-135736 in ffmpeg/libav* 7:7.1.5-0+deb13u1: DSA-6684-1 (2026-12-05) hat es in
  7:7.1.6-0+deb13u1 behoben.
- **Abhängigkeiten der SAST-Werkzeuge** (`ci/requirements-sast.txt`, nur im CI-Job `sast`):
  Semgrep 1.189.0 pinnt `mcp==1.29.0` und `wcmatch~=8.3`, und für
  beide gibt es Advisories. mcp (GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23,
  GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv): Lücken im OAuth-Client, in der
  Bearer-Prüfung, den HTTP-Transporten und den Sitzungen des MCP-Servers; `semgrep scan` startet
  weder einen MCP-Server noch einen MCP-Client. wcmatch 8.5.2 (GHSA-53pm-wgxf-c6qf):
  polynomielle Laufzeit beim Abgleich eines präparierten Dateinamens mit Mustern aus mehreren
  `*`; schlimmstenfalls bremst ein solcher Dateiname in einem Pull Request den Job bis zu seinem
  Zeitlimit von 15 Minuten. mcp 1.30.0
  und wcmatch 11.2 schließt erst ein Semgrep-Release, das die Pins lockert; die Alerts werden bis
  dahin mit diesem Grund geschlossen.
- **Abhängigkeiten in den GitHub Actions**: Die per SHA gepinnten Actions bringen npm-Pakete in
  ihren Bundles mit, die weder Dependabot-Alerts noch die Audits der CI sehen (geprüft im gebauten
  `dist/`-Code jeder Action, nicht nur in ihrer Lock-Datei). Jede JavaScript-Action darunter außer
  actions/setup-node v7.2.0 (undici 6.29.1) bündelt ein von GHSA-2m5v-pch6-74hx betroffenes undici
  (hoch: eine Funktion in der `tls`-Option von `Agent`, etwa ein eigenes `checkServerIdentity`,
  geht verloren, Nodes Standardprüfung der Zertifikate bleibt aber aktiv; kein Bundle enthält ein
  eigenes `checkServerIdentity`): actions/checkout v7.0.1 undici 6.27.0, actions/setup-python
  v7.1.0 6.29.0, astral-sh/setup-uv v10.4.2 6.24.1 und 8.11.0, docker/setup-buildx-action v4.4.1
  und docker/build-push-action v7.4.0 6.28.0, im Pages-Workflow außerdem actions/configure-pages
  v6.0.0 5.28.4, actions/deploy-pages v5.0.1 5.28.2 und 6.19.2 sowie actions/upload-artifact
  v7.0.0 6.23.0 (von der Composite-Action actions/upload-pages-artifact aufgerufen). Keine dieser
  Kopien ist aktuell (behoben: 6.29.2 und 8.14.1, vom 2026-12-04), und jede liegt im Bereich
  weiterer undici-Advisories: der in GitHubs Datenbank und, seit 2026-11-05, der
  Repository-Advisories von nodejs/undici, die die Datenbank noch nicht hat. Je Kopie die Zahl aller
  undici-Advisories und die hohen (mittlere und niedrige nur gezählt): 6.29.1 (setup-node) 4, mit
  GHSA-fgj4-8x8v-fqhm und GHSA-5p8q-mfqp-v63m (eine Weiterleitung auf einen anderen Origin prüft das
  Zertifikat gegen den ersten Hostnamen; `EnvHttpProxyAgent` verwirft die TLS-Optionen für das Ziel)
  und GHSA-h5rf-4xrf-76mc (eine präparierte HTTP/1.1-Antwort beendet den Prozess); 6.29.0
  (setup-python) 9, mit diesen dreien und GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm und
  GHSA-xjj6-f33q-929c; 6.27.0 (checkout) 15 und 6.28.0 (Docker-Actions) 12, mit diesen sechs und
  GHSA-rfgv-xxqx-mfg5; 6.24.1 (setup-uv) 17, mit GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm,
  GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q, GHSA-fgj4-8x8v-fqhm und
  GHSA-5p8q-mfqp-v63m; 6.23.0 (upload-artifact) 22 und 6.19.2 (deploy-pages) 24, mit
  GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q,
  GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q, GHSA-fgj4-8x8v-fqhm und
  GHSA-5p8q-mfqp-v63m, 6.23.0 zusätzlich mit GHSA-xjj6-f33q-929c; 5.28.4 (configure-pages) 19 und
  5.28.2 (deploy-pages) 22, mit GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-vxpw-j846-p89q,
  GHSA-v9p9-hfj2-hcw8 und GHSA-vrm6-8vpv-qv8q; 8.11.0 (setup-uv) 25, mit GHSA-2m5v-pch6-74hx,
  GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m,
  GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg, GHSA-mf4q-95qj-5v8f und
  GHSA-w33r-f3gw-3gch. Jede gepinnte JavaScript-Action außer actions/checkout, auch setup-node
  7.2.0, bündelt zudem weitere Pakete
  mit Advisories bis zum Schweregrad hoch, u. a. fast-xml-parser, minimatch, brace-expansion,
  smol-toml, lodash und uuid. Kritische Advisories betreffen zwei Pakete: handlebars 4.7.9 in
  beiden Docker-Actions (GHSA-8r5x-fm3f-whwj, GHSA-p8wg-vrv2-v86f: JavaScript-Injektion über ein
  präpariertes AST-Objekt oder, mit `allowProtoMethodsByDefault`, ein präpariertes Template;
  build-push-action kompiliert ohne diese Option nur die Template-Strings ihrer Inputs `context`
  und `build-contexts`, die aus der Workflow-Datei stammen, und setup-buildx-action kompiliert
  keinen Input) und form-data 4.0.0 in deploy-pages (GHSA-fjxv-7rqg-78g4: vorhersagbare
  Multipart-Boundary). trivy-action ist eine Composite-Action ohne eigenes Bundle, und die
  Actions, die sie aufrufen würde (aquasecurity/setup-trivy, actions/cache), laufen nicht, weil
  die CI `skip-setup-trivy: true` und `cache: false` setzt. Die Actions laufen nur auf
  GitHub-Runnern gegen GitHub und die Paket-Registries: in `ci.yml` mit `contents: read`; in
  `pages.yml` hat der Build-Job zusätzlich `pages: read`, und nur der Deploy-Job hat
  `pages: write` und `id-token: write`, die das Veröffentlichen der Seite braucht. Keine Action
  hat ein neueres Release mit Fixes; die Fixes kommen mit neuen Releases der Actions.

### Übersicht: bekannte, derzeit nicht behebbare Advisories

Stand 2026-12-19, die Zeilen zu Pillow und transformers Stand 2026-12-22; Begründung und
Erreichbarkeit stehen in den Punkten oben. Passende GitHub-Alerts werden mit dem Grund aus dieser
Tabelle geschlossen.

| Komponente | Advisories | Warum offen | Schließt sich mit |
|---|---|---|---|
| MinIO-Server RELEASE.2025-10-15T17-29-55Z (`skriptor/minio`) | GHSA-9c4q-hq6p-c237, GHSA-hv4r-mvr4-25vw, GHSA-3rh2-v3gr-35p9, GHSA-h749-fxx7-pwpg (ohne Fix), GHSA-xh8f-g2qw-gcm7 (Fix in keinem Community-Release) | Projekt archiviert, kein Release mit Fix; im Multihost-Modus weist Caddy die auslösenden Anfragen ab, GHSA-xh8f braucht `/minio/` (dort `403`) und das Root-JWT | Wechsel auf einen gepflegten S3-Server |
| Go-Module der Alpine-Pakete `minio`, `minio-client` (`mcli`), `age` | u. a. golang.org/x/crypto, golang.org/x/net, google.golang.org/grpc (GHSA-p77j-4mvh-x3m3), go-jose v4, OpenTelemetry-SDK; Go 1.27.3 (`minio`, `mcli`): GO-2026-6859, GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; Go 1.27.4 (`age`): dieselben ohne GO-2026-6859 | neueste Pakete in Alpine 3.25, noch nicht mit Go 1.27.5 neu gebaut; Trivy meldet sie nicht | neuer Alpine-Build, dann neues `OS_UPGRADE_CACHE_BUST` |
| Caddy 2.11.9 (`caddy:2.11.9-alpine`) | Go 1.27.3: GO-2026-6859 (CVE-2026-97054), GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; Go-Module: GO-2026-6860, GO-2026-6866, GO-2026-6865, GO-2026-6974, GO-2026-6975, GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4; x/net: CVE-2026-78661; Alpine: CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib | kein Caddy-Release und kein Neubau des Images; selbst gebautes Caddy nicht umgesetzt | Caddy 2.11.10 oder Neubau (Dependabot) |
| PostgreSQL 17.12 (`postgres:17.12-alpine`, `sha256:af0fdbc8…`) | Alpine: busybox CVE-2026-38753, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755; krb5 1.22.4: CVE-2026-155441; gosu (Go 1.24.6): CVE-2025-68121 u. a. | busybox ab 1.38.0-r10 noch in keinem Build; krb5 1.22.5 gibt es erst seit 2026-12-19, noch in keinem Build; gosu ohne neueres Release | busybox und krb5: ein späterer Neubau; gosu: neues gosu-Release |
| Redis 7.4.12 (`redis:7.4.12-alpine`) | Alpine: CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib 1.4 (noch nicht eingespielt) | kein Redis 7.4.13 und kein Neubau | Upstream-Neubau oder eigenes Image mit `apk upgrade` |
| Keycloak 26.8.3 (`26.8.3-0`) | RHEL 9: pcre2 CVE-2026-89161, CVE-2026-86145, CVE-2026-103111 sowie mittlere und niedrige Findings in glibc, libgcc, sqlite-libs, coreutils, sed, ncurses und zlib; OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m) | Red Hat hat noch keine gefixten Pakete; kein Keycloak-Release mit OpenTelemetry 1.67 | Keycloak-Neubau mit gefixten Paketen (Dependabot); Keycloak-Release mit OpenTelemetry 1.67 oder neuer |
| Prometheus 3.13.7 | Go 1.26.11: GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 (die letzten beiden auch in golang.org/x/net 0.62.0); go-openapi/swag GHSA-hwp8-w8pv-xq8f | kein 3.13-Release mit diesen Fixes (Stand 2026-12-19) | nächstes 3.13-Patch-Release (Dependabot) |
| Debian 13 im CPU-Worker | ffmpeg/libav*: CVEs, die Debian für trixie zurückstellt (kein DSA); CVE-2026-6653 (libxml2) und weitere HIGH-Findings ohne Fix | kein Fix in trixie-security | Neubau mit neuem `OS_UPGRADE_CACHE_BUST` nach dem Debian-Fix |
| NGC-torch 2.9.0a0+nv25.10 (GPU-Worker) | GHSA-63cw-57p8-fm3p (CVE-2026-24747), GHSA-qfhq-4f3w-5fph, GHSA-rrmf-rvhw-rf47, GHSA-vgrw-7cvw-pwgx, PYSEC-2026-139 (ohne Fix) | nur mit einem neuen NGC-Image, das auf der Spark geprüft werden muss | NGC-Update mit Hardware-Prüfung |
| Werkzeuge des NGC-Images (GPU-Worker) | u. a. mistune GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn GHSA-7g5w-pq96-8c5w | Teil der NGC-Schicht, vom Worker nie geladen; Entfernen ändert `Dockerfile.gpu` | nächste Prüfung auf der Spark |
| Pillow 13.0.0 (GPU- und CPU-Worker) | GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, ohne Fix) | Fix noch in keinem Release (angekündigt für 13.1.0); betroffen ist nur `ImageMath`, das in den Workern nicht aufgerufen wird; die CI ignoriert es für den GPU-Lock, solange der Lock 13.0.0 pinnt | Pillow 13.1.0, 7 Tage alt, auf der Spark geprüft, und ein Release |
| transformers 5.24.1 (GPU- und CPU-Worker) | GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808) | der Fix in 5.25.0 braucht das neue Paket `kernels`, ohne das das GPU-Image das Alignment für die meisten Sprachen überspringt; betroffen ist nur `transformers serve`, das nirgends gestartet wird; die CI ignoriert es für den GPU-Lock, solange der Lock 5.24.1 pinnt | 5.25.0 oder neuer mit `kernels` im Lock, auf der Spark geprüft, und ein Release |
| whisperx 3.8.7rc1 (Paket-Metadaten) | eine Installation mit Abhängigkeiten zieht torch 2.8.0: GHSA-63cw-57p8-fm3p, GHSA-qfhq-4f3w-5fph, GHSA-vgrw-7cvw-pwgx, GHSA-rrmf-rvhw-rf47 | whisperx pinnt `torch~=2.8.0`, kein Release lockert das; beide Images installieren es mit `--no-deps` (CONTRIBUTING.md) | whisperx-Release mit gelockerten Pins |
| npm-Pakete in den GitHub Actions | undici, hoch (je Kopie im Eintrag): GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q, GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q, GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m, GHSA-h5rf-4xrf-76mc (die letzten drei auch in setup-node 7.2.0), GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg, GHSA-mf4q-95qj-5v8f, GHSA-w33r-f3gw-3gch (undici 8.11.0 in setup-uv), dazu mittlere und niedrige; kritisch: handlebars GHSA-8r5x-fm3f-whwj, GHSA-p8wg-vrv2-v86f (Docker-Actions), form-data GHSA-fjxv-7rqg-78g4 (deploy-pages); weitere Advisories, u. a. für fast-xml-parser, minimatch, brace-expansion, smol-toml, lodash und uuid | keine neueren Action-Releases mit Fix; keine Action übergibt ein eigenes `checkServerIdentity`; handlebars kompiliert nur Template-Strings aus der Workflow-Datei | neue Action-Releases |
| Semgrep-Abhängigkeiten im CI-Job `sast` | mcp: GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23, GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv; wcmatch: GHSA-53pm-wgxf-c6qf | Semgrep 1.189.0 pinnt mcp 1.29.0 und wcmatch 8.x; MCP-Code läuft im Scan nicht, wcmatch bremst schlimmstenfalls den Job | Semgrep-Release mit gelockerten Pins |

## Adversariale Reviews & Restrisiken

Zwei mehrstufige, adversariale Security-Reviews (Find → unabhängige Verifikation) wurden gefahren.
**Runde 1:** 12 bestätigte Findings — alle behoben. **Runde 2** (nach Subpath/Storage-Proxy/OIDC-State):
6 bestätigte Findings — behoben:

- **OIDC-Login-CSRF/Fixation**: State an den Browser gebunden (HttpOnly-State-Cookie, im Callback geprüft).
- **X-Forwarded-For-Spoofing**: Edge-Caddy überschreibt XFF mit echter Client-IP; Subpath-Caddy übernimmt XFF
  nur von `TRUSTED_PROXIES` (Default `private_ranges`, im Betrieb auf das Netz des äußeren Proxys einengen) und
  reicht genau eine Client-IP (`{client_ip}`) an API/Keycloak weiter; der äußere Proxy überschreibt XFF.
- **Upload-Größenlimit (TOCTOU)**: Worker lädt gestreamt mit Byte-Limit und bricht beim Überschreiten ab.
- **TOTP-Replay**: Login-Codes sind einmalig (Redis-Timestep-Tracking).
- **Poison-Pill**: Redelivery-Zähler bricht Endlos-Crash-Loops nach 3 Versuchen ab.
- **GPU-Worker**: `cap_drop: ALL` ergänzt.

**Bewusst akzeptierte Restrisiken (niedrig):**
- **HF-Token und SMTP-Passwort wahlweise via `.env`** statt Docker-Secret — Compose reicht sie
  dann als Umgebungsvariable nur dorthin weiter, wo sie gebraucht werden (sichtbar per
  `docker inspect`; `.env` mit `chmod 600` schützen): den HF-Token an die Worker, das
  SMTP-Passwort an die Worker und die API (Freigabe-Mails im Pilotmodus). migrate und maintenance
  erhalten keines von beiden, die API statt des Tokens nur den Schalter `DIARIZATION_ENABLED`. Ohne
  diese Sichtbarkeit: Werte in `secrets/hf_token` bzw. `secrets/smtp_password` ablegen und die
  Variablen in `.env` leer lassen. Eine leere Umgebungsvariable gilt als nicht gesetzt
  (`env_ignore_empty`), eine nicht-leere hat Vorrang vor der Datei. Mit dem Token in der Datei
  `DIARIZATION_ENABLED=true` setzen, sonst bietet die Oberfläche keine Sprechererkennung an.
  `SMTP_USER` bleibt in `.env`. Der Mailversand ist best-effort und beeinflusst nie das
  Job-Ergebnis; die E-Mails enthalten Status und Link (den Dateinamen nur mit
  `NOTIFY_INCLUDE_FILENAME=true`), keine Transkripte, Zugangsdaten oder Session-Daten, und gehen nur
  an bestätigte Adressen von Konten, die sie nicht abgeschaltet haben (`app/notifications.py`).
- **Redis `CONFIG` aktiviert** — Missbrauch erfordert bereits das Redis-Passwort (Secret, internes Netz).
  Für Prod `rename-command CONFIG ""` (Kommentar in `redis/redis.conf`).
- **`FORWARDED_ALLOW_IPS`** (Default: private Bereiche statt `*`) — uvicorn übernimmt `X-Forwarded-*` nur von
  privaten (Docker-)Peers und wählt die rechteste nicht vertrauenswürdige XFF-Adresse; nur ein bereits
  kompromittierter Container im internen Netz (z. B. Worker) könnte weiterhin direkt spoofen.

## Tests & CI

Backend-Tests (`backend/tests/`, pytest) decken die sicherheitskritische Pure-Logik als Unit-Tests ab
(Passwort-Hashing/-Policy, CSRF-Token, TOTP, Cookie-Scoping/CORS-Ableitung, Prod-Fail-Fast,
OIDC-Rollenfilter, OIDC-Token-Prüfung (Signatur und Algorithmus, `iss`/`aud`/`exp`, Nonce) gegen einen
Test-IdP, Security-Header der App, CSP in den Caddyfiles, Proxy-Header-Vertrauen, Schema-Validierung,
Download-Dateinamen, `ffprobe` und begrenztes Dekodieren, Keycloak-Realm und Caddyfiles, Lock und
Image-Pins, TLS-Prüfung beim Mailversand gegen ein lokales Test-Relay) und prüfen die API als
Integrationstests gegen echtes PostgreSQL 17 + Redis 7 (testcontainers, gepinnte Compose-Images; MinIO
und Celery-Broker als Attrappen): Login/Lockout, Rate-Limits und Entsperr-CLI, CSRF-/Origin-Durchsetzung,
RBAC, Mandantentrennung (IDOR), Admin-Schutzregeln (letzter Admin, Selbstlöschung, SSO-Rollen),
SSO-Provisionierung, SSO-Login von Start bis Logout gegen den Test-IdP (State an den Browser gebunden
und einmalig, PKCE, abgewiesene Tokens, E-Mail-Kollision, Rücksprungpfad, Token-Refresh),
`create-admin`, Quoten, Jobs-API, der Speicher-Proxy (Upload und Download über die API, auch im
Subpfad-Modus) und das Löschen von Jobs und Konten (zwei Phasen, laufende Jobs, Speicherfehler,
Audit-Pseudonymisierung, Redis-Reste; die strikten Löschfunktionen des Speichers als Unit-Tests gegen
einen nachgebildeten MinIO-Client), das Löschjournal (Eintrag je Löschung, Spiegeln und Kürzen der
Datei, Wiederholen nach einem Restore, Migration `0007`), die Rechte der eingeschränkten DB-Rolle
(`POSTGRES_APP_USER`) und den Backup-Dienst (`skriptor-backup` und `restore-probe` gegen Stubs:
Verschlüsselung jeder Datei, Aufbewahrung nach `BACKUP_KEEP` samt vollständiger Sätze, Kopie des
Löschjournals, Abbruch ohne Klartext-Reste, Healthcheck). Ein weiterer Integrationstest startet
das gepinnte Redis-Image mit Kommando und Härtung aus `docker-compose.yml`: Redis läuft als `redis`
ohne Capabilities und übernimmt root-eigene Altdaten. Die Tests decken das Backend (`app/`) und das
Frontend (`src/`) Zeile für Zeile und Verzweigung für Verzweigung ab; die CI scheitert unter 98 %
(Backend, Zeilen und Verzweigungen zusammen) bzw. unter 95 % der Zeilen oder der Verzweigungen
(Frontend). CI (`.github/workflows/ci.yml`): ruff-Lint +
Format, pytest (Unit + Integration) mit den gelockten Versionen, Frontend-Typecheck, Vitest,
Frontend-Build, Compose-Validierung über alle Profile (samt Verdrahtung von `POSTGRES_APP_USER`),
`caddy validate` beider Caddyfiles, `scripts/test-kc-admin-block.sh`,
`scripts/test-caddy-log-redaction.sh`, CTranslate2-Tag-Prüfung sowie die Scans aus „Lieferkette“
und die statische Analyse (Job `sast`, „Statische Analyse (SAST)“).
Der Browser-E2E-Smoke-Test `scripts/e2e_smoke.py` läuft manuell gegen einen laufenden Stack (nicht
in CI).
**Bekannte Einschränkung:** Automatisiert nicht abgedeckt sind der OIDC-Flow gegen eine echte Keycloak
(der Test-IdP stellt echte RS256-Tokens aus, ersetzt aber Keycloak selbst), MinIO/Presigned-URLs, die
Worker-Pipeline und das GPU-Image.
