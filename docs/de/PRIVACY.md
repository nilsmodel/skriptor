[English](../PRIVACY.md) · **Deutsch** · [Français](../fr/PRIVACY.md)

# Datenschutz: Leitfaden für Betreiber

Dieser Leitfaden beschreibt, welche personenbezogenen Daten Skriptor verarbeitet, wo sie liegen,
wann die Anwendung sie löscht und was der Betreiber selbst regeln muss. Er richtet sich an
Betreiber und ihre Datenschutzbeauftragten und dient als Grundlage für das Verzeichnis von
Verarbeitungstätigkeiten, die Datenschutzhinweise und das Lösch- und Sicherheitskonzept.

> **Keine Rechtsberatung.** Skriptor unterstützt Betreiber bei Datenminimierung,
> Speicherbegrenzung und Betroffenenrechten. Ob eine konkrete Installation datenschutzkonform
> betrieben wird, hängt von Zweck, Rechtsgrundlage, Verträgen, Konfiguration und Organisation ab;
> die Verantwortung dafür bleibt beim Betreiber. Wo dieser Leitfaden Rechtsvorschriften nennt,
> sind das Punkte, die zu prüfen sind, keine Bewertungen.

Stand: dieser Leitfaden beschreibt den Code im selben Commit. Einstellungen und Abläufe im Detail:
[OPERATIONS.md](OPERATIONS.md); Sicherheitsmaßnahmen: [SECURITY.md](SECURITY.md); Aufbau und
Datenmodell: [ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Wer ist betroffen?

- **Nutzer** mit Konto (lokal oder per Single Sign-on): Kontodaten, Anmeldungen, Aufträge.
- **Personen in den Aufnahmen**: Wer in einer Aufnahme spricht oder genannt wird, ist von der
  Transkription betroffen, auch ohne Konto. Skriptor kennt diese Personen nicht; ihre Rechte
  (Auskunft, Löschung) kann nur der Betreiber zusammen mit der Person bedienen, die die Aufnahme
  hochgeladen hat.
- **Dritte bei der Anmeldung**: Wer eine fremde E-Mail-Adresse eintippt, hinterlässt IP-Adresse
  und User-Agent im Audit-Protokoll (die Adresse selbst nur als Referenz, siehe unten).
- **Admins**: Ihre Aktionen werden protokolliert.

## 2. Datenlandkarte

Fristen in Tagen; „Modus `on`“ heißt: Die Aufbewahrung ist aktiv (Administration → „Aufbewahrung &
Löschung“). In den Modi Vorschau (`dry_run`) und `off` löscht die Anwendung nichts nach Fristen;
ausdrückliche Löschungen (Konto, Auftrag) laufen in jedem Modus. Die Werte in Klammern sind die
Standardwerte aus `.env.example`.

| Kategorie | Wo | Zweck | Löschung | Einstellung |
|---|---|---|---|---|
| Kontodaten: E-Mail-Adresse, Rolle, Anmeldeart, SSO-Kennung (Issuer, Subject), Anlage, letzte Anmeldung und Aktivität, Status (deaktiviert, Freigabe, Löschung), Benachrichtigungswunsch | PostgreSQL `users` | Anmeldung, Rechte, Zuordnung der Aufträge | Kontolöschung (Admin oder selbst); im Modus `on` Konten ohne Anmeldung nach `inactive_account_days` (aus), nie Admins oder deaktivierte Konten | `RETENTION_INACTIVE_ACCOUNT_DAYS` |
| Passwort-Hash (Argon2id, nur lokale Konten), 2FA-Geheimnis (verschlüsselt) | `users` | Authentifizierung | mit dem Konto; eine nicht bestätigte 2FA-Einrichtung nach 1 Tag (Modus `on`) | – |
| Anzeigename | `users` | nur lokale Konten („Administrator“); für SSO-Konten wird keiner gespeichert | mit dem Konto | – |
| Originalaufnahmen (Audio, Video) | MinIO `uploads/<Konto>/<Upload>/` | Transkription | Modus `on`: sobald der Auftrag endet (Standard); ohne diese Einstellung `media_max_days` (3) nach dem Anlegen des Auftrags. Nie vor dem Ende des Auftrags: Ein Auftrag, der dann noch wartet oder läuft, behält seine Aufnahme bis zu seinem Ende (höchstens 7 Tage Warteschlange plus dreimal das harte Task-Zeitlimit, dann beendet ihn der Wartungsdienst). Lifecycle-Regel als Sicherheitsnetz | `RETENTION_MEDIA_DELETE_ON_COMPLETION`, `RETENTION_MEDIA_MAX_DAYS` |
| Temporäre Kopien der Aufnahmen | API: Volume `apicache` (nur Proxy-Uploads); Worker: `/models/tmp` | Upload, Verarbeitung | nach dem Upload bzw. dem Auftrag; Reste eines abgebrochenen Prozesses beim nächsten Start (API älter als 6 h, Worker älter als Task-Zeitlimit + 1 h) | – |
| Transkripte (Text, Zeitstempel, Sprecherbezeichnungen `SPEAKER_00` …) | MinIO `transcripts/<Konto>/<Auftrag>/`, Tabelle `transcript_artifacts` | Ergebnis für die Nutzer | Modus `on`: `transcript_days` (30) nach Auftragsende; Lifecycle-Regel 7 Tage später | `RETENTION_TRANSCRIPT_DAYS` |
| Auftragseinträge: Dateiname der Aufnahme, Status, Einstellungen, erkannte Sprache, Fehlermeldung, Zeitpunkte | `jobs` | Verwaltung, Anzeige | Dateiname mit den Transkripten; Eintrag nach `job_days` (30) bzw. `failed_job_days` (7) ab Auftragsende (Modus `on`) | `RETENTION_JOB_DAYS`, `RETENTION_FAILED_JOB_DAYS` |
| Audit-Protokoll: Ereignis, Zeit, Konto-UUID, IP-Adresse (voll oder nur Netz), User-Agent, Request-ID, Details (E-Mail-Adressen nur als Referenz `email_ref`) | `audit_events` | Sicherheit, Nachvollziehbarkeit von Admin- und Kontoaktionen | Modus `on`: Eintrag nach `audit_days` (90), IP/User-Agent/Request-ID nach `audit_network_days` (30); bei einer Kontolöschung sofort ohne IP, User-Agent, Request-ID und E-Mail-Referenz | `RETENTION_AUDIT_DAYS`, `RETENTION_AUDIT_NETWORK_DAYS`, `AUDIT_TRUNCATE_IP` |
| Lauf-Protokoll der Aufbewahrung | `retention_runs` | Nachweis der Löschläufe | nur Anzahlen, keine personenbezogenen Daten; 7 Tage bzw. mindestens 90 Tage | – |
| Laufzeit-Einstellungen | `runtime_settings` | Fristen, Pilotmodus, Links zu Datenschutzhinweisen und Impressum | dauerhaft; enthält nur die UUID des Admins der letzten Änderung | – |
| Löschjournal: UUIDs gelöschter Konten und Aufträge, Zeitpunkt | `erasure_journal`, Datei im Volume `erasurejournal`, Kopie `./backups/erasure-journal.jsonl` | Löschungen nach dem Einspielen einer Sicherung wiederholen | Backup-Fenster + 7 Tage (21) | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `ERASURE_JOURNAL_DAYS` |
| Sitzungen: Konto-ID, Anmeldeart, CSRF-Geheimnis, Zeitpunkte, bei SSO die Tokens des Identitätsanbieters und der Anmeldezeitpunkt dort | Redis | Anmeldung | Abmeldung, 8 h ohne Aktivität, spätestens 24 h; Kontolöschung | – |
| Zähler und Marker: Login-Limits je IP-Adresse (1 min, 1 h), Kontosperre unter `lockout:<email_ref>` (15 min), Stundenzähler je Konto, verbrauchte 2FA-Codes, Upload-Marker (1 h), Abbruch-Flags, Export-Token (60 s, nur als Hash) | Redis | Schutz vor Missbrauch, Ablauf | läuft von selbst ab; Kontolöschung entfernt die kontobezogenen | – |
| Warteschlange: Auftrags-ID | Redis (Celery) | Verarbeitung | nach der Verarbeitung; Ergebnis-Einträge nach 1 h | – |
| Container-Logs von API, Worker und Wartungsdienst: je Anfrage Methode, Routen-Vorlage, Status, Dauer; Audit-Zeilen ohne IP-Adresse und User-Agent; Fehlermeldungen. Caddy: je Anfrage Client-IP nur als Netz (`/24` bzw. `/48`), Host, Pfad ohne Query (mit Konto- und Auftrags-UUIDs), Status, Dauer, keine Header; Fehlerzeilen ebenso. Logs von Keycloak, PostgreSQL und MinIO nach deren eigenen Regeln | Docker (`json-file`, 10 MB × 5 je Dienst) | Betrieb, Fehlersuche | nur nach Größe rotiert, keine Frist | `CADDY_LOG_IPV4_PREFIX`, `CADDY_LOG_IPV6_PREFIX` |
| Sicherungen: App-Datenbank (alle Tabellen oben), Bucket `transcripts`, mit `BACKUP_KEYCLOAK_DB=true` die Keycloak-Datenbank | `./backups/*.age` (Profil `backup`, mit age verschlüsselt) | Wiederherstellung | von jeder Art die neuesten `BACKUP_KEEP` (14) Dateien, ein Satz je `BACKUP_INTERVAL_SECONDS` (1 Tag); fallen Teile aus, zusätzlich die `BACKUP_KEEP` neuesten vollständigen Sätze | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `BACKUP_KEYCLOAK_DB` |
| E-Mails: Empfängeradresse, Status, Link; Dateiname nur mit `NOTIFY_INCLUDE_FILENAME=true`; an Admins nur die Zahl offener Freigaben | SMTP-Relay, Postfächer | Fertig-Meldung, Pilotmodus | außerhalb von Skriptor | `SMTP_*`, `NOTIFY_*` |
| Browser: Cookies (Sitzung, CSRF, SSO-Anmeldestatus für 10 min), `localStorage` (`skriptor.theme`, `skriptor.locale`) | Endgerät | Anmeldung, gewählte Darstellung und Sprache | Abmeldung bzw. Ablauf; Einstellungen bis der Nutzer sie löscht | – |
| Konto beim Identitätsanbieter | Keycloak-Datenbank (`kcdata`) oder externer IdP | Single Sign-on | außerhalb von Skriptor, auch nach einer Kontolöschung in Skriptor | – |
| Metriken | `/api/metrics` (nur im internen Netz) | Betrieb | nur Anzahlen (Konten, Aufträge je Status) | – |

Was die Nutzer davon sehen: Die öffentliche Seite **„Aufbewahrungsfristen“** (`/retention`, verlinkt
auf der Anmeldeseite und in der Fußzeile) und die Kontoseite nennen die eingestellten Fristen; die
Auftragsliste und die Auftragsseite zeigen das Löschdatum (nur im Modus `on`). Die Seite gibt die
Fristen wieder, keinen Rechtstext.

## 3. Ausgehende Verbindungen

Skriptor verarbeitet Aufnahmen und Transkripte auf dem eigenen Server; ein externer
Transkriptionsdienst wird nicht verwendet. Die folgenden Verbindungen baut die Anwendung selbst
auf: Modell-Downloads in jeder Installation (beim ersten Gebrauch eines Modells), die übrigen nur,
wenn die jeweilige Funktion eingerichtet ist. Eine
Egress-Allowlist gibt es nicht: API und Worker hängen am Netz `public` mit Internetzugang
([SECURITY.md](SECURITY.md), „Infrastruktur“).

| Ziel | Wann | Was übertragen wird |
|---|---|---|
| Hugging Face Hub, für einzelne Alignment-Modelle `download.pytorch.org` | Worker, beim ersten Gebrauch eines Modells (danach Cache im Volume `modelcache`) | Modellname, IP-Adresse des Servers, für die Sprechererkennung das `HF_TOKEN`; keine Aufnahmen oder Texte |
| Identitätsanbieter (OIDC) | nur mit SSO (`OIDC_ENABLED=true`): API bei jeder SSO-Anmeldung (Token, Schlüssel); Browser bei An- und Abmeldung | übliche OIDC-Parameter; beim Abmelden das ID-Token als `id_token_hint` im Browser |
| SMTP-Relay | optional, wenn `SMTP_HOST` und `SMTP_FROM` gesetzt sind | siehe E-Mails oben |
| Have I Been Pwned (`api.pwnedpasswords.com`) | optional (`HIBP_CHECK_ENABLED=true`), bei einem neuen Passwort | die ersten fünf Zeichen des SHA-1-Hashs |
| GitHub-API (`api.github.com`) | optional (`UPDATE_CHECK=true`, Default aus): die API, wenn ein Admin die Administration öffnet, höchstens einmal am Tag (nach einem Fehler einmal pro Stunde) | IP-Adresse des Servers und das abgefragte Repository (`UPDATE_CHECK_REPO`); keine Nutzerdaten, keine Version, nichts, was die Installation kennzeichnet |
| ACME-Zertifizierungsstelle (z. B. Let's Encrypt) | Caddy, nur wenn statt `tls internal` öffentliche Zertifikate eingerichtet sind | Hostnamen |

Die Telemetrie der ML-Bibliotheken ist abgeschaltet: Beide Worker setzen
`PYANNOTE_METRICS_ENABLED=false`, `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` und
`DO_NOT_TRACK=1` (geprüft am Quelltext der eingesetzten Versionen, siehe
[OPERATIONS.md](OPERATIONS.md), „Datensparsamkeit“). Außerdem setzen sie `USE_HUB_KERNELS=NO`, damit
transformers über die Modelle hinaus keine kompilierten Kernels aus Repositories des Hugging Face
Hub herunterlädt. Der Browser lädt nur Inhalte vom eigenen Server (CSP `default-src 'self'`, keine
externen Schriftarten, keine Analyse-Werkzeuge). Ein eigenes `WHISPERX_DIARIZATION_MODEL` kann
andere Quellen ansprechen; das prüft der Betreiber. Die Administration verlinkt in jedem Fall die
Release-Seite bei GitHub; der Browser öffnet sie erst, wenn ein Admin dem Link folgt
([OPERATIONS.md](OPERATIONS.md), „Version und Update-Prüfung“).

## 4. Aufbewahrung und automatische Löschung

Die Fristen stellen Admins zur Laufzeit ein (oder per `.env` mit `RETENTION_LOCKED=true`); der Dienst
`maintenance` setzt sie stündlich um. Was ein Lauf tut, in welcher Reihenfolge und mit welchen
Schutzregeln (nie Daten unbeendeter Aufträge, Objekte vor Datenbankeinträgen, Vorschau vor dem
ersten Löschen): [OPERATIONS.md](OPERATIONS.md), „Aufbewahrung & Pilotmodus“ und „Wartungsdienst &
Löschläufe“. Nach einem Update auf diese Version löscht eine bestehende Installation erst nach Fristen,
wenn ein Admin die Aufbewahrung aktiviert hat.

**Restkopien.** Auch nach einer Löschung in der Anwendung bleiben Daten an diesen Stellen, bis die
genannte Bedingung eintritt. Diese Zeiträume gehören in das Löschkonzept und, wo nötig, in die
Datenschutzhinweise:

- **Sicherungen** (`./backups`, App-Datenbank und Transkripte, optional die Keycloak-Datenbank):
  bis der letzte Satz vor der Löschung rotiert, in der Regel nach `BACKUP_KEEP` ×
  `BACKUP_INTERVAL_SECONDS` (14 Tage). Fällt ein Teil der Sätze über mehrere Läufe aus (etwa MinIO),
  bleiben ältere vollständige Sätze länger. Die Admin-Oberfläche zeigt das Fenster und warnt, wenn
  es länger ist als das Audit-Protokoll. Kopien an anderen Orten (Offsite) hält der Betreiber selbst
  nach. Originalaufnahmen (Bucket `uploads`) sichert das Profil nicht. Während eines Laufs liegt
  eine unverschlüsselte Kopie der Transkripte im Arbeitsspeicher des Backup-Containers.
- **Unverschlüsselte Dumps außerhalb von `./backups`**, nur wenn der Betreiber sie zieht: vor
  Updates (`backups-pre-update/`, [OPERATIONS.md](OPERATIONS.md), „Updates & Rollback“) und von der
  Datenbank der gebündelten Keycloak (`backups-keycloak/`, [RUNBOOKS.md](RUNBOOKS.md),
  „Wiederherstellung“): bis der Betreiber sie löscht, es gibt keine Rotation. Dumps vor Updates
  nicht länger aufheben als die Images des Stands, von dem sie stammen.
- **Nach einem Restore** sind gelöschte Konten und Aufträge wieder da. Das Löschjournal hält fest,
  was seit dem Dump gelöscht wurde, sofern er nicht älter ist als das Journal (Backup-Fenster plus
  7 Tage; bei einem älteren Satz warnt `restore-probe`); `make erasure-replay` löscht es erneut.
  Das geschieht bewusst nicht automatisch ([OPERATIONS.md](OPERATIONS.md), „Backups“). Umgekehrt
  entfernt der Wartungsdienst die Aufnahmen und Transkripte von Aufträgen, die nach dem Dump
  entstanden sind, als verwaiste Objekte (bei ungewöhnlich vielen erst nach Bestätigung durch den
  Betreiber). Die zeitbasierten Fristen greifen wieder, sobald die eingespielte Datenbank im Modus
  `on` ist.
- **Container-Logs**: nur nach Größe rotiert. API, Worker und Wartungsdienst schreiben weder
  IP-Adressen noch URL-Parameter, E-Mail-Adressen oder Dateinamen hinein: SQL-Fehlermeldungen
  ohne die Parameter der Anfrage, ffmpeg-Fehlerausgaben ohne die Metadaten der Aufnahme. Ausnahme:
  Bei einzelnen Datenbankfehlern nennt schon die Meldung von PostgreSQL den betroffenen Wert (etwa
  eine doppelte E-Mail-Adresse bei einem Eindeutigkeitsfehler); landet ein solcher Fehler im Log,
  steht der Wert darin. Zeilen älterer Versionen
  bleiben, bis Docker sie verdrängt. Andere Dienste können personenbezogene Daten loggen, etwa
  Keycloak (Anmeldeereignisse) oder PostgreSQL in Fehlermeldungen; deren Logs gehören ins
  Löschkonzept.
- **Redis**: Die Persistenz (AOF, Snapshots im Volume `redisdata`) enthält abgelaufene Schlüssel bis
  zum nächsten Neuschreiben; der Wartungsdienst lässt die AOF täglich neu schreiben.
- **PostgreSQL**: Gelöschte oder geänderte Zeilen (etwa entfernte IP-Adressen) bleiben als alte
  Zeilenversionen bis zum nächsten `VACUUM` (Autovacuum) und im Write-Ahead-Log bis zum Recycling
  der Segmente auf der Platte.
- **Lifecycle-Regeln** in MinIO sind nur ein Sicherheitsnetz für den Fall, dass der Wartungsdienst
  ausfällt; sie löschen einige Tage nach der Frist. Außerhalb des Modus `on` gibt es keine.
- **Hochgeladene Dateien nach einer Löschung**: Eine Upload-URL bleibt bis zu 1 h gültig. Lädt ein
  Browser danach noch hoch, entfernt der Wartungsdienst die Datei als verwaistes Objekt, sobald
  sie älter als 24 h ist.
- **Laufender Auftrag gelöscht**: Wird ein Auftrag gelöscht, während der Worker ihn bearbeitet,
  sind Eintrag und Dateien im Objektspeicher sofort weg; der Worker bekommt nur das Abbruch-Signal
  und prüft es zwischen seinen Schritten. Bis dahin (bei langen Aufnahmen auch Stunden) liegt seine
  Kopie der Aufnahme in `/models/tmp` und die Aufnahme im Arbeitsspeicher; danach löscht er die
  Kopie, Transkripte, die er noch hochlädt, entfernt er wieder.
- **Außerhalb von Skriptor**: das Konto beim Identitätsanbieter (eine neue SSO-Anmeldung legt ein
  neues, leeres Konto an), Postfächer und Logs des SMTP-Relays, heruntergeladene Transkripte und
  Exporte auf den Geräten der Nutzer, Browser-Verläufe. Downloads tragen `Cache-Control: no-store`,
  damit Transkripte nicht im Browser-Cache bleiben.

Das Audit-Protokoll wird bei einer Kontolöschung pseudonymisiert, nicht anonymisiert: Ereignistyp,
Zeit und die Konto-UUID bleiben, bis die Audit-Frist sie löscht.

## 5. Betroffenenrechte

| Recht | Was Skriptor bietet | Was der Betreiber selbst erledigt |
|---|---|---|
| Auskunft, Datenübertragbarkeit (Art. 15, 20 DSGVO) | „Daten exportieren“ auf der Kontoseite: ZIP mit Kontodaten, Aufträgen, noch gespeicherten Transkripten (in den erzeugten Formaten), eigenen Audit-Einträgen mit IP-Adresse und User-Agent und den Admin-Aktionen am Konto, einschließlich der Abrufe seiner Transkripte durch Admins (JSON). Admins exportieren für jedes Konto, auch deaktivierte und solche in Löschung ([OPERATIONS.md](OPERATIONS.md), „Auskunft und Datenexport“) | Angaben zu Zwecken, Empfängern und Fristen (Datenschutzhinweise); Daten beim IdP, im SMTP-Relay, in Logs und Sicherungen; IP-Adressen bei fehlgeschlagenen Anmeldungen (im Export bewusst weggelassen, weil sie von Dritten stammen können; Entscheidung im Einzelfall); Personen in Aufnahmen ohne Konto |
| Berichtigung (Art. 16) | SSO-Konten übernehmen die bestätigte E-Mail-Adresse bei jeder Anmeldung vom IdP | E-Mail-Adresse lokaler Konten (keine Oberfläche; das Konto neu anlegen oder die Datenbank direkt ändern); Inhalte von Transkripten (Nutzer laden sie herunter und korrigieren sie außerhalb) |
| Löschung (Art. 17) | „Konto löschen“ auf der Kontoseite und in der Nutzerverwaltung: Konto, Aufträge, Aufnahmen, Transkripte, Redis-Zähler; Audit-Einträge pseudonymisiert. Einzelne Aufträge löschen Nutzer jederzeit. Fristen löschen automatisch | Konto beim IdP; Sicherungen (Restore mit `make erasure-replay`); Postfächer; Personen in Aufnahmen ohne Konto: Auftrag in Absprache mit der hochladenden Person löschen |
| Einschränkung (Art. 18) | „Deaktivieren“ sperrt die Anmeldung und schützt das Konto vor der Löschung wegen Inaktivität | Eine Sperre einzelner Aufträge gegen die Fristen gibt es nicht: vorher per Admin-Export sichern oder die Fristen anpassen (gilt für alle) |
| Widerspruch (Art. 21), Widerruf | E-Mail-Benachrichtigungen schaltet jede Person auf der Kontoseite ab | organisatorisch |

Wer sich nicht anmelden kann (deaktiviert, in Löschung, wartet im Pilotmodus auf Freigabe), wendet
sich an die Admins; Export und Löschung gibt es dafür in der Nutzerverwaltung.

## 6. Technische und organisatorische Maßnahmen

Skriptor bringt diese Maßnahmen mit (Details und Grenzen in [SECURITY.md](SECURITY.md)):

- **Zugang und Zugriff**: Argon2id-Passwörter, optionale Zwei-Faktor-Anmeldung, SSO über OIDC mit
  PKCE, Schutz vor Brute-Force-Angriffen, serverseitige Sitzungen, CSRF-Schutz, Rollen `user`/`admin`.
  Jede Person sieht nur ihre eigenen Aufträge; **Admins können alle Aufträge und Transkripte
  einsehen**. Jeder Abruf eines fremden Transkripts wird protokolliert (Download und die Vorschau
  auf der Auftragsseite, die das Transkript automatisch lädt; `foreign_artifact_accessed`, im
  Datenexport der betroffenen Person ohne den Namen des Admins), Liste und Metadaten der Aufträge
  nicht.
- **Trennung und Minimierung**: Netzsegmentierung (Datenbank, Redis, MinIO ohne Internetzugang und
  ohne Host-Ports), optional eine Datenbankrolle ohne DDL- und Superuser-Rechte für api,
  Wartungsdienst und Worker (`POSTGRES_APP_USER`), E-Mail-Adressen im Audit-Protokoll und in der
  Kontosperre nur als pseudonyme Referenz, optional nur das Netz der IP-Adresse
  (`AUDIT_TRUNCATE_IP`), keine Anzeigenamen von SSO-Konten, keine Dateinamen in E-Mails
  (Standard), Access-Logs ohne volle IP-Adressen (Caddy: nur das Netz, API: keine).
- **Transportverschlüsselung**: TLS zwischen Browser und Caddy. Innerhalb des Docker-Netzes
  sprechen die Dienste unverschlüsselt miteinander.
- **Löschkonzept**: Fristen, Vorschau, Lauf-Protokoll, zweiphasige Kontolöschung, Löschjournal
  für Restores.
- **Protokollierung**: Audit-Protokoll für Anmeldungen, Konto- und Admin-Aktionen, Exporte,
  Löschungen und Löschläufe.

Nicht enthalten und vom Betreiber zu regeln:

- **Verschlüsselung ruhender Daten**: Nur das 2FA-Geheimnis ist in der Datenbank verschlüsselt,
  und die Sätze in `./backups` sind mit age verschlüsselt (außer der Kopie des Löschjournals, nur
  UUIDs). Datenbank, MinIO, Redis und Logs liegen unverschlüsselt auf dem Host;
  Datenträgerverschlüsselung (z. B. LUKS) richtet der Betreiber ein.
- **Zugriff auf den Host**: Wer Docker oder root auf dem Host bedienen kann, kann alle Daten lesen
  (Volumes, `./secrets`, `.env`). Den Kreis klein halten und protokollieren.
- **Sicherungen**: Profil `backup` sichert App-Datenbank, Transkripte und optional die
  Keycloak-Datenbank, mit age verschlüsselt, auf demselben Host. Originalaufnahmen, Redis und
  `./secrets` sichert es nicht; ohne `app_secret_key` sind die 2FA-Geheimnisse einer eingespielten
  Sicherung unlesbar. Die Verwahrung des privaten age-Schlüssels (nicht auf dem Server), die Ablage
  außerhalb des Hosts und deren Aufbewahrung regelt der Betreiber.
- **Verfügbarkeit**: ein Host, keine Replikation.
- **Updates**: Images und Abhängigkeiten aktuell halten ([OPERATIONS.md](OPERATIONS.md),
  „Image-Pinning“).
- **Admin-Konten**: 2FA wird nicht erzwungen; für Admins organisatorisch vorschreiben (bei SSO im
  Identitätsanbieter).

## 7. Checkliste für Betreiber

Die folgenden Punkte sind vor dem Produktivbetrieb **zu prüfen**; die Liste ist nicht abschließend.

1. **Rolle klären**: Wer ist Verantwortlicher? Wird Skriptor für andere betrieben (Auftragsverarbeitung,
   Art. 28 DSGVO)?
2. **Rechtsgrundlage** je Zweck (Art. 6 DSGVO), auch für die Personen in den Aufnahmen. Bei
   Gesprächsaufnahmen: Einwilligung oder andere Grundlage der Aufgenommenen; heimliche Aufnahmen
   des nichtöffentlich gesprochenen Wortes können strafbar sein (§ 201 StGB).
3. **Besondere Kategorien** (Art. 9 DSGVO): Aufnahmen können Gesundheits-, Gewerkschafts- oder
   andere sensible Angaben enthalten; zur Sprechererkennung siehe Abschnitt 8.
4. **Informationspflichten** (Art. 13, 14 DSGVO): Datenschutzhinweise schreiben und unter
   Administration → „Rechtliche Links“ verlinken (Anmeldeseite, Fußzeile, Warteseite), das
   Impressum ebenso; `PRIVACY_URL` und `IMPRINT_URL` in der `.env` sind nur die Startwerte,
   verbindlich mit `LEGAL_LINKS_LOCKED=true` ([OPERATIONS.md](OPERATIONS.md), „Datenschutzhinweise und Impressum“).
   Die Datenlandkarte und die Seite „Aufbewahrungsfristen“ liefern die Angaben zu Daten und
   Fristen; Sicherungsfenster und Restkopien (Abschnitt 4) gehören dazu.
5. **Verzeichnis von Verarbeitungstätigkeiten** (Art. 30 DSGVO) anlegen; Abschnitt 2 als Grundlage.
6. **Fristen festlegen** und in der Administration einstellen; nach einem Update die Vorschau
   prüfen und die Aufbewahrung aktivieren. Gesetzliche Aufbewahrungspflichten des eigenen Bereichs
   berücksichtigen (Fristen verlängern statt Daten außerhalb zu sammeln).
7. **Verträge** (Art. 28 DSGVO) mit Hoster bzw. Rechenzentrum, SMTP-Anbieter, externem
   Identitätsanbieter und Speicherort von Offsite-Sicherungen; bei Anbietern außerhalb der EU die
   Übermittlung prüfen (Kapitel V DSGVO). Auch der Abruf von Modellen beim Hugging Face Hub
   überträgt die IP-Adresse des Servers, ebenso die optionale Update-Prüfung bei GitHub
   (`UPDATE_CHECK=true`).
8. **Datenschutz-Folgenabschätzung** (Art. 35 DSGVO): Erforderlichkeit prüfen, etwa bei
   umfangreicher Verarbeitung von Gesprächen, Beschäftigtendaten oder sensiblen Inhalten.
9. **Beschäftigte**: Audit-Protokoll, letzte Aktivität und Auftragsdaten können Rückschlüsse auf
   Verhalten und Leistung erlauben. Mitbestimmung (§ 87 Abs. 1 Nr. 6 BetrVG bzw. Personalvertretungsrecht)
   und Beschäftigtendatenschutz (Art. 88 DSGVO, § 26 BDSG) prüfen; Zugriff der Admins auf
   Transkripte regeln.
10. **Endgerätezugriff** (§ 25 TDDDG): Skriptor setzt nur Cookies für Sitzung, CSRF-Schutz und die
    SSO-Anmeldung und speichert Darstellung und Sprache im `localStorage`; ob diese als
    unbedingt erforderlich gelten, prüfen.
11. **Rollen und Berechtigungen**: Wer ist Admin (sieht alle Transkripte), wer hat Zugriff auf den
    Host, die Sicherungen und `./secrets`? 2FA für Admins vorgeben.
12. **Datenschutzverletzungen** (Art. 33, 34 DSGVO): Meldeweg und Zuständigkeit festlegen; das
    Audit-Protokoll und `make audit-ref` helfen bei der Aufklärung.
13. **Betroffenenanfragen**: Ablauf für Auskunft, Löschung und Berichtigung festlegen
    (Abschnitt 5), auch für Personen ohne Konto.
14. **Sicherungen und Restore**: Aufbewahrung der Sätze, Ablage außerhalb des Hosts, Verwahrung des
    privaten age-Schlüssels und den Restore-Ablauf (`make restore-probe`, `make erasure-export`,
    `make erasure-replay`) festlegen und üben.
15. **Pilotmodus und Rollen beim IdP**: Wer darf sich anmelden? `PILOT_MODE` und
    `OIDC_REQUIRED_ROLES` begrenzen den Kreis ([OPERATIONS.md](OPERATIONS.md)).

## 8. Sprechererkennung

Die optionale Sprechererkennung (pyannote) trennt die Stimmen innerhalb einer Aufnahme. Dabei
entstehen im Arbeitsspeicher des Workers Stimmmerkmale (Embeddings); gespeichert werden nur die
Sprecherbezeichnungen (`SPEAKER_00`, `SPEAKER_01`, …) an den Textsegmenten, keine Embeddings und kein
Abgleich mit bekannten Personen über Aufnahmen hinweg. Ob und wann das eine Verarbeitung
biometrischer Daten im Sinne von Art. 9 DSGVO ist, ist zu prüfen. Die Funktion ist pro Auftrag
abwählbar und nur verfügbar, wenn ein Hugging-Face-Token hinterlegt ist (`HF_TOKEN` oder
`secrets/hf_token` mit `DIARIZATION_ENABLED=true`).

## 9. Was Skriptor nicht tut

- Skriptor erzeugt keine Datenschutzhinweise und keine anderen Rechtstexte und holt keine
  Einwilligungen ein; es verlinkt die Texte des Betreibers.
- Keine Verschlüsselung ruhender Daten außer dem 2FA-Geheimnis und den Sicherungen; keine Sicherung
  der Originalaufnahmen und von Redis, der Keycloak-Datenbank nur mit `BACKUP_KEYCLOAK_DB=true`.
- Keine Anonymisierung: Das Audit-Protokoll wird bei einer Kontolöschung pseudonymisiert.
- Keine Löschung beim Identitätsanbieter, in Postfächern oder in Container-Logs.
- Kein automatisches Wiederholen von Löschungen nach einem Restore (bewusst; siehe Abschnitt 4).
- Keine Sperre einzelner Konten oder Aufträge gegen die Fristen (Art. 18) und keine Oberfläche zum
  Ändern der E-Mail-Adresse lokaler Konten.
- Keine Egress-Allowlist für API und Worker.
- Keine Garantie der Rechtskonformität und keine Zertifizierung.
