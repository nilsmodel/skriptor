[English](../RUNBOOKS.md) · **Deutsch** · [Français](../fr/RUNBOOKS.md)

# Runbooks

Abläufe für Wartung und Störungen eines laufenden Stacks: [Worker drainen](#worker-drainen),
[Secrets rotieren](#secrets-rotieren), [Wiederherstellung](#wiederherstellung), dazu die
[Betriebsgrenzen](#betriebsgrenzen). Einrichtung und Konfiguration beschreibt
[OPERATIONS.md](OPERATIONS.md), das Sicherheitsmodell [SECURITY.md](SECURITY.md).

## Vorbemerkungen

- Alle Befehle im Verzeichnis mit `docker-compose.yml`, `.env` und `secrets/` ausführen. Sie
  verwenden die Defaults: Compose-Projekt `skriptor` (Volumes heißen `skriptor_<name>`), bei der
  gebündelten Keycloak Realm und Client `skriptor`.
- Name und Rolle der App-Datenbank (`POSTGRES_DB`, `POSTGRES_USER`) sind einstellbar: Default
  `whisperx`, in `.env.subpath.example` `skriptor`. Die `psql`- und `pg_restore`-Befehle lesen
  beide per `sh -c` aus der Umgebung des `postgres`-Containers und laufen daher unverändert in
  beiden Varianten. Die aktuellen Werte zeigt
  `docker compose exec postgres printenv POSTGRES_USER POSTGRES_DB`.
- Der Worker heißt im Profil `gpu` `worker-gpu`, im Profil `cpu` `worker`. Die Befehle nennen ihn
  `"$W"` und brechen ab, solange die Variable fehlt; sie einmal pro Shell setzen:

  ```bash
  W=worker-gpu    # Profil cpu: W=worker
  ```

- Mit `&&` verkettete Schritte laufen nur, wenn der vorige gelang. Bricht eine Kette ab, die
  Meldung lesen und die Ursache beheben, bevor es weitergeht.
- Pfade wie `/api/readyz` gelten relativ zu `APP_PUBLIC_URL`, im Subpath-Modus also mit Präfix:
  `https://<host>/skriptor/api/readyz` (Präfix aus `BASE_PATH`).
- Nur Dienste aktiver Profile nennen: Einen ausdrücklich genannten Dienst startet Compose auch,
  wenn sein Profil aus ist (etwa `pg-backup` ohne Profil `backup`).
- `docker compose exec -T` verwenden, sobald Ein- oder Ausgabe umgeleitet wird (`<`, `>`, `|`).

## Worker drainen

Vor jedem Stopp des Workers: Neustart oder Neubau, Update, Secret-Rotation mit Worker-Neustart,
`docker compose down`, Docker-Update, Host-Neustart.

Celery führt auf `SIGTERM` den laufenden Job noch zu Ende (Warm-Shutdown). Compose wartet darauf
höchstens `WORKER_STOP_GRACE_PERIOD` (Default 30 min) und beendet den Worker dann hart; solange
startet `docker compose up -d` auch die übrigen neu erstellten Container nicht, die API bleibt also
aus (OPERATIONS.md, „Updates und Neustarts ohne Jobverlust (Drain)“). Ein Host-Neustart oder
Docker-Update wartet nicht so lange. Ein hart beendeter Job steht danach weiter auf „Läuft“, bis der
Broker ihn nach dem `visibility_timeout` (hartes Zeitlimit plus 1 h, Default rund 7 h 40 min)
erneut zustellt und er von vorn beginnt, oder bis er als hängend beendet wird (OPERATIONS.md,
„Hängende Jobs“); nach drei Abbrüchen gilt er als fehlgeschlagen („Job wiederholt abgebrochen“).

```bash
# 1. Keine neuen Jobs mehr starten (neue Jobs warten in der Warteschlange):
docker compose exec api celery -A app.transcription.celery_app.celery_app control cancel_consumer transcription
# 2. Warten, bis kein Job mehr läuft (Ausgabe „- empty -“), dazu wiederholen:
docker compose exec api celery -A app.transcription.celery_app.celery_app inspect active
# 3. Wartung, z. B. den Worker neu erstellen; ein neu gestarteter Worker nimmt wieder Jobs an:
docker compose up -d --force-recreate "${W:?set W, see Preliminary notes}"
```

Ohne Neustart (Wartung abgesagt) nimmt der Worker so wieder Jobs an:

```bash
docker compose exec api celery -A app.transcription.celery_app.celery_app control add_consumer transcription
```

- Die Befehle laufen im `api`-Container: Dessen Celery-App kommt ohne ML-Stack aus und erreicht
  den Worker über Redis.
- Upload und Job-Anlage bleiben möglich; neue Jobs stehen auf „In Warteschlange“ und laufen nach
  der Wartung der Reihe nach. Die Warteschlange übersteht auch einen Neustart von Redis oder des
  Hosts (AOF in `redisdata`).
- Schritt 2 dauert höchstens bis zum harten Zeitlimit des laufenden Jobs (40 min über
  `MAX_AUDIO_SECONDS`, Default 6 h 40 min), meist nur Minuten (GPU ~12× Echtzeit,
  [GPU.md](GPU.md)).
- Gegenprobe in der Datenbank: Meldet sie Jobs mit Status `running`, obwohl `inspect active` leer
  ist, stammen sie aus einem früheren harten Abbruch. `stuck-jobs` listet die, deren Worker die
  Lease nicht mehr hält (`--fail` setzt sie auf „fehlgeschlagen“):

  ```bash
  docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
    -c "SELECT id, started_at FROM jobs WHERE status = 'running';"
  docker compose exec api python -m app.manage stuck-jobs
  ```

- Vor einem Stopp des ganzen Stacks zusätzlich eine Ruhephase wählen: Im Proxy-Modus laufen
  Uploads durch die API und brechen sonst ab.

## Secrets rotieren

Jeder Dienst liest seine Secrets nur beim Start, und Compose bemerkt geänderte Dateien unter
`secrets/` nicht von selbst. Grundmuster:

1. Startet die Rotation den Worker neu: zuerst [Worker drainen](#worker-drainen).
2. Alte Datei beiseitelegen und eine neue erzeugen. `make secrets` legt nur fehlende Dateien an,
   im selben Format und mit denselben Rechten wie beim Erststart. Von den Passwörtern von
   Keycloak-Admin, Bootstrap-Admin und Demo-Nutzern gibt es nur gerade neu erzeugte im Terminal
   aus, also höchstens das rotierte (nicht bei geteiltem Bildschirm ausführen); die übrigen nennt
   es nur mit ihrer Datei.

   ```bash
   S=redis_password    # Name der Secret-Datei
   mv "secrets/$S" "secrets/$S.old" && make secrets
   ```

3. Wo die Tabelle es verlangt, das Gegenstück ändern (Datenbank-Rolle, Client im IdP).
4. Die Dienste aus der Tabelle neu erstellen: `docker compose up -d --force-recreate …`.
5. Prüfen (`docker compose ps`, `/api/readyz`, Anmeldung, ein kurzer Job), danach
   `secrets/$S.old` löschen. Bis dahin führt derselbe Weg zurück: Datei zurückbenennen,
   Gegenstück zurücksetzen, Dienste neu erstellen.

`migrate` liest die Secrets der App ebenfalls, läuft aber nur beim `up` und muss nicht eigens neu
erstellt werden.

| Secret | Neu erstellen | Besonderheit |
|---|---|---|
| `postgres_password` | `api maintenance "$W"` (Profil `backup`: + `pg-backup`) | Zuerst die Rolle in der Datenbank ändern, s. u. Mit `POSTGRES_APP_USER` nutzen nur `migrate` und `pg-backup` dieses Passwort; die übrigen neu zu erstellen schadet nicht. |
| `postgres_app_password` | `api maintenance "$W"` | Nur mit `POSTGRES_APP_USER` eine eigene Datei (sonst ist es `postgres_password`). Vor dem Neustart `docker compose run --rm migrate`: Es setzt das neue Passwort der Rolle (OPERATIONS.md, „Eingeschränkte DB-Rolle“). |
| `redis_password` | `redis api maintenance "$W"` | Sitzungen und Warteschlange bleiben erhalten (AOF). |
| `minio_access_key`, `minio_secret_key` | `minio minio-init` | Root-Zugangsdaten, nur `minio` und `minio-init` nutzen sie. Immer beide. Objekte, Lifecycle-Regeln und der Service-User bleiben erhalten, MinIO übernimmt die Zugangsdaten bei jedem Start aus der Umgebung. |
| `minio_app_access_key`, `minio_app_secret_key` | vorher `docker compose run --rm minio-init`, dann `api maintenance "$W"` (Profil `backup`: + `pg-backup`) | Service-User der App; Ablauf, neuer Access-Key und Kompromittierung: OPERATIONS.md, „Secrets“. Ausgegebene Presigned-URLs (Multihost-Modus) werden ungültig. |
| `kc_db_password` | `keycloak` (Profil `backup`: + `pg-backup`) | Zuerst die Rolle in `keycloak-db` ändern, s. u. |
| `oidc_client_secret` | `api` | Zuerst am Client im IdP neu erzeugen, s. u. |
| `app_secret_key` | `api maintenance "$W"` | Nur bei Kompromittierung, s. u. Der Worker braucht ihn für Kontolöschungen (`email_ref`). |
| `hf_token` | `"$W"` | Oder `HF_TOKEN` in `.env`, s. u. |
| `smtp_password` | `api "$W"` | Oder `SMTP_PASSWORD` in `.env`, s. u. |
| `keycloak_admin_password` | — | Wirkt nur beim ersten Start von Keycloak (Admin im Realm `master`); danach das Passwort in der Admin-Konsole ändern. |
| `bootstrap_admin_password` | — | Wirkt nur, solange es noch keinen Nutzer gibt; Passwörter ändern die Nutzer in der App. |
| `keycloak_demo_password` | — | Wirkt nur beim ersten Realm-Import; Passwörter der Demo-Nutzer in Keycloak ändern. Die Datei nicht leeren: Ist sie (oder `oidc_client_secret`) leer, startet `keycloak` nicht. |

### Datenbank-Passwörter

`POSTGRES_PASSWORD_FILE` wirkt nur beim Anlegen eines leeren Datenverzeichnisses; auf einem
bestehenden Volume wird die Rolle geändert. Vorher den Worker drainen. `psql` meldet sich im
Container lokal ohne Passwort an, das neue Passwort kommt über die Standardeingabe, nicht über die
Kommandozeile. Die Kette setzt nur ein nicht leeres Passwort (ein leeres löscht in Postgres das
Passwort der Rolle) und erstellt die Dienste nur neu, wenn `psql` es gesetzt hat:

```bash
: "${W:?set W, see Preliminary notes}" \
  && mv secrets/postgres_password secrets/postgres_password.old && make secrets \
  && [ -s secrets/postgres_password ] \
  && printf "ALTER ROLE CURRENT_USER PASSWORD '%s';\n" "$(cat secrets/postgres_password)" \
  | docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1' \
  && docker compose up -d --force-recreate api maintenance "$W"    # Profil backup: zusätzlich pg-backup
```

Zwischen `ALTER ROLE` und dem Neustart scheitern neue Verbindungen mit dem alten Passwort (offene
bleiben gültig); die Kette hält diese Lücke kurz. Die Datenbank der gebündelten Keycloak analog;
während des Keycloak-Neustarts (etwa eine Minute) ist keine SSO-Anmeldung möglich:

```bash
mv secrets/kc_db_password secrets/kc_db_password.old && make secrets \
  && [ -s secrets/kc_db_password ] \
  && printf "ALTER ROLE keycloak PASSWORD '%s';\n" "$(cat secrets/kc_db_password)" \
  | docker compose exec -T keycloak-db psql -U keycloak -d keycloak -v ON_ERROR_STOP=1 \
  && docker compose up -d --force-recreate keycloak    # Profil backup: zusätzlich pg-backup
```

### OIDC-Client-Secret

Ab der Neuerzeugung im IdP bis zum Neustart der API scheitern SSO-Anmeldungen, und offene
SSO-Sitzungen enden beim nächsten Token-Refresh (die Nutzer melden sich neu an). Lokale Konten sind
nicht betroffen. Die Schritte daher direkt nacheinander ausführen.

**Externe Keycloak bzw. anderer IdP:** am Client `OIDC_CLIENT_ID` ein neues Secret erzeugen
(Keycloak: Admin-Konsole → *Clients* → Client → *Credentials* → *Regenerate*) und so eintragen,
dass es nicht in der Shell-History landet:

```bash
read -rs S    # neues Secret einfügen, Enter
[ -n "$S" ] && mv secrets/oidc_client_secret secrets/oidc_client_secret.old \
  && printf '%s' "$S" > secrets/oidc_client_secret && chmod 644 secrets/oidc_client_secret \
  && docker compose up -d --force-recreate api
unset S
```

**Gebündelte Keycloak:** Der Block fragt das Keycloak-Admin-Passwort ab; das neue Secret gelangt
über eine Datei im Container auf den Host, nicht auf den Bildschirm. Wurde der Bootstrap-Admin
umbenannt oder durch einen dauerhaften Admin ersetzt, dessen Namen statt
`"$KC_BOOTSTRAP_ADMIN_USERNAME"` bei `--user` angeben.

```bash
docker compose exec keycloak bash -c '
  set -eo pipefail
  K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"
  trap "rm -f /tmp/kcadm.config" EXIT
  $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
    --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
  ID=$($K get clients -r skriptor $C -q clientId=skriptor --fields id --format csv --noquotes)
  [ -n "$ID" ]
  $K create clients/$ID/client-secret -r skriptor $C
  $K get clients/$ID/client-secret -r skriptor $C --fields value --format csv --noquotes \
    | tr -d "\r\n" > /tmp/oidc_client_secret
  [ -s /tmp/oidc_client_secret ]' \
  && docker compose cp keycloak:/tmp/oidc_client_secret secrets/oidc_client_secret.new \
  && [ -s secrets/oidc_client_secret.new ] \
  && mv secrets/oidc_client_secret secrets/oidc_client_secret.old \
  && mv secrets/oidc_client_secret.new secrets/oidc_client_secret \
  && chmod 644 secrets/oidc_client_secret \
  && docker compose up -d --force-recreate api
docker compose exec keycloak rm -f /tmp/oidc_client_secret
```

Scheitert ein Schritt (etwa die Anmeldung von `kcadm`), bleibt `secrets/oidc_client_secret`
unverändert. Scheitert er erst nach `create …/client-secret`, gilt in Keycloak schon das neue
Secret: es in der Admin-Konsole ablesen und wie bei der externen Keycloak eintragen.

### HF-Token und SMTP-Passwort

Beide stehen entweder in `.env` (`HF_TOKEN`, `SMTP_PASSWORD`; ein nicht leerer Wert dort hat
Vorrang) oder in `secrets/hf_token` bzw. `secrets/smtp_password` (dann in `.env` leer lassen;
OPERATIONS.md, „Secrets“). Den neuen Wert an derselben Stelle eintragen (Hugging Face: Token mit
Leserecht und Zugriff auf die pyannote-Modelle), den Worker drainen und die Dienste neu erstellen,
die ihn nutzen: den Token nur der Worker, das SMTP-Passwort Worker und API.

```bash
docker compose up -d --force-recreate api "${W:?set W, see Preliminary notes}"
```

Einen kurzen Job mit Sprechererkennung bzw. den Mailversand im Worker-Log prüfen, erst danach den
alten Token widerrufen bzw. das alte Passwort sperren.

### app_secret_key (nur im Notfall)

Aus `app_secret_key` leitet die App die Schlüssel für die CSRF-Tokens, für die gespeicherten
2FA-Secrets und für die pseudonymen E-Mail-Referenzen (`email_ref`) im Audit-Protokoll und in den
Login-Sperren ab; Sitzungs-IDs und Passwort-Hashes hängen nicht daran. Ein neuer Schlüssel macht
deshalb die CSRF-Tokens aller offenen Sitzungen ungültig (schreibende Anfragen und das Abmelden
scheitern mit `403`) und die gespeicherten 2FA-Secrets unlesbar (die Anmeldung dieser Konten endet
mit einem Serverfehler). `make audit-ref` findet zu einer Adresse nur noch Einträge ab der
Rotation, laufende Sperren entfallen. Ein Umschlüsseln ist nicht vorgesehen, und nach einer
Kompromittierung gelten die 2FA-Secrets ohnehin als offengelegt. Daher: laufende Untersuchungen mit
`make audit-ref` vorher abschließen, den Worker [drainen](#worker-drainen), 2FA aller Konten
abschalten, alle Sitzungen beenden, dann den Schlüssel tauschen.

```bash
# Nach dem Drain; keine Anmeldungen, Löschläufe und Jobs während des Wechsels:
docker compose stop api maintenance "${W:?set W, see Preliminary notes}"
# Konten mit 2FA notieren, sie richten 2FA danach neu ein:
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
  -c "SELECT email FROM users WHERE totp_enabled;"
# 2FA abschalten, alle Sitzungen beenden (FLUSHDB und KEYS sind in redis/redis.conf gesperrt),
# Schlüssel tauschen, api, Wartungsdienst und Worker mit dem neuen Schlüssel starten:
: "${W:?set W, see Preliminary notes}" \
  && docker compose exec -T postgres \
    sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 "$@"' psql -c \
    "UPDATE users SET totp_enabled = false, totp_secret_enc = NULL WHERE totp_enabled OR totp_secret_enc IS NOT NULL;" \
  && docker compose exec -T redis sh -c 'export REDISCLI_AUTH="$(cat /run/secrets/redis_password)"
    for p in "sess:*" "usess:*"; do
      redis-cli -n 0 --scan --pattern "$p" | xargs -r -n 500 redis-cli -n 0 unlink >/dev/null
    done' \
  && mv secrets/app_secret_key secrets/app_secret_key.old && make secrets \
  && [ -s secrets/app_secret_key ] && docker compose up -d --force-recreate api maintenance "$W"
```

Danach `secrets/app_secret_key.old` löschen; alle Nutzer melden sich neu an. Anders als
`make reset-totp` schreibt der SQL-Reset keinen Audit-Eintrag, die Rotation daher im
Betriebsprotokoll festhalten. Der Worker braucht den Schlüssel für Kontolöschungen (`email_ref`):
Endet der letzte Job eines Kontos, das gelöscht wird, schließt er die Löschung ab und findet dessen
Audit-Einträge und Login-Sperre über die `email_ref`. Mit dem alten Schlüssel verfehlte er die
unter dem neuen angelegten; deshalb startet er hier mit api und Wartungsdienst neu (danach nimmt er
wieder Jobs an). Ein Dump von vor der Rotation enthält 2FA-Secrets unter dem
alten Schlüssel; nach seinem Restore dasselbe `UPDATE users …` ausführen.

## Wiederherstellung

### Was liegt wo

| Volume / Pfad | Inhalt | Verlust bedeutet | Gesichert durch |
|---|---|---|---|
| `pgdata` | App-Datenbank: Konten, Passwort-Hashes, 2FA-Secrets (verschlüsselt), Jobs, Audit-Log, Laufzeit-Einstellungen, Löschjournal | alle Konten und Job-Daten | Profil `backup` |
| `miniodata` | hochgeladene Medien (Bucket `uploads`) und Transkripte (`transcripts`) | Ergebnisse und noch nicht verarbeitete Uploads | Transkripte: Profil `backup`; Uploads nicht (nur bis zum Ende des Jobs gebraucht) |
| `kcdata` | nur Profil `keycloak`: Realms, SSO-Konten, Client-Secret | SSO-Konten und -Einstellungen | Profil `backup` mit `BACKUP_KEYCLOAK_DB=true`, sonst Dump s. u. |
| `erasurejournal` | Löschjournal des Wartungsdienstes (UUIDs gelöschter Konten und Jobs) | allein nichts (der Dienst schreibt die Datei aus der Tabelle neu); zusammen mit `pgdata`: Löschungen seit dem Dump nur noch aus einer Kopie wiederholbar | Kopie `backups/erasure-journal.jsonl` (Profil `backup`) |
| `redisdata` | Sitzungen, Warteschlange, Sperr- und Ratenzähler (AOF) | Neuanmeldung; unerledigte Jobs bleiben hängen (s. u.) | nicht nötig |
| `modelcache` | Whisper-, Alignment- und pyannote-Modelle, CUDA-JIT-Cache | erneuter Download beim ersten Job (mehrere GB) | nicht nötig |
| `caddy_data` | interne CA und Zertifikate bzw. ACME-Konto | neue interne CA (wer ihr vertraut hat, muss neu vertrauen); ACME stellt neu aus | optional |
| `caddy_config`, `spa_dist`, `apicache` | Caddy-Laufzeitdaten, gebaute SPA, Zwischenablage für Proxy-Uploads | nichts, wird neu erzeugt | nicht nötig |
| `./secrets/`, `.env` | Zugangsdaten, Konfiguration | Ohne den passenden `app_secret_key` sind die 2FA-Secrets eines Dumps unlesbar. | getrennt von den Sicherungen und verschlüsselt aufbewahren |
| `./backups/` | Sätze des Profils `backup` (mit age verschlüsselt), Kopie des Löschjournals | — | auf einen anderen Host kopieren; den privaten age-Schlüssel getrennt davon aufbewahren |
| `./backups-pre-update/`, `./backups-keycloak/` | unverschlüsselte Dumps: App- und Keycloak-Datenbank vor einem Update bzw. Keycloak-Datenbank | — | nur kurz aufheben; verlassen sie den Host, selbst verschlüsseln |

### App-Datenbank

Die verschlüsselten Sätze des Profils `backup` (`backups/whisperx-<Zeitstempel>.dump.age` samt
Keycloak-Datenbank und Transkripten) spielt [OPERATIONS.md](OPERATIONS.md), „Backups“ →
„Restore“ ein, mit Restore-Probe und dem Wiederholen der Löschungen. Die Kette hier gilt für
**unverschlüsselte** Dumps im Format `pg_dump -F c`: den App-Dump von vor einem Update
(`backups-pre-update/<Zeitstempel>-app.dump`), eigene Dumps und die `backups/whisperx-*.dump`
älterer Versionen. Sie lassen sich mit demselben oder einem neueren Release einspielen: `migrate`
hebt einen älteren Stand an. Ein Dump eines neueren Release passt nicht zu älteren Images
(`migrate` kennt dessen Revision nicht). Laufende Jobs gehen beim Restore verloren; wenn Zeit ist,
vorher [drainen](#worker-drainen). Zuerst, solange die Datenbank noch lesbar ist, das Löschjournal
exportieren. Die Kette stoppt dann api, Wartungsdienst und Worker, prüft den Dump, legt erst dann
die Datenbank neu an, hebt sie auf den aktuellen Stand und markiert unerledigte Jobs als
fehlgeschlagen:

```bash
ls -1t backups-pre-update/*-app.dump backups/*.dump 2>/dev/null | head -n 3    # neueste Dumps
DUMP=backups-pre-update/20261203-020000-app.dump        # gewählten Dump eintragen
EXPORT=backups/erasure-export-$(date +%Y%m%d-%H%M%S).jsonl
make erasure-export FILE="$EXPORT"    # Löschjournal sichern; scheitert bei verlorener Datenbank
# Profil backup: pg-backup in der nächsten Zeile mit stoppen (es schriebe sonst einen halben Satz).
docker compose stop api maintenance "${W:?set W, see Preliminary notes}" \
  && docker compose exec -T postgres pg_restore --list < "$DUMP" > /dev/null \
  && docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
       -c "DROP DATABASE $POSTGRES_DB WITH (FORCE)" -c "CREATE DATABASE $POSTGRES_DB OWNER $POSTGRES_USER"' \
  && docker compose exec -T postgres \
       sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$DUMP" \
  && docker compose run --rm migrate \
  && docker compose exec -T postgres \
       sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 "$@"' psql -c \
       "UPDATE jobs SET status = 'failed', stage = 'failed', finished_at = now(),
          error = 'Durch eine Wiederherstellung abgebrochen. Bitte erneut starten.'
        WHERE status IN ('pending', 'queued', 'running');"
```

Die letzte Anweisung markiert Jobs, die im Dump unerledigt sind, als fehlgeschlagen: In der
Warteschlange gibt es für sie keinen passenden Eintrag mehr. Danach, noch ohne Wartungsdienst, die
Aufbewahrung der eingespielten Datenbank prüfen und die Löschungen seit dem Dump wiederholen
(erst zählen, dann ausführen; OPERATIONS.md, „Backups“ → „Restore“, Schritte 7 und 8), alle
Sitzungen beenden und den Stack starten:

```bash
docker compose run --rm --no-deps maintenance python -m app.manage retention preview
make erasure-replay DRY_RUN=1
make erasure-replay FILE="$EXPORT"    # war der Export leer (Datenbank verloren): ohne FILE
docker compose exec -T redis sh -c 'export REDISCLI_AUTH="$(cat /run/secrets/redis_password)"
  for p in "sess:*" "usess:*"; do
    redis-cli -n 0 --scan --pattern "$p" | xargs -r -n 500 redis-cli -n 0 unlink >/dev/null
  done'
docker compose up -d
docker compose exec api python -m app.manage list-users
```

- Die Datenbank wird neu angelegt statt mit `pg_restore --clean` überschrieben: So bleiben keine
  Tabellen eines neueren Release zurück, an denen `migrate` danach scheitern würde, und
  `WITH (FORCE)` trennt vergessene Verbindungen. Mit eingeschränkter DB-Rolle
  (`POSTGRES_APP_USER`) und einem Dump aus einem anderen Cluster `pg_restore` zusätzlich
  `--no-privileges` geben; `migrate` vergibt ihre Rechte neu (OPERATIONS.md, „Eingeschränkte
  DB-Rolle“).
- Startet Postgres wegen eines beschädigten Volumes nicht mehr: `docker compose rm -sf postgres`
  und `docker volume rm skriptor_pgdata` (löscht die Daten endgültig), dann legt
  `docker compose up -d postgres` eine leere Datenbank an; danach wie oben.
- Alles nach dem Dump ist verloren: neue Konten und Jobs, Passwort- und Rollenänderungen,
  2FA-Einrichtungen, Deaktivierungen, Freigaben im Pilotmodus und geänderte Aufbewahrungsfristen.
  Sicherheitsrelevante Änderungen (deaktivierte Konten, geänderte Passwörter, entzogene
  Admin-Rechte, abgelehnte Freigaben) gleich nach dem Start erneut vornehmen.
- Konten und Jobs, die nach dem Dump gelöscht wurden, kommen mit ihm zurück; das Wiederholen der
  Löschungen oben entfernt sie erneut. Wer den Dump einspielt, um eine versehentliche Löschung
  rückgängig zu machen, nimmt das Konto bzw. den Job vorher aus dem Journal (`make erasure-forget`,
  OPERATIONS.md, „Backups“ → „Restore“).
- Sitzungen in Redis überstehen den Restore. Ohne den Redis-Block oben hätten offene Sitzungen
  sofort wieder die Rechte aus dem Dump, etwa eine danach entzogene Admin-Rolle. Danach prüft bei
  SSO-Konten der IdP die Neuanmeldung; bei lokalen Konten hilft nur, die sicherheitsrelevanten
  Änderungen gleich nach dem Start erneut vorzunehmen (oben, „Alles nach dem Dump ist verloren“).
- Transkripte von Jobs nach dem Dump liegen weiter in MinIO, aber ohne Eintrag in der Datenbank;
  der Wartungsdienst entfernt sie als verwaiste Objekte (bei auffällig vielen erst nach Bestätigung,
  OPERATIONS.md, „Backups“ → „Restore“, Schritt 9). Umgekehrt antworten Downloads von Jobs aus dem
  Dump, deren Dateien inzwischen gelöscht sind, mit `410 Gone`.
- Die 2FA-Secrets im Dump brauchen den `app_secret_key` aus der Zeit des Dumps.

### Keycloak-Datenbank

Nur Profil `keycloak`. Mit Profil `backup` und `BACKUP_KEYCLOAK_DB=true` steckt sie verschlüsselt
in jedem Satz (Restore: OPERATIONS.md, „Backups“ → „Restore“, Schritt 4). Sonst einen Dump z. B.
täglich per Cron des Hosts ziehen (im Projektverzeichnis ausführen, in der crontab `%` als `\%`
schreiben) und alte Dumps selbst löschen. Die Dumps liegen in einem eigenen Verzeichnis: `./backups/`
soll nur verschlüsselte Sätze enthalten, und Docker legt es unter Linux für `pg-backup` mit
Eigentümer `root` an.

```bash
mkdir -p -m 700 backups-keycloak
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > "backups-keycloak/keycloak-$(date +%F).dump"
```

Wiederherstellen mit derselben oder einer neueren Keycloak-Version (eine ältere scheitert am
migrierten Schema, s. OPERATIONS.md, „Image-Pinning“):

```bash
KCDUMP=backups-keycloak/keycloak-2026-12-03.dump        # gewählten Dump eintragen
docker compose stop keycloak \
  && docker compose exec -T keycloak-db pg_restore --list < "$KCDUMP" > /dev/null \
  && docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
       -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak' \
  && docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < "$KCDUMP" \
  && docker compose up -d keycloak
```

Das Client-Secret steht danach auf dem Stand des Dumps und muss zu `secrets/oidc_client_secret`
passen.

### Totalverlust

1. Dasselbe Release auschecken, `.env` und `secrets/` aus der getrennten Sicherung zurückspielen,
   und zwar **vor** `make secrets` oder `make up`: Beide erzeugen fehlende Secrets neu, und ein neuer
   `app_secret_key` passt nicht zum Dump. `./backups` aus der Kopie außer Haus zurückholen.
2. Images bauen bzw. ein gesichertes GPU-Image laden (s. [Betriebsgrenzen](#betriebsgrenzen)).
3. Nur die Datenbanken und MinIO starten; `minio-init` legt dabei Buckets und Service-User an:

   ```bash
   docker compose up -d postgres minio-init    # Profil keycloak: zusätzlich keycloak-db
   ```

4. Einspielen: einen Satz des Profils `backup` nach OPERATIONS.md, „Backups“ → „Restore“,
   Schritte 3 bis 6 (App-Datenbank, Keycloak-Datenbank, Transkripte, offene Jobs), sonst
   unverschlüsselte Dumps mit den Ketten oben; dabei jeweils den Block danach (Sitzungen beenden,
   Stack starten) auslassen: Redis ist leer, und der Stack startet erst in Schritt 6. Ohne
   Profil `backup` sind die Transkripte nur aus einer eigenen MinIO-Sicherung zurückzuholen, und zwar
   vor Schritt 6; sonst funktionieren die Downloads der wiederhergestellten Jobs nicht.
5. Löschungen wiederholen: Das Volume `erasurejournal` ist mit dem Host verloren, also die Kopie aus
   der Sicherung nehmen, erst zählen, dann ausführen:
   `make erasure-replay FILE=backups/erasure-journal.jsonl DRY_RUN=1`, danach ohne `DRY_RUN`.
6. `docker compose up -d` und prüfen: `docker compose ps`, `/api/readyz`, Anmeldung lokal und per
   SSO, ein kurzer Job.

Einen Restore regelmäßig auf einem Testsystem proben (für die Sätze zusätzlich `make restore-probe`):
Erst dann ist sicher, dass Sicherungen, Schlüssel, Secrets und Ablauf zusammenpassen.

## Betriebsgrenzen

Skriptor ist ein **Single-Node-Stack**: Jeder Dienst läuft einmal, ohne Replikation und ohne
automatisches Failover; Wartung am Host bedeutet Ausfall. Nach einem Absturz oder Host-Neustart
starten die Container von selbst (`restart: unless-stopped`).

### Ausfälle

| Fällt aus | Folge |
|---|---|
| Host oder Docker | alles; ein laufender Job bricht ab wie unter [Worker drainen](#worker-drainen) beschrieben |
| `caddy` bzw. der äußere Proxy | der Zugang von außen; laufende und wartende Jobs rechnet der Worker weiter |
| `api` | Oberfläche und API; der Worker arbeitet laufende und wartende Jobs weiter ab |
| `maintenance` | Löschläufe, der Abschluss ausstehender Kontolöschungen, das Beenden hängender Jobs und die Lifecycle-Regeln ruhen; nach dem Neustart holt der Dienst sie nach |
| `postgres` | Anmeldung und alle API-Aufrufe, `/api/readyz` meldet `503`; laufende Jobs können fehlschlagen |
| `redis` | Anmeldung und alle angemeldeten Aufrufe, `/api/readyz` meldet `503`. Nach dem Neustart sind Sitzungen und Warteschlange wieder da (AOF, Verlust höchstens etwa 1 s) |
| `minio` | Upload, Download und Verarbeitung (Jobs schlagen fehl), `/api/readyz` meldet `503` |
| Worker | nur die Verarbeitung: Jobs warten in der Warteschlange und laufen danach der Reihe nach |
| `keycloak` bzw. externer IdP | SSO-Anmeldung; offene SSO-Sitzungen erhalten ab dem nächsten Token-Refresh (Keycloak-Default: 5 min) Serverfehler, bis der IdP zurück ist; lokale Konten sind nicht betroffen |
| `pg-backup` | neue Sätze; der Container wird beim nächsten Healthcheck `unhealthy`, das Log nennt `BACKUP FAILED` |

### Wiederherstellungsziele

Richtwerte; die Ziele legt der Betreiber fest und prüft sie mit einer Restore-Probe.

- **RPO App-Datenbank und Transkripte:** höchstens `BACKUP_INTERVAL_SECONDS` (Default 24 h), nur
  mit Profil `backup` und nur, wenn die Sätze den Verlust des Hosts überstehen (regelmäßig
  wegkopieren, den privaten age-Schlüssel getrennt aufbewahren). Aufbewahrt werden die
  `BACKUP_KEEP` neuesten Sätze.
- **RPO Keycloak-Datenbank:** ebenso mit `BACKUP_KEYCLOAK_DB=true`, sonst der Abstand der eigenen
  Dumps (s. [Wiederherstellung](#wiederherstellung)).
- **Originalaufnahmen** (Bucket `uploads`) werden nicht gesichert: Jobs, die beim Verlust noch
  nicht fertig waren, laden die Nutzer neu hoch.
- **Redis** wird nicht gesichert: Ein Verlust kostet die Sitzungen und die Warteschlange;
  unerledigte Jobs dann wie nach einem Restore als fehlgeschlagen markieren.
- **RTO:** manuell, eher Stunden: Host mit Docker (für den GPU-Worker samt NVIDIA-Treiber und
  Container-Toolkit), Images, Restore, Modell-Download beim ersten Job. Am längsten dauert der
  Neubau des GPU-Images (CTranslate2 wird aus dem Quellcode gebaut); ein gesichertes Image spart ihn:

  ```bash
  docker image ls skriptor/worker-gpu                                 # Tag ablesen (IMAGE_TAG)
  TAG=0.3.0
  docker image save "skriptor/worker-gpu:$TAG" | gzip > "worker-gpu-$TAG.tar.gz"
  gunzip -c "worker-gpu-$TAG.tar.gz" | docker image load             # auf dem neuen Host
  ```

  Auf dem neuen Host dann nur die übrigen eigenen Images bauen (`docker compose build api frontend`,
  mit den Profilen auch `keycloak` bzw. `pg-backup`) und mit `docker compose up -d --no-build`
  starten: Ein `up` ohne `--no-build` baut auch das geladene GPU-Image neu (`pull_policy: build`,
  OPERATIONS.md, „Image-Pinning“).

### Durchsatz und Kapazität

- **Ein Worker, ein Job zur Zeit** (`--concurrency=1`): Jobs laufen strikt nacheinander, die
  Wartezeit wächst mit der Warteschlange. Auf der GPU (GB10) ~12× Echtzeit ([GPU.md](GPU.md)), auf
  der CPU ein Vielfaches langsamer. Mehr Durchsatz nur mit weiteren GPUs und Workern
  (OPERATIONS.md, „Skalierung“).
- **Je Datei:** `MAX_UPLOAD_BYTES` (Default 5 GiB) und `MAX_AUDIO_SECONDS` (Default 6 h). Ein Job
  wird 30 min über `MAX_AUDIO_SECONDS` nach seinem Start weich, 40 min darüber hart abgebrochen.
- **Je Nutzer** (Admins ausgenommen): `MAX_ACTIVE_JOBS_PER_USER`, `UPLOAD_RATE_PER_HOUR`,
  `JOB_RATE_PER_HOUR`, `USER_MAX_BATCH_SIZE`. Speicherplatz pro Nutzer und gleichzeitige Uploads
  sind nicht begrenzt.
- **Plattenplatz:** MinIO hält Uploads und Transkripte bis zu ihrem Ablauf, `apicache` jeden
  laufenden Proxy-Upload vollständig, `modelcache` die Modelle (mehrere GB), `./backups/` die
  Sätze (`BACKUP_KEEP` je Art, bei andauernden Teilausfällen bis doppelt so viele). Für jeden Lauf
  kopiert `pg-backup` den Bucket `transcripts` in seinen Arbeitsspeicher (tmpfs). Ein volles
  Laufwerk lässt Uploads und Sicherungen scheitern; eine Warnung für den Plattenplatz gibt es
  nicht.
- **Überwachung:** Healthchecks haben alle Dauerdienste außer Prometheus, und `/api/readyz` prüft
  Postgres, Redis und MinIO. Docker startet einen `unhealthy` Container aber nicht neu, und einen
  Alertmanager gibt es nicht: Die Alert-Regeln des Profils `observability` zeigt nur Prometheus
  selbst (OPERATIONS.md, „Observability“). Regelmäßig prüfen:

  ```bash
  docker compose ps                                                   # STATUS: (healthy)
  curl -k "https://<app>/api/readyz"              # Subpath-Modus: https://<host>/skriptor/api/readyz
  docker compose logs --since 24h pg-backup | grep 'BACKUP FAILED'    # Profil backup
  docker compose exec api python -m app.manage stuck-jobs             # hängende Jobs
  df -h /var/lib/docker                                               # Docker-Datenverzeichnis
  ```

### Bewusst nicht vorgesehen

- **Hochverfügbarkeit** (s. o.).
- **Recovery-Codes für 2FA:** Bei verlorenem Authenticator schaltet ein Admin mit Shell-Zugriff die
  2FA ab, `make reset-totp EMAIL=…` (OPERATIONS.md, „Health / Betrieb“).
- **Prozess-Recycling im Worker:** Der Celery-Kindprozess bleibt bestehen, damit das Modell geladen
  bleibt. Wächst der Speicher des Workers über Wochen (`docker stats`), ihn in einer Ruhephase neu
  starten, vorher [drainen](#worker-drainen).
- **Fertige Images:** Es werden keine Images veröffentlicht; alle, auch das GPU-Image, entstehen per
  `docker compose build` auf dem eigenen Host.
- **Fehlertexte der API** gibt es nur auf Deutsch; die englische Oberfläche zeigt sie unübersetzt.
