[English](../OPERATIONS.md) · **Deutsch** · [Français](../fr/OPERATIONS.md)

# Betrieb & Produktion

Wartung und Störungen (Worker drainen, Secrets rotieren, Wiederherstellung, Betriebsgrenzen):
[RUNBOOKS.md](RUNBOOKS.md).

## Profile

`COMPOSE_PROFILES` steuert, was läuft (in `.env` oder als Env-Var):

| Profil | Zweck |
|---|---|
| `cpu` | CPU-Worker (Dev / Apple Silicon) |
| `gpu` | CUDA-Worker (DGX Spark) — siehe [GPU.md](GPU.md) |
| `keycloak` | gebündelte Keycloak für Dev und Tests, im Produktionsmodus (+ eigene Postgres) |
| `observability` | Prometheus (interne Scrapes) |
| `backup` | verschlüsselte Backups: App-DB, Keycloak-DB, Bucket `transcripts` (siehe „Backups“) |

Kernservices (Proxy, API, Wartungsdienst `maintenance`, Postgres, Redis, MinIO) laufen immer.

## Externe Keycloak in Produktion

Die gebündelte Keycloak ist für Dev und Tests gedacht (ein Knoten, Dev-Realm). In Produktion eine
gehärtete, externe Keycloak nutzen:

1. `keycloak`-Profil **weglassen**.
2. In `.env` setzen:
   ```
   OIDC_ISSUER=https://sso.example.com/realms/<realm>
   OIDC_INTERNAL_URL=https://sso.example.com/realms/<realm>   # falls kein interner Backchannel: = Issuer
   OIDC_CLIENT_ID=skriptor
   OIDC_ADMIN_ROLES=skriptor-admin
   ```
3. Client-Secret in `secrets/oidc_client_secret` hinterlegen.
4. **Keycloak-Client-Konfiguration** (Admin-Checkliste):
   - Confidential Client, Standard-Flow an, Direct Access Grants aus.
   - `pkce.code.challenge.method = S256`.
   - Redirect-URI: `https://<app-domain>/api/auth/oidc/callback`
   - Post-Logout-Redirect-URI: `https://<app-domain>` (+ `/*`)
   - Web-Origin: `https://<app-domain>`
   - **Audience-Mapper** (fügt `skriptor` als `aud` ins Access-Token) — sonst schlägt die Validierung fehl.
   - Nutzer mit **„E-Mail verifiziert“** anlegen (oder die Verify-Email-Aktion aktivieren): Skriptor
     übernimmt nur verifizierte Adressen, sonst erhält das Konto `<sub>@sso.local`.
     `make create-admin` befördert keine SSO-Konten — Admin-Rechte für SSO über die Keycloak-Rolle.
   - Realm-Rollen `skriptor-admin`, `skriptor-user` anlegen und zuweisen (alternativ Client-Rollen
     **des Clients `OIDC_CLIENT_ID`**; gleichnamige Rollen anderer Clients werden ignoriert).
     Die Rolle von SSO-Konten wird bei jeder Anmeldung aus Keycloak übernommen und ist in der
     Admin-Oberfläche nicht änderbar. Sollen sich nur Konten mit `skriptor-user` anmelden können:
     `OIDC_REQUIRED_ROLES=skriptor-user` (siehe „Nur Konten mit bestimmter Rolle“).
   - *Full Scope Allowed* aus (ab Keycloak 26.8 veraltet) und die Realm-Rollen (`skriptor-admin`,
     `skriptor-user`, weitere aus `OIDC_ADMIN_ROLES` und `OIDC_REQUIRED_ROLES`) per Scope-Mapping
     freigeben: *Client scopes → `<Client>-dedicated` → Scope*; prüfen mit *Client scopes →
     Evaluate*. Client-Rollen des eigenen Clients brauchen kein Mapping.
5. **Optional: nur SSO** mit `LOCAL_LOGIN_ENABLED=false` in `.env`, danach
   `docker compose up -d api`. Die Anmeldeseite zeigt dann nur den SSO-Button,
   `POST /api/auth/login` antwortet mit `403`, und offene Passwort-Sitzungen enden beim nächsten
   Request. Vorher muss sich ein SSO-Konto mit Admin-Rolle einmal angemeldet haben
   (`docker compose exec api python -m app.manage list-users` zeigt es als `admin keycloak`).
   Ohne `OIDC_ENABLED=true` bleibt die lokale Anmeldung trotzdem an, damit sich niemand aussperrt
   (Warnung `local_login_kept_on` im api-Log).
   Bootstrap-Admin und `make create-admin` arbeiten unverändert; die so angelegten lokalen Konten
   können sich aber erst wieder anmelden, wenn die lokale Anmeldung an ist. Notzugang:
   `LOCAL_LOGIN_ENABLED=true` setzen, `docker compose up -d api`, dann
   `make create-admin EMAIL=…`. Die E-Mail eines lokalen Kontos (auch `BOOTSTRAP_ADMIN_EMAIL`)
   darf nicht die verifizierte Adresse eines SSO-Kontos sein, sonst lehnt Skriptor dessen ersten
   SSO-Login ab.

## Subpath-Deployment hinter einem externen Caddy (your-host.example/skriptor/)

Für den Betrieb auf der DGX Spark läuft die App **unter einem Pfad** neben anderen
Diensten auf demselben Host (z. B. einer bestehenden Web-App auf `/` und einer API unter
`/internal`). Der externe Caddy tunnelt
`your-host.example/skriptor/*` an den Caddy dieses Stacks. In diesem Modus laufen alle
Komponenten unter **einer Origin**; Uploads/Downloads gehen über die API (Proxy-Modus),
sodass MinIO keine eigene Route braucht.

> **Das Segment ist frei wählbar.** Dieser Abschnitt nutzt durchgängig `/skriptor`,
> andere Stellen (README, CHANGELOG) zeigen `/whisperx` — beides sind nur Beispiele.
> Entscheidend ist, dass **`BASE_PATH`, `BASE_SEG`, `VITE_BASE_PATH`, `KC_RELATIVE_PATH`,
> `KC_HOSTNAME_URL`, `APP_PUBLIC_URL` und die `handle`-Blöcke im äußeren Proxy dasselbe
> Segment verwenden**. Mischt man zwei Werte, endet man bei 404 bzw. einer weißen Seite.

**1. `.env` für den Subpath-Modus:**
```
COMPOSE_PROFILES=gpu                 # gpu auf der Spark; lokal cpu (+ keycloak, s. u.)
BASE_PATH=/skriptor
BASE_SEG=skriptor
VITE_BASE_PATH=/skriptor/
STORAGE_PROXY_MODE=true
CADDYFILE=Caddyfile.subpath
APP_HOSTNAME=your-host.example
APP_PUBLIC_URL=https://your-host.example/skriptor
MAX_UPLOAD_SIZE=5GB
# dieser Caddy auf hohen Ports, da der externe Caddy 80/443 belegt — nur auf
# Loopback, damit niemand den externen Proxy umgeht (Docker-Ports umgehen ufw):
CADDY_BIND_ADDRESS=127.0.0.1
CADDY_HTTP_PORT=8080
CADDY_HTTPS_PORT=8443
# SSO über einen externen IdP (empfohlen, s. „Externe Keycloak in Produktion“):
OIDC_ENABLED=true
OIDC_ISSUER=https://sso.example.com/realms/your-realm
OIDC_INTERNAL_URL=https://sso.example.com/realms/your-realm
# Alternativ die gebündelte Keycloak — nur gehärtet (scripts/patch-keycloak-realm.py):
#   COMPOSE_PROFILES=gpu,keycloak
#   KC_HOSTNAME_URL=https://your-host.example/skriptor/auth   # VOLLE URL inkl. Pfad
#   KC_RELATIVE_PATH=/skriptor/auth                           # Build-Argument (s. u.)
#   OIDC_ISSUER=https://your-host.example/skriptor/auth/realms/skriptor
#   OIDC_INTERNAL_URL=http://keycloak:8080/skriptor/auth/realms/skriptor
```
Starten: `make secrets && docker compose up -d --build`. Wichtig: `VITE_BASE_PATH` ist ein
**Build-Argument** — nach Änderung das Frontend neu bauen (`docker compose build frontend`).
Dasselbe gilt für `KC_RELATIVE_PATH` und das Keycloak-Image (`docker compose build keycloak`);
ohne Neubau verweigert die gebündelte Keycloak den Start (`build time options have values that
differ from what is persisted`).
Einen eigenen Modus-Schalter gibt es nicht: Den Subpfad-Modus ergeben `CADDYFILE`,
`BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` und `STORAGE_PROXY_MODE` zusammen. Ein
`DEPLOY_MODE` aus älteren `.env`-Dateien wurde nie ausgewertet und kann entfallen.

**2. Vertrag mit dem äußeren Proxy (dein bestehender Reverse-Proxy).**
Sechs Regeln — jede davon hat in der Praxis genau einen typischen Fehlschlag:

1. **Prefix NICHT strippen** → `handle`, *nicht* `handle_path`. Der innere Caddy strippt selbst.
   Wird gestrippt, greift keiner seiner Matcher.
2. **`header_up Host <APP_HOSTNAME>` ist Pflicht.** Der innere Caddy routet über den
   HTTP-Host; per Default sendet `reverse_proxy` die Dial-Adresse (`skriptor-caddy-1:443`)
   als Host → kein Site-Block trifft zu → **leere `200`-Antwort** (`Content-Length: 0`,
   weiße Seite). `tls_server_name` setzt nur den **TLS-SNI** (welches Zertifikat) und
   ersetzt das *nicht* — bei `tls internal` brauchst du **beides**.
3. **Redirect-Ziele als volle URL.** `redir /skriptor/ 302` wird falsch geparst: Caddy
   liest das führende `/skriptor/` als **Pfad-Matcher** und `302` als Ziel → der Redirect
   feuert nie. Deshalb `redir https://<host>/skriptor/ 302`.
4. **Spezifische Blöcke vor dem Catch-all**, und den Catch-all in `handle { … }` wickeln
   (ein nackter `reverse_proxy` kollidiert mit den `handle`-Blöcken). Blöcke **mehrzeilig**
   schreiben: `{ … }` mit Inhalt auf derselben Zeile wird von Caddy nicht geparst
   (`Unexpected next token after '{' on same line`).
5. **Client-IP: `header_up X-Forwarded-For {remote_host}`** im äußeren Proxy (überschreibt statt
   anzuhängen) und `TRUSTED_PROXIES` im Skriptor-Stack auf das Netz des äußeren Proxys einengen
   (`docker network inspect <netz> --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}'`).
   Sonst teilen sich alle Nutzer die IP des äußeren Proxys → ein gemeinsames Login-Rate-Limit,
   wertlose Audit-IPs.
6. **Ab Caddy 2.11.6: Idle-Timeouts global anheben.** Neuere Caddy-Versionen brechen einen
   Request- oder Response-Body ab, der 1 Minute stockt → große Uploads enden mit `502`. Im
   globalen Optionsblock des äußeren Caddy setzen (ein `timeouts` pro Route reicht nicht, der
   Server-Default hat Vorrang):
   ```
   {
       servers {
           timeouts {
               read_body_idle 5m
               write_idle 5m
           }
       }
   }
   ```

```
your-host.example {
    # bestehende Dienste (Beispiel)
    handle /internal* {
        reverse_proxy <anderer-dienst>
    }

    # /skriptor ohne Slash -> /skriptor/  (Ziel MUSS eine volle URL sein)
    handle /skriptor {
        redir https://your-host.example/skriptor/ 302
    }

    # Skriptor unter /skriptor/ — Prefix NICHT strippen:
    handle /skriptor/* {
        reverse_proxy https://127.0.0.1:8443 {
            transport http {
                tls_insecure_skip_verify        # innerer Caddy nutzt eine interne CA
                tls_server_name your-host.example
            }
            header_up Host your-host.example    # ohne das: leere 200-Antwort
            header_up X-Forwarded-For {remote_host}   # autoritativ: echte Client-IP
        }
    }

    # bestehende Haupt-App zuletzt (Catch-all)
    handle {
        reverse_proxy <haupt-app>
    }
}
```
**Upstream-Adresse:** Läuft dein äußerer Proxy als *Container*, sprich den inneren Caddy über
das geteilte Docker-Netz mit seinem **Container-Namen und Port 443** an
(`https://skriptor-caddy-1:443`) — der veröffentlichte Host-Port ist dann irrelevant. Läuft er
direkt auf dem Host, nimm `https://127.0.0.1:${CADDY_HTTPS_PORT}` (Default `8443`).

**Host-Ports absichern (`CADDY_BIND_ADDRESS`):** Von Docker veröffentlichte Ports laufen an
ufw vorbei. Ohne `CADDY_BIND_ADDRESS` lauscht dieser Caddy auf **allen** Interfaces, und jeder
im Netz erreicht `https://<host>:8443/` direkt — am äußeren Proxy (Zugriffsregeln, Logging)
vorbei. Im Subpath-Modus daher `CADDY_BIND_ADDRESS=127.0.0.1` setzen; ein äußerer Proxy auf
dem Host und lokale Tests (`https://127.0.0.1:8443`, `scripts/e2e_smoke.py`) funktionieren
weiter. Ein *containerisierter* äußerer Proxy, der den Host-Port über die Bridge-Gateway-IP
bzw. `host.docker.internal` anspricht, erreicht Loopback **nicht** — dann das geteilte
Docker-Netz nutzen (s. o.). Vor Docker Engine 28.0 konnten Hosts im selben L2-Segment auch an
`127.0.0.1` veröffentlichte Ports erreichen.

**3. Verifikationsstand:**
- ✅ **Auf einer DGX Spark (GB10) im Betrieb verifiziert:** Subpath-Routing hinter einem
  externen Caddy, lokale Anmeldung mit auf den Subpath gescopten Cookies, CSRF,
  Proxy-Upload/-Download, GPU-Transkription **inkl. Sprechererkennung**
  (~12× Echtzeit, siehe [GPU.md](GPU.md)), sowie die gebündelte Keycloak unter
  `/<segment>/auth` inklusive korrekt ausgelieferter Assets.
- ⚠️ **Offen:** der vollständige **SSO-Login-Durchstich** über die *gebündelte* Keycloak unter
  dem Subpath. Das Realm muss dafür **vor dem ersten Start** gepatcht werden, sonst scheitert
  der Login mit `Invalid parameter: redirect_uri` bzw. `invalid_client`:
  `python3 scripts/patch-keycloak-realm.py --public-url https://your-host.example/skriptor`
  und in `.env` `KEYCLOAK_REALM_FILE=./keycloak/realm-skriptor.local.json` setzen
  (Redirect-URIs/Web-Origins für den Host, zufälliges Secret in `secrets/oidc_client_secret`,
  Demo-User entfernt). Ein bereits importiertes Realm aktualisiert `--import-realm` **nicht**
  (dann Admin-Konsole bzw. `kcadm.sh`). Für Produktion ist eine **externe Keycloak** die robuste Wahl
  (`OIDC_ISSUER`/`OIDC_INTERNAL_URL` darauf zeigen, `keycloak`-Profil weglassen).

### Gebündelte Keycloak härten

- **Produktionsmodus:** Die Keycloak startet mit `kc.sh start --optimized` aus einem lokal
  gebauten Image (`keycloak/Dockerfile`: Versions-Pin, Datenbank, Health-Endpunkt und
  `KC_RELATIVE_PATH` als Build-Optionen). Öffentliche URLs kommen nur aus `KC_HOSTNAME_URL`
  (`KC_HOSTNAME_STRICT=true`), TLS endet an Caddy (`KC_HTTP_ENABLED`,
  `KC_PROXY_HEADERS=xforwarded`), und `KC_CACHE=local` hält den einzelnen Knoten aus jedem Cluster
  heraus; Sitzungen liegen in der Datenbank und überstehen Neustarts. Nach einer Änderung an
  `KC_RELATIVE_PATH` oder `keycloak/Dockerfile`: `docker compose up -d --build keycloak`
  (`docker compose pull` überspringt den Dienst). Bestehende Installationen von `start-dev`
  wechseln ohne Migration: gleiche Keycloak-Version, gleiche Datenbank; Realm, Nutzer und
  Sitzungen bleiben. `scripts/test-keycloak-prod.sh` baut und startet sie für Multihost und
  Subpfad (CI).
- **Admin-Konsole / Master-Realm:** Caddy beantwortet `…/admin/*` und `…/realms/master/*`
  mit `403`, außer für Client-IPs aus `KC_ADMIN_ALLOW` (CIDRs, leerzeichengetrennt;
  Default `private_ranges`) — z. B. nur das VPN-Netz der Admins. Im Subpath-Modus sieht
  Caddy die echte Client-IP nur, wenn `TRUSTED_PROXIES` das Netz des äußeren Proxys enthält.
  Notzugang ohne Proxy: `kcadm.sh` per `docker compose exec keycloak …`.
  Pfade mit `;` beantwortet Caddy dort mit `400`: Keycloak vor 26.8 ignoriert
  `;`-Pfadparameter, die der Matcher mitliest. `scripts/test-kc-admin-block.sh` prüft die
  Sperre (CI).
- **Brute-Force-Schutz:** das mitgelieferte Realm aktiviert ihn (temporäre Sperre ab 10
  Fehlversuchen, 1 min steigend bis 15 min). `--import-realm` überspringt ein **bereits
  existierendes** Realm — für Bestandsinstallationen (und immer für `master`) einmalig setzen:
  ```
  docker compose exec keycloak bash -c '
    K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"
    $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
    for r in skriptor master; do
      $K update realms/$r $C -s bruteForceProtected=true -s permanentLockout=false \
        -s failureFactor=10 -s waitIncrementSeconds=60 -s maxFailureWaitSeconds=900 \
        -s maxDeltaTimeSeconds=43200
      $K get realms/$r $C --fields realm,bruteForceProtected,failureFactor
    done
    rm -f /tmp/kcadm.config'
  ```
  (fragt das Keycloak-Admin-Passwort ab; Default in `secrets/keycloak_admin_password`).
  Gesperrte Konten entsperren: Admin-Konsole → Benutzer → *Unlock* bzw.
  `$K delete attack-detection/brute-force/users -r skriptor $C`.
- **Rollen im Token (Scope-Mapping statt *Full Scope Allowed*):** Keycloak 26.8 markiert den
  Client-Schalter *Full Scope Allowed* als veraltet und loggt bei jeder Token-Ausgabe für einen
  Client, der ihn noch nutzt, eine Warnung (`…TokenEndpoint.full-scope-allowed`). Das
  mitgelieferte Realm schaltet ihn am Client `skriptor` aus und gibt per Scope-Mapping nur die
  Realm-Rollen `skriptor-admin` und `skriptor-user` frei: Das Access-Token trägt nur noch diese
  statt aller Rollen des Nutzers (`offline_access`, `default-roles-skriptor`, `account`-Rollen).
  Rollen des Clients `skriptor` selbst stehen immer im Token. Bestandsrealms einmalig umstellen
  (erst die Scope-Mappings, dann der Schalter; bricht bei einem Fehler vorher ab):
  ```
  docker compose exec keycloak bash -c '
    set -e; K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"; R="-r skriptor"
    trap "rm -f /tmp/kcadm.config" EXIT
    $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
    CID=$($K get clients $R $C -q clientId=skriptor --fields id --format csv --noquotes)
    ROLES=""
    for r in skriptor-admin skriptor-user; do
      ROLES="$ROLES${ROLES:+,}$($K get roles/$r $R $C --fields id,name)"
    done
    echo "[$ROLES]" | $K create clients/$CID/scope-mappings/realm $R $C -f -
    $K update clients/$CID $R $C -s fullScopeAllowed=false
    $K get clients/$CID $R $C --fields clientId,fullScopeAllowed --format csv --noquotes
    $K get clients/$CID/scope-mappings/realm $R $C --fields name --format csv --noquotes'
  ```
  Die Ausgabe muss mit `skriptor,false` und den beiden Rollen enden; ein zweiter Lauf schadet
  nicht. Nennen `OIDC_ADMIN_ROLES` oder `OIDC_REQUIRED_ROLES` weitere Realm-Rollen, gehören sie in
  die `for`-Liste: Skriptor übernimmt die Rolle bei jedem SSO-Login aus dem Token, ohne
  Scope-Mapping verlieren SSO-Admins dort ihre Admin-Rechte, und Anmeldungen ohne die Pflichtrolle
  werden abgewiesen. Gilt ab dem nächsten ausgestellten Token; zurück mit
  `$K update clients/$CID $R $C -s fullScopeAllowed=true`. Die eingebauten Clients `admin-cli` und
  `security-admin-console` (Realm `master`) nicht umstellen: Keycloak nimmt sie von der Warnung
  aus, und ohne *Full Scope Allowed* kann die Anmeldung an der Admin-Konsole scheitern.

## TLS / Domains

Dev nutzt Caddys interne CA (`tls internal`, fest in den Caddyfiles; einen `.env`-Schalter
dafür gibt es nicht, ein `TLS_MODE` aus älteren `.env`-Dateien wurde nie ausgewertet).
Für Produktion in `caddy/Caddyfile`:
- `*.localhost`-Hostnamen durch echte Domains ersetzen (`APP_HOSTNAME`, `AUTH_HOSTNAME`, `S3_HOSTNAME`).
- `tls internal`-Zeilen entfernen → Caddy holt automatisch Let's-Encrypt-Zertifikate.
- Im globalen Block `email <address>` setzen (ACME).
- DNS der Domains auf den Host zeigen lassen, Ports 80/443 erreichbar.
- **HSTS** (`HSTS_VALUE`, Default `max-age=31536000`): gilt nur für diesen Host, nicht für
  seine Subdomains. `includeSubDomains` erst anhängen, wenn **alle** Subdomains dauerhaft HTTPS
  sprechen. `preload` nur, wenn `APP_HOSTNAME` die Hauptdomain ist und diese bewusst in die
  Preload-Liste der Browser (hstspreload.org) soll: Der Eintrag gilt für alle Subdomains und
  lässt sich nur über Monate wieder entfernen. Beispiel:
  `HSTS_VALUE="max-age=31536000; includeSubDomains; preload"`. Im Subpath-Modus gilt HSTS für
  den **ganzen** Host, also auch für die anderen Apps hinter dem äußeren Proxy; strengere Werte
  mit dessen Betreiber abstimmen. Danach `docker compose up -d caddy`.

## Secrets

- `make secrets` erzeugt starke Zufallswerte in `./secrets/` — **Verzeichnis `0700`, Dateien
  `0644`**, gitignored. Das World-Read-Bit ist Absicht: die Container laufen als non-root
  (uid 10001) und können bind-gemountete Secrets auf nativem Linux sonst nicht lesen
  (`SettingsError … from SecretsSettingsSource`). Geschützt wird durch das `0700`-Verzeichnis.
- **Vor Produktion neu erzeugen** und `secrets/oidc_client_secret` auf das echte Client-Secret setzen.
- **Optionale Secrets** `secrets/hf_token` (Sprechererkennung) und `secrets/smtp_password`
  (SMTP-Relay mit Anmeldung) legt `make secrets` leer an. Compose bindet `hf_token` nur in die
  Worker ein, `smtp_password` in die Worker und die API (Freigabe-Mails im Pilotmodus); migrate und
  maintenance bekommen keines. Alternativ stehen die Werte als `HF_TOKEN` bzw. `SMTP_PASSWORD` in
  `.env`: ein nicht-leerer Wert dort hat Vorrang, ein leerer gilt als nicht gesetzt. Mit dem Token
  in der Datei zusätzlich `DIARIZATION_ENABLED=true` in `.env` setzen (die API sieht den Token
  nicht). Nach dem Ändern einer Datei die Dienste neu erzeugen, die sie nutzen
  (`docker compose up -d --force-recreate api worker`, GPU: `api worker-gpu`).
  **Beim Update** auf diese Version muss `secrets/smtp_password` existieren, sonst starten API und
  Worker nicht: `make secrets` ergänzt fehlende Dateien und überschreibt keine (es gibt nur
  gerade neu erzeugte Passwörter aus, bestehende nennt es nur mit ihrer Datei), oder
  `touch secrets/smtp_password && chmod 644 secrets/smtp_password`.
- **MinIO:** `minio_access_key`/`minio_secret_key` sind die **Root**-Zugangsdaten; nur `minio` und
  `minio-init` mounten sie. api, migrate, maintenance und Worker nutzen den Service-User aus
  `minio_app_access_key`/`minio_app_secret_key` (im Container unter den Namen
  `/run/secrets/minio_access_key|minio_secret_key`, die die App liest). Seine Policy `skriptor-app`
  erlaubt nur Objekte in den beiden Buckets und deren Lifecycle (die Regeln setzt maintenance, siehe
  „Aufbewahrung & Pilotmodus“): kein Admin-API, keine anderen Buckets, kein Anlegen oder Löschen
  von Buckets. `minio-init` legt Buckets, User und Policy bei jedem `up` an bzw. aktualisiert sie;
  schlägt ein Schritt fehl, starten api, maintenance und Worker nicht
  (`docker compose logs minio-init`). Ist MinIO nicht erreichbar oder lehnt es die
  Root-Zugangsdaten ab (z. B. nach neu erzeugtem `secrets/minio_secret_key` bei bestehendem
  Datenvolume), nennt `minio-init` den Grund und gibt nach etwa 2 Minuten auf. Es bricht auch ab,
  wenn der Service-User gesperrt ist (es entsperrt ihn nicht wieder) oder mehr Rechte als
  `skriptor-app` hat (weitere Policies oder Gruppen; mit `mcx admin policy detach …` bzw.
  `mcx admin group rm …` entfernen). **Beim Update** auf diese Version vor dem `up`
  `make secrets` ausführen (ergänzt `minio_app_access_key`/`minio_app_secret_key` und überschreibt
  nichts; `make up`/`make up-gpu` tun das selbst), sonst bricht Compose ab und die alten Container
  laufen mit den Root-Zugangsdaten weiter. Mit Overlay-Dateien (`-f`, `COMPOSE_FILE`) prüfen, dass
  keine die Root-Secrets wieder an api, maintenance oder Worker hängt (ein `- minio_access_key` im
  Overlay gewinnt still), erwartet `['minio', 'minio-init']`:

  ```bash
  docker compose config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]; print(sorted(n for n, v in s.items() if {x["source"] for x in v.get("secrets", [])} & {"minio_access_key", "minio_secret_key"}))'
  ```
- **MinIO direkt bedienen** (`mcx`, mit den Root-Zugangsdaten aus `minio-init`, nicht in der
  Prozessliste):

  ```bash
  mcx() { docker compose run --rm --no-deps -T --entrypoint /bin/sh minio-init -c \
    'printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" \
       | mc alias set local http://minio:9000 >/dev/null && mc "$@"' mc "$@"; }
  mcx admin user info local "$(cat secrets/minio_app_access_key)"   # PolicyName: skriptor-app
  mcx ilm rule ls local/uploads
  ```
- **Service-User rotieren** (nur das Secret; ein neuer Access-Key ließe den alten User aktiv
  zurück): `rm secrets/minio_app_secret_key && make secrets`, dann
  `docker compose run --rm minio-init` (setzt das neue Secret) und api, maintenance und Worker neu
  erzeugen: `docker compose up -d --no-deps --force-recreate api maintenance worker`, auf dem
  GPU-Host `docker compose up -d --no-deps --force-recreate api maintenance worker-gpu` (ein
  genannter Dienst startet auch außerhalb der aktiven Profile, `worker` dort also den CPU-Worker);
  mit Profil `backup` zusätzlich `pg-backup`, das den Bucket mit demselben User liest.
  Dazwischen schlagen Speicherzugriffe kurz fehl.
- **Service-User kompromittiert:** sperren, neue Keys, alten User löschen. `minio-init` entsperrt
  den alten User nicht und legt den neuen an:

  ```bash
  old="$(cat secrets/minio_app_access_key)"
  mcx admin user disable local "$old"
  rm secrets/minio_app_access_key secrets/minio_app_secret_key && make secrets
  docker compose run --rm minio-init
  docker compose up -d --no-deps --force-recreate api maintenance worker   # GPU-Host: worker-gpu; Profil backup: + pg-backup
  mcx admin user remove local "$old"
  ```
- **Prod-Fail-Fast:** Mit `ENVIRONMENT=prod` verweigern api, migrate und Worker den Start, wenn
  `app_secret_key` kürzer als 32 Zeichen ist, `postgres_password`/`redis_password`/MinIO-Keys leer
  bzw. Platzhalter sind, `COOKIE_SECURE=false` gesetzt ist oder bei `OIDC_ENABLED=true` noch das
  öffentliche Dev-Client-Secret in `secrets/oidc_client_secret` steht. Die Meldung nennt nur
  Feldnamen, nie Werte. **Achtung:** `app_secret_key` einer bestehenden Instanz **nicht** neu
  erzeugen — daraus werden per HKDF getrennte Schlüssel für TOTP (gespeicherte 2FA-Secrets würden
  unlesbar, Konten mit 2FA könnten sich nicht mehr anmelden) und CSRF-Signaturen abgeleitet.
  Rotation aller Secrets, für diesen Schlüssel nur im Notfall:
  [RUNBOOKS.md](RUNBOOKS.md#secrets-rotieren).
- Für echte Secret-Verwaltung (Vault, Docker Swarm/K8s Secrets) die `secrets:`-Einträge in
  `docker-compose.yml` auf externe Quellen umstellen.

## Eingeschränkte DB-Rolle für api, Wartungsdienst und Worker (optional)

Standardmäßig verbinden sich api, `maintenance`, Worker und `migrate` als `POSTGRES_USER`. Das
Postgres-Image legt dieses Konto als **Superuser** an, dem alle Tabellen gehören. Ist
`POSTGRES_APP_USER` in `.env` gesetzt, verbinden sich api, `maintenance` und Worker (auch
`docker compose exec api python -m app.manage …` und die `make`-Befehle für Aufbewahrung und
Löschjournal) stattdessen als eigene Rolle, die nur Zeilen lesen und schreiben darf (`SELECT`,
`INSERT`, `UPDATE`, `DELETE`): kein DDL, kein `TRUNCATE`, keine Superuser-Rechte wie
`COPY … TO PROGRAM` oder das Lesen von Serverdateien, `alembic_version` nur lesend. Mehr brauchen
Löschläufe, Pseudonymisierung und Löschjournal nicht. Das Owner-Passwort liegt dann nicht mehr in
diesen Containern. `migrate` und `pg-backup` bleiben Owner: Nach jedem `alembic upgrade` legt
`migrate` die Rolle an bzw. setzt ihr Passwort und ihre Rechte neu, in derselben Transaktion wie die
Migrationen (`app/db_roles.py`). Das gilt auch für bestehende Volumes, denn die Init-Skripte des
Images laufen nur bei leerem Datenverzeichnis.

```bash
make secrets                                  # legt nur das fehlende secrets/postgres_app_password an
echo 'POSTGRES_APP_USER=skriptor_app' >> .env
docker compose up -d                          # migrate legt die Rolle an, die Dienste verbinden neu
docker compose exec postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB> \
  -c '\du skriptor_app' -c '\dp audit_events'  # skriptor_app=arwd, keine Attribute
```

- **Voraussetzungen:** Der Rollenname besteht aus Kleinbuchstaben, Ziffern und `_`, beginnt nicht
  mit `pg_` und unterscheidet sich von `POSTGRES_USER`. Das Passwort hat mindestens 16 Zeichen
  (`make secrets`: 64 Hex-Zeichen). Eine schon vorhandene Rolle dieses Namens darf weder
  Superuser sein noch weitere Attribute oder Rollenmitgliedschaften haben. Sonst bricht `migrate`
  ab (die Migrationen werden zurückgerollt), und api, `maintenance` und Worker starten nicht.
- **Passwort rotieren:** `secrets/postgres_app_password` ersetzen, dann
  `docker compose run --rm migrate` und
  `docker compose up -d --force-recreate api maintenance worker` (GPU: `worker-gpu`).
- **Zurück zum Owner:** `POSTGRES_APP_USER` aus `.env` entfernen und `docker compose up -d`. Die Rolle
  kann bleiben; entfernen als Owner mit `DROP OWNED BY skriptor_app; DROP ROLE skriptor_app;`.
- **Restore:** `pg_dump` enthält keine Rollen. Auf einem frischen Cluster fehlt die Rolle, und
  `pg_restore --exit-on-error` bräche bei `GRANT … TO skriptor_app` ab; ein Dump von vor der
  Umstellung enthält gar keine Rechte für die Rolle. Deshalb in Schritt 3 von „Restore“ (Abschnitt
  „Backups“) `pg_restore` zusätzlich `--no-privileges` geben; das anschließende
  `docker compose run --rm migrate` legt Rolle und Rechte neu an.
- **Grenzen:** Die Rolle liest und ändert weiterhin alle Zeilen der App, also Konten (auch
  `app_role`), Jobs und das Audit-Log (`audit_events`, auch `UPDATE`/`DELETE`). Sie verhindert
  Superuser-Missbrauch und Schemaänderungen aus einer kompromittierten api, einem kompromittierten
  Wartungsdienst oder Worker, nicht die Manipulation von App-Daten.

## Image-Pinning

Fremd-Images sind als **Tag + Multi-Arch-Index-Digest** gepinnt (`name:tag@sha256:…`), in
`docker-compose.yml` und in den `FROM`-Zeilen von `backend/Dockerfile`, `frontend/Dockerfile`,
`backup/Dockerfile`, `minio/Dockerfile` und `keycloak/Dockerfile`, dazu das BuildKit-Frontend in
der `# syntax=`-Zeile von `backend/Dockerfile`.
Docker lädt nach dem Digest (gleiches Pin für amd64 und arm64); der Tag nennt die Version.
Dependabot hebt Tag und Digest gemeinsam an und schlägt auch einen neuen Digest vor, wenn ein
Tag mit Basis-Sicherheitsupdates neu gebaut wurde. Manuell bleiben: Majors, Python-Minors,
Prometheus außerhalb der LTS-Linie, das BuildKit-Frontend `docker/dockerfile` (Dependabot liest
die `# syntax=`-Zeile nicht) und der BuildKit-Daemon, mit dem die CI die Images baut
(`driver-opts: image=moby/buildkit:…` in `.github/workflows/ci.yml`; Digest eines Releases, das
mindestens 7 Tage alt ist, per `docker buildx imagetools inspect moby/buildkit:vX.Y.Z`). Die CI
(`scripts/check-image-pins.py`) lehnt Fremd-Images ohne Digest ab: Compose-Images, die kein
Compose-Dienst selbst baut, die `# syntax=`-Zeile und jedes Image, das ein Dockerfile nennt
(`FROM`, `COPY --from`, `RUN --mount=…,from=…`). Als Build-Stage gilt nur ein Name, den ein
vorheriges `FROM … AS` deklariert; ein nackter Name wie `redis` ist ein Image.

Die eigenen Images (`skriptor/api`, `skriptor/worker-cpu`, `skriptor/worker-gpu`,
`skriptor/frontend`, `skriptor/backup`, `skriptor/minio`) baut Compose immer aus dem Quellcode
und lädt sie nie
(`pull_policy: build`). Der Name `skriptor/…` zeigt auf Docker Hub, der Namensraum `skriptor`
dort gehört nicht zu diesem Projekt: Ohne die Einstellung würde `docker compose pull` (und `up`,
solange das Image lokal fehlt) ein fremdes Image dieses Namens laden und mit den Secrets starten.
Folgen:

- `docker compose pull` meldet diese Dienste als `Skipped` und lädt nur die Fremd-Images.
- Jedes `docker compose up` und `docker compose run` baut sie neu, wie `--build` (das `make up`
  ohnehin setzt). Aus dem Build-Cache dauert das Sekunden; nach `docker builder prune` baut der
  GPU-Worker auch CTranslate2 neu. `--no-build` startet mit den vorhandenen Images, ohne zu bauen
  (so startet der Rollback unter „Updates & Rollback“ die Images des alten Tags).
- `--pull always` an `up` oder `run` ohne `--build` hebt `pull_policy` auf und lädt die
  `skriptor/*`-Images doch von Docker Hub: nicht verwenden.
- Die gebündelte Keycloak (`keycloak/Dockerfile`) hat keinen Image-Namen, Compose lädt sie also
  ebenfalls nie. Sie hat bewusst kein `pull_policy: build`: Ein `up` ohne `--build` behält ihr
  gebautes Image, eine angehobene Keycloak-Version (irreversible Schema-Migration) startet erst
  mit `--build` (s. u.).

Von Hand erneuern (Tag und Digest immer gemeinsam ändern, die drei `postgres`-Pins gleich halten):

```bash
docker buildx imagetools inspect postgres:17.12-alpine          # linux/amd64 und linux/arm64?
docker buildx imagetools inspect postgres:17.12-alpine --format '{{.Manifest.Digest}}'
```

Per Digest geladene Images erscheinen in `docker images` ohne Tag (`<none>`): zwischen
`docker compose pull` und `up` kein `docker image prune` laufen lassen.

Caddy vor 2.11.6 kennt die `timeouts`-Optionen der Caddyfiles nicht: Ein Caddy-Rückweg auf
eine ältere Version braucht auch die Caddyfiles dieses Stands.

Minor-/Patch-Updates von Postgres und Redis laufen in-place, ohne Dump/Restore. **Keycloak**
migriert beim ersten Start einer neuen Version sein Datenbankschema und die Realm-Daten
irreversibel, auch bei Patch-Versionen (26.8.2: neuer Client-Scope `kc-admin-api` in jedem Realm,
ohne den die Admin-REST-API ein Token ablehnt; `kcadm.sh` über `admin-cli` wie in dieser Anleitung
bekommt ihn automatisch, eigene Clients für die Admin-API brauchen ihn). Vorher sichern:

```bash
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > kc-$(date +%F).dump
```

Die Version steht in der `FROM`-Zeile von `keycloak/Dockerfile`; nach dem Anheben
`docker compose up -d --build keycloak` (ein `up` ohne `--build` behält das gebaute Image).

Das Image allein zurückzusetzen reicht **nicht**: Die alte Version startet auf dem migrierten
Schema scheinbar gesund, der Login endet aber mit HTTP 500. Rückweg nur mit dem Dump (Änderungen
seit dem Upgrade gehen verloren):

```bash
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < kc-<datum>.dump
# alte FROM-Zeile in keycloak/Dockerfile wiederherstellen, dann:
docker compose up -d --build keycloak
```

Danach die Login-Seite aufrufen; `docker compose logs keycloak` darf kein
`Possibly incorrect state of migration` enthalten.

### Sicherheitsupdates beim Neubau

`backend/Dockerfile` (api, CPU-Worker), `frontend/Dockerfile`, `backup/Dockerfile` und
`minio/Dockerfile` (`minio`, `minio-init`) spielen beim Build die Debian- bzw.
Alpine-Sicherheitsupdates ein, die im gepinnten Basis-Image noch fehlen
(`apt-get upgrade`, `apk upgrade`). Docker legt diese Schicht in den Build-Cache: Jedes spätere
`docker compose up`, `run` oder `build` (auch `make up`) nimmt sie von dort, solange sich
Basis-Image und Build-Argument nicht ändern, und bringt **keine** neueren Pakete. Die CI baut die
Schicht bei jedem Lauf neu (Build-Argument `OS_UPGRADE_CACHE_BUST` = Run-ID) und prüft die Images
mit Trivy.

Frische Updates holen: in der `.env` `OS_UPGRADE_CACHE_BUST` auf einen neuen Wert setzen (z. B.
das Datum, `OS_UPGRADE_CACHE_BUST=2026-12-04`), dann wie bei jedem Update (Worker vorher drainen,
„Updates und Neustarts ohne Jobverlust (Drain)“):

```bash
docker compose up -d --build
```

- **Der Wert bleibt in der `.env`.** Compose baut die eigenen Images bei jedem `up` und `run`
  neu (`pull_policy: build`); ohne den Wert (Default `0`) nähme es wieder die alte Schicht aus dem
  Cache. Ein einmaliges `docker compose build --build-arg OS_UPGRADE_CACHE_BUST=…` hält deshalb
  nur bis zum nächsten `up`.
- Neu gebaut werden die Upgrade-Schicht und alles danach (im api-Image auch die
  Python-Abhängigkeiten, im CPU-Worker torch und der ML-Stack), der Rest kommt aus dem Cache.
- Die neuen Images ersetzen die unter dem aktuellen `IMAGE_TAG`; der Quellstand ist derselbe. Wer
  die bisherigen für einen Rollback behalten will, setzt zugleich einen neuen `IMAGE_TAG` („Updates
  & Rollback“).
- Alternative: `docker compose build --no-cache`, dann `docker compose up -d`. Das baut alle aktiven
  Images ohne Cache neu und bleibt danach im Cache, dauert aber länger (mit dem GPU-Worker auch
  CTranslate2).
- Der GPU-Worker (`backend/Dockerfile.gpu`) hat keine Upgrade-Schicht; sein Basis-Image (NGC)
  wird von Hand angehoben (docs/de/GPU.md), seine apt-Schichten erneuert nur `--no-cache`. Die
  gebündelte Keycloak hat keinen Paketmanager; Keycloak veröffentlicht Neubauten mit
  Basis-Updates als Tag `X.Y.Z-N`, die Dependabot vorschlägt. Die übrigen Fremd-Images laufen
  unverändert; ihre Updates kommen als neue Tags bzw. Digests über Dependabot (Postgres, Redis,
  Caddy, Prometheus). MinIO-Server und -Client kommen als Alpine-Pakete mit der Upgrade-Schicht
  von `minio/Dockerfile`; ein neuer Alpine-Build von MinIO erreicht den Host also mit einem neuen
  `OS_UPGRADE_CACHE_BUST`.

## Updates & Rollback

Die selbst gebauten Images `skriptor/api` (auch für `migrate` und `maintenance`),
`skriptor/worker-cpu`, `skriptor/worker-gpu`, `skriptor/frontend`, `skriptor/backup` und
`skriptor/minio` (auch für `minio-init`) tragen
gemeinsam den Tag `IMAGE_TAG`; ohne Eintrag in `.env` ist das die Release-Version aus
`docker-compose.yml`. Die gebündelte Keycloak (`keycloak/Dockerfile`) baut Compose dagegen
ohne `IMAGE_TAG` als `skriptor-keycloak`; ein Rollback baut sie aus dem alten Stand neu, wenn
sich Keycloak geändert hat (Schritt 4). Wird ein Update unter einem
**neuen** Tag gebaut, bleiben die Images des Vorgängers liegen, und ein Rollback schaltet nur den
Tag zurück, ohne Neubau (wichtig für das GPU-Image). Der Tag-Name ändert den Build-Cache nicht:
Neu gebaut wird nur, was sich am Quellstand oder an `OS_UPGRADE_CACHE_BUST` („Sicherheitsupdates
beim Neubau“) geändert hat. Ein `up` ohne `--no-build` nach einem Rollback baut mit einem neueren
Wert also api-, CPU-Worker-, Frontend-, Backup- und MinIO-Image des alten Tags neu (den GPU-Worker
nicht).

- **Tag-Schema:** für ein Release die Version (Zeile `IMAGE_TAG` in `.env` löschen), für
  Zwischenstände Version plus Commit, z. B. `0.2.0-1a2b3c4` (`git rev-parse --short HEAD`). Ohne
  eigenen Tag überschreibt ein Zwischenstand die Images des Releases, auf dem er aufbaut.
- **`IMAGE_TAG` gehört in die `.env`**, nicht nur in die Shell: Jeder spätere Aufruf
  (`docker compose up`, `run --rm migrate`, `make migrate`) muss denselben Tag auflösen, sonst
  baut und startet er die Images unter dem Default-Tag (`pull_policy: build`, „Image-Pinning“) und
  überschreibt dabei die des Releases. Umgekehrt hat ein in der Shell exportiertes
  `IMAGE_TAG` Vorrang vor der `.env` (`unset IMAGE_TAG`). Eine `image:`-Zeile für diese Dienste
  in einem `docker-compose.override.yml` setzt `IMAGE_TAG` ebenfalls außer Kraft.
  `docker compose config --images` zeigt die Images, die Compose tatsächlich verwendet.
- **Zwischen `git pull` und dem neuen `IMAGE_TAG`** kein `docker compose up` oder `run` ohne
  `--no-build`: Compose baut die eigenen Images bei jedem Aufruf und würde den neuen Stand unter dem
  alten Tag bauen, also die Images für einen Rollback überschreiben.
- In Ständen ohne `IMAGE_TAG` (bis einschließlich 0.2.0) steht der Tag fest in
  `docker-compose.yml`. Ein Rollback auf sie läuft genauso, `IMAGE_TAG` wirkt dort nur nicht.

Update (die Werte mit `->` für einen Rollback notieren):

```bash
git rev-parse --short HEAD                                    # -> OLD_REF
docker compose ps -a --format '{{.Image}}' | grep '^skriptor/' | sort -u   # -> OLD_TAG (nach ':')
docker compose run --rm migrate alembic current               # -> OLD_REV (nur die ID, z. B. 0002)
# Dumps beider Datenbanken; unverschlüsselt mit personenbezogenen Daten, daher 0700 und
# nicht in ./backups (dessen verschlüsselte Sätze außer Haus kopiert werden dürfen):
install -d -m 700 backups-pre-update
D=backups-pre-update/$(date +%Y%m%d-%H%M%S); echo "$D"        # -> DUMP
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -F c' \
  > "$D-app.dump"
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c \
  > "$D-kc.dump"                                              # nur mit keycloak-Profil
ls -l "$D"-*.dump                                             # keine Datei mit 0 Byte
git checkout main && git pull                                 # Release: danach git checkout v<Version>
# .env: IMAGE_TAG=<new tag> (Release: Zeile löschen). Der Tag darf noch nicht existieren:
for i in $(docker compose config --images | grep '^skriptor/' | sort -u); do
  docker image inspect "$i" >/dev/null 2>&1 && echo "ALREADY EXISTS: $i"
done
# Worker drainen, sonst bleibt die API bis zum Ende des laufenden Auftrags aus
# („Updates und Neustarts ohne Jobverlust (Drain)“, Schritte 1 und 2)
docker compose up -d --build
docker compose restart caddy                                  # Caddyfiles des neuen Stands laden
docker image ls 'skriptor/*'                                  # alter und neuer Tag nebeneinander
```

Den Keycloak-Dump bei aktivem `keycloak`-Profil vor **jedem** Update ziehen: Ob sich das
Keycloak-Image ändert, zeigt erst der neue Stand, und `up` startet die neue Version sofort, die ihr
Schema dabei irreversibel migriert („Image-Pinning“). Die Dumps sind, anders als die Sätze des
Profils `backup`, unverschlüsselt: Ein Rollback soll ohne den privaten age-Schlüssel gehen, der
nicht auf dem Server liegt. Deshalb liegen sie in `backups-pre-update/` (gitignoriert), außerhalb
von `./backups`, dessen Rotation sie nicht erfasst und das eine Kopie außer Haus unverändert
übernehmen darf. Der Zeitstempel im Namen verhindert, dass ein zweites Update am selben Tag den Dump
überschreibt. Caddy liest die Caddyfiles (Bind-Mount) nur
beim Start, und Compose startet ihn nicht neu, wenn sich nur `api` oder `frontend` ändern; daher
der Neustart.

Rollback ohne Neubau:

```bash
OLD_REF=<…> OLD_TAG=<…> OLD_REV=<…> DUMP=<…>                 # die notierten Werte
# 1. Prüfen, bevor etwas gestoppt ist:
git status --porcelain --untracked-files=no                   # muss leer sein, s. u.
for i in $(docker compose config --images | grep '^skriptor/' | cut -d: -f1 | sort -u); do
  docker image inspect "$i:$OLD_TAG" >/dev/null || echo "MISSING: $i:$OLD_TAG"   # dann abbrechen
done
git diff "$OLD_REF" -- docker-compose.yml keycloak/Dockerfile \
  | grep '^[-+].*keycloak/keycloak:'                          # Treffer: Schritt 3 und 4
ls -l "$DUMP"-*.dump                                          # für Schritt 3 und den Notweg (s. u.)
# 2. Nur wenn `alembic current` nicht OLD_REV zeigt: mit dem NEUEN Image zurückführen
#    (laufende Aufträge vorher drainen, s. „Drain“)
docker compose run --rm migrate alembic current
docker compose stop api maintenance worker worker-gpu
docker compose run --rm migrate alembic downgrade "$OLD_REV"
# 3. Nur mit keycloak-Profil und Treffer in Schritt 1: Keycloak-Dump von vor dem Update einspielen
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error \
  < "$DUMP-kc.dump"
# 4. Alten Stand auschecken, Tag zurückschalten, ohne Build der App-Images starten
git checkout "$OLD_REF"
# .env: IMAGE_TAG=<OLD_TAG> (Stände bis 0.2.0: ohne Wirkung, Tag fest in docker-compose.yml)
docker compose build keycloak                     # nur mit keycloak-Profil und Treffer in Schritt 1
docker compose up -d --no-build
docker compose restart caddy
```

`--no-build` verhindert, dass Compose die eigenen Images aus dem gerade ausgecheckten Quellstand
unter dem alten Tag neu baut; ohne den Schalter baut Compose sie neu (Stände mit
`pull_policy: build`, „Image-Pinning“) bzw. versucht bei einem fehlenden Image zuerst einen Pull aus
der Registry (ältere Stände wie 0.2.0). Mit dem Schalter bricht `up` bei einem fehlenden Image ab (Compose v5:
`No such image`), ältere Compose-Versionen können vorher einen Pull versuchen. Schritt 1 findet
fehlende Images deshalb, bevor etwas gestoppt ist. Compose-Datei und Caddyfiles kommen aus dem
Arbeitsverzeichnis und gehören deshalb mit zum Rollback. Ohne Git auf dem Server (kopierter Stand)
die Dateien des alten Stands aufheben und zurückkopieren; `.env`, `secrets/`, `backups/` und
`backups-pre-update/` bleiben, wie sie sind.

- **Lokale Änderungen** an versionierten Dateien (z. B. `caddy/Caddyfile`, „TLS / Domains“) zeigt
  `git status` in Schritt 1. Vor Schritt 2 mit `git stash` beiseitelegen und nach Schritt 4 mit
  `git stash pop` zurückholen (Konflikte von Hand lösen). Sonst bricht `git checkout` in Schritt 4
  ab, wenn API und Worker bereits gestoppt sind und die Datenbank zurückgeführt ist.
- **Ohne Git, ein Verzeichnis je Stand:** den neuen Stand neben dem alten auspacken und vor dem
  ersten `make secrets` oder `up` die eigenen, von Git ignorierten Dateien hineinkopieren: `.env` (mit
  dem neuen `IMAGE_TAG`), `docker-compose.override.yml`, `secrets/`, die Realm-Datei, auf die
  `KEYCLOAK_REALM_FILE` zeigt (`keycloak/*.local.json`), die eigenen Logos `frontend/public/brand-*`
  und `custom-*` (sonst wird das Frontend-Image ohne sie gebaut), das eigene `deploy-*/`-Bündel und,
  falls sie dort liegen, `backups/`, `backups-pre-update/` und `backups-keycloak/`. Eigene
  Änderungen an versionierten Dateien (z. B. `caddy/Caddyfile`, „TLS / Domains“) in den neuen
  Dateien erneut vornehmen, denn auch diese können sich geändert haben; ein eigenes Caddyfile, falls
  `CADDYFILE` eines nennt, gehört in das neue `caddy/`. `docker-compose.yml` setzt den Projektnamen
  `skriptor`; das neue Verzeichnis betreibt also denselben Stack mit denselben Volumes, das alte
  bleibt der Rückweg. Aus einem `git archive` entpackt, zeigt die Administration auch den Commit
  („Version und Update-Prüfung“).
- **Migrationen:** Ohne Schritt 2 bricht `migrate` mit dem alten Image ab (unbekannte Revision),
  und API und Worker starten nicht; Beispiel 0002 unter „Health / Betrieb“. Schlägt das Downgrade
  fehl, stattdessen den App-Dump von vor dem Update in eine leere Datenbank zurückspielen und mit
  Schritt 3 weitermachen (Daten seit dem Update gehen verloren):

  ```bash
  docker compose stop api maintenance worker worker-gpu
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE $POSTGRES_DB WITH (FORCE)" \
    -c "CREATE DATABASE $POSTGRES_DB OWNER $POSTGRES_USER"'
  docker compose exec -T postgres \
    sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$DUMP-app.dump"
  ```

  Mit dem Dump kehren auch Konten und Aufträge zurück, die seit dem Update gelöscht wurden. Ab
  dieser Version kennt sie das Löschjournal (Datei im Volume `erasurejournal`): nach Schritt 4
  `docker compose stop maintenance`, `make erasure-replay DRY_RUN=1`, `make erasure-replay` und
  wieder `docker compose up -d --no-build` („Backups“, „Restore“, Schritte 8 und 9). Bei einem
  älteren Ziel-Stand ohne Löschjournal diese Konten und Aufträge von Hand erneut löschen.

- **Keycloak:** Ein Image-Rollback macht die Schema-Migration von Keycloak nicht rückgängig; die
  alte Version beantwortet den Login auf dem migrierten Schema mit HTTP 500. Deshalb Schritt 3 mit
  dem Dump `$DUMP-kc.dump` aus dem Update-Block, sobald der `git diff` in Schritt 1 eine geänderte
  Keycloak-Zeile zeigt. Der Vergleich läuft gegen das Arbeitsverzeichnis und ist nach
  `git checkout "$OLD_REF"` leer, gehört also vor Schritt 4. Änderungen in Keycloak seit dem Update
  (Konten, Passwörter, Rollen) gehen dabei verloren.
- **Danach** steht das Repository auf einem losgelösten HEAD (`detached HEAD`), auf dem `git pull`
  fehlschlägt. Das nächste Update beginnt deshalb mit `git checkout main` (im Update-Block
  enthalten) bzw. dem Ziel-Tag.
- **Browser:** Der `frontend`-Job ersetzt die SPA-Dateien; offene Tabs nach Update und Rollback
  neu laden.
- **Aufräumen:** Ältere Tags erst löschen, wenn der neue Stand bestätigt ist, und mindestens den
  direkten Vorgänger behalten, z. B. `docker image rm skriptor/worker-gpu:<Tag>`. Die Dumps in
  `backups-pre-update/` enthalten personenbezogene Daten, auch gelöschter Konten: nicht länger
  aufheben als die Images des Stands, von dem sie stammen ([PRIVACY.md](PRIVACY.md),
  Restkopien). Platz mit `docker system df` prüfen: Die Tags teilen sich gemeinsame
  Layer, ab der ersten geänderten Schicht liegt ein Image doppelt vor. `docker image prune -a` und
  `docker system prune -a` löschen alle Images ohne Container, also auch die Rollback-Images.

### Version und Update-Prüfung

Die Karte **„System“** unter Administration zeigt Admins die laufende Version, den Build (die
ersten sieben Zeichen des Commits, den ganzen SHA als Tooltip) und einen Link auf die Release-Seite
bei GitHub (`GET /api/admin/system`, nur für Admins). Wer keine Admin-Sitzung hat, erfährt die
Version nicht: Weder der Footer noch `/api/branding` nennt sie.

Der Build stammt aus `backend/app/REVISION`. `git archive` und die Quell-Tarballs von GitHub
schreiben den SHA des Commits in diese Datei (`export-subst` in `.gitattributes`); eine
Installation aus einem solchen Archiv (ein Verzeichnis je Stand, siehe oben) kennt so ihren Commit
ohne `.git`-Verzeichnis im Image. Ein Git-Checkout behält den Platzhalter `$Format:%H$`, und die
Karte zeigt „unbekannt (kein Release-Archiv)“. Ein Archiv eines Release-Tags (ab dem ersten Release
mit dieser Karte; ältere Tags haben kein `REVISION`):

```bash
V=X.Y.Z   # das Release-Tag ohne „v“
git archive --format=tar.gz --prefix="skriptor-$V/" -o "skriptor-$V.tar.gz" "v$V"
```

Ob es eine neuere Version gibt, zeigt die Karte nur mit `UPDATE_CHECK=true` in der `.env`
(Default `false`):

- **Wann:** nur wenn ein Admin die Administration öffnet, nie im Hintergrund: Solange niemand sie
  öffnet, verlässt keine Anfrage den Server. Die API hält das Ergebnis 24 Stunden in ihrem Prozess,
  nach einem Fehler eine Stunde; ein Neustart vergisst es.
- **Was:** eine HTTPS-Anfrage an `https://api.github.com/repos/<UPDATE_CHECK_REPO>/tags` (Timeout
  5 s, keine Weiterleitungen, höchstens 1 MiB), mit dem User-Agent `Skriptor-update-check` und ohne
  Zugangsdaten, Cookies, Nutzerdaten, Version oder Hostnamen. GitHub sieht die IP-Adresse des
  Servers ([PRIVACY.md](PRIVACY.md), „Ausgehende Verbindungen“).
- **Auswertung:** Es zählen nur Tags der Form `v1.2.3` oder `1.2.3` (keine Vorabversionen); das
  höchste wird mit der laufenden Version verglichen. Die Karte verlinkt die Seite dieses Tags; die
  Links entstehen aus `UPDATE_CHECK_REPO` und dem Tag, nie aus der Antwort.
- **Fehler** (kein Internetzugang, GitHubs Grenze von 60 anonymen Anfragen pro Stunde und
  IP-Adresse, eine unerwartete Antwort): Die Karte zeigt „Prüfung fehlgeschlagen“ und den
  Release-Link; die API protokolliert `update_check_failed` mit dem Grund, ohne die Antwort.
- **`UPDATE_CHECK_REPO`** (Default `nilsmodel/skriptor`): ein anderes Repository als `owner/name`,
  z. B. ein eigener Fork; es bestimmt auch den Release-Link. Jeder andere Wert hält die API beim
  Start an. Beide Variablen bekommt nur der Dienst `api`.

Ohne Prüfung zeigt die Karte den Release-Link und den Hinweis, dass die Prüfung aus ist; der
Browser spricht GitHub erst an, wenn ein Admin einem Link folgt.

### torch im CPU-Worker

Der CPU-Worker installiert torch, torchaudio und torchcodec aus dem PyTorch-CPU-Index in den
Versionen von `TORCH_SPEC` (derzeit torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0). Der Wert
steht zweimal, als Default in `backend/Dockerfile` (damit baut und scannt die CI) und als
Build-Argument des Dienstes `worker` in `docker-compose.yml`; ein Test hält beide gleich. whisperx
kommt mit `--no-deps` dazu, weil es selbst noch torch 2.8 pinnt; den Rest von `[worker]` löst pip
gegen diesen torch auf, und ein `pip check` lässt den Build scheitern, wenn etwas nicht
zusammenpasst. Dependabot sieht `TORCH_SPEC` nicht: torch von Hand anheben (beide Stellen, die
torchcodec-Version muss zum torch passen), den Worker bauen und einen Auftrag mit Alignment laufen
lassen. Der GPU-Worker nutzt das torch seines NGC-Images und ist davon nicht betroffen
(docs/de/GPU.md).

## Branding & i18n

Marke, Organisation, Logos und Akzentfarben sind über `BRAND_*`-Umgebungsvariablen konfigurierbar
und werden der SPA unter `/api/branding` ausgeliefert — kein Backend-Neubau nötig. Logo-Assets
liegen in `frontend/public/` (nach Änderung `docker compose build frontend`). Die Oberfläche gibt
es auf Deutsch, Englisch und Französisch. `DEFAULT_LOCALE` (`de`|`en`|`fr`) bestimmt die Sprache für
Besucher, die selbst keine gewählt haben und deren Browsersprache die Oberfläche nicht anbietet;
ohne die Variable ist das Deutsch. Groß-/Kleinschreibung und Region zählen nicht (`EN`, `en-US` und
`en_GB` bedeuten `en`). Jede andere Sprache bedeutet ebenfalls Deutsch: Die API schreibt dann beim
Start die Warnung `default_locale_unsupported` ins Log und startet wie gewohnt.

**Akzentfarben und Kontrast:** `BRAND_PRIMARY` (helles Theme) und `BRAND_PRIMARY_DARK` (dunkles
Theme) füllen die Hauptschaltflächen, deren Schrift im hellen Theme weiß (`#fff`) und im dunklen
fast schwarz (`#0d0f13`) ist. Damit sie lesbar bleibt (WCAG 1.4.3, 4,5:1), braucht
`BRAND_PRIMARY` mindestens **4,5:1 Kontrast zu `#fff`** und `BRAND_PRIMARY_DARK` mindestens
**4,5:1 zu `#0d0f13`**. Links stehen in denselben Farben auf Seite und Karten, daher besser mit
etwas Reserve: Die Standardfarben `#2563eb` und `#5b7cfa` erreichen 5,17:1 und 5,21:1.

**Datenschutzhinweise und Impressum** (Entscheidung D15): Die Anmeldeseite, die Warteseite des
Pilotmodus und die Fußzeile verlinken die Datenschutzhinweise und das Impressum des Betreibers
(neuer Tab). Beide Links setzen Admins unter **Administration → „Rechtliche Links“** (oder per
`PUT /api/admin/settings`, siehe „Aufbewahrung & Pilotmodus“); gespeichert werden sie in der
Tabelle `runtime_settings`, und sie gelten sofort, auch in der Fußzeile der eigenen Seite, ohne
Neustart. Erlaubt sind absolute `http(s)`-URLs mit Host und Pfade auf diesem Host, die mit einem
einzelnen `/` beginnen (`/datenschutz.html`), höchstens 2048 Zeichen und ohne Leerzeichen; leer =
kein Link. Die API prüft jeden Wert beim Speichern noch einmal (sonst `422`), und jede Änderung
steht im Audit-Protokoll (`legal_links_changed` mit altem und neuem Wert jedes geänderten Links).
Daneben steht immer der Link „Aufbewahrungsfristen“ auf die öffentliche Seite `/retention`, die
die eingestellten Fristen in Worten zeigt (aus `GET /api/privacy/policy`, ohne Anmeldung).
Skriptor schreibt selbst keine Rechtstexte; was hinein gehört: [PRIVACY.md](PRIVACY.md).

`PRIVACY_URL` und `IMPRINT_URL` in der `.env` sind nur **Startwerte**: Übernommen werden sie
einmal, bei der Neuinstallation bzw. bei dem Update, das die Einstellung einführt (Migration `0008`
kopiert die aktuellen Werte in die gespeicherte Zeile), und wenn die Zeile fehlt (wiederhergestellte
oder geleerte Datenbank). Danach bewirkt eine Änderung in der `.env` nichts mehr. Ein nicht
erlaubter Wert lässt API, Worker und Migration weiterhin nicht starten.

**`LEGAL_LINKS_LOCKED=true`:** Es gelten immer die `.env`-Werte (Config as Code): Die Karte zeigt
sie nur an, und Änderungen über die Admin-API werden mit `409` abgelehnt. Die gespeicherten Links
bleiben, wie sie sind, und gelten wieder, sobald der Schalter zurück auf `false` steht. Nur der
Dienst `api` liest den Schalter.

## Aufbewahrung & Pilotmodus

Aufbewahrungsfristen und den Pilotmodus ändern Admins zur Laufzeit; gespeichert werden sie in
der Tabelle `runtime_settings` (genau eine Zeile, die auch die Links zu Datenschutzhinweisen und
Impressum enthält, siehe „Branding & i18n“). Die `.env`-Werte (`RETENTION_*`, `PILOT_MODE`,
siehe `.env.example`) sind nur **Startwerte**: Übernommen werden sie einmal, bei der
Neuinstallation bzw. bei dem Update, das die Tabelle anlegt (Migration `0003`). Danach gilt die
gespeicherte Zeile.

Admins ändern die Fristen unter **Administration → „Aufbewahrung & Löschung“** (oder über die
Admin-API unten); der Dienst `maintenance` setzt sie um (siehe „Wartungsdienst & Löschläufe“). Die
Karte zeigt den wirksamen Modus, prüft die Regeln schon beim Tippen, berechnet eine **Vorschau**
(was ein Lauf jetzt mit den Werten im Formular löschen würde, auch ungespeichert; nichts wird dabei
geändert), startet einen Lauf (**„Jetzt ausführen“**) und zeigt den Lauf-Verlauf und den Zustand der
Lifecycle-Regeln. Bevor das Löschen eingeschaltet oder bei aktivem Löschen eine Frist verkürzt
wird, zeigt sie, was der nächste Lauf löschen würde, und fragt nach: Verkürzte Fristen gelten auch
für vorhandene Daten.
Nach einem Update zeigt sie den Hinweis „nur Vorschau“ mit der Schaltfläche „Aufbewahrung
aktivieren“; mit `RETENTION_LOCKED=true` ist sie schreibgeschützt (Vorschau und „Jetzt ausführen“
gehen weiter). Auf dem Telefon werden Formular und Lauf-Verlauf einspaltig bzw. als Karten
dargestellt.

**Modus** (`RETENTION_MODE`): `off` (keine Fristen, auch nicht gezählt; die im Abschnitt
„Wartungsdienst & Löschläufe“ mit „immer“ markierten Schritte laufen trotzdem), `dry_run` bzw.
`preview` (Vorschau: nur zählen, was gelöscht würde) oder `on` (löschen). Ein leeres `RETENTION_MODE` bedeutet `dry_run`;
`.env.example` setzt für Neuinstallationen `on`. Fristen in Tagen, `0` = unbegrenzt. Regeln, die
auch die Datenbank erzwingt: erfolgreich abgeschlossene Aufträge werden mindestens so lange
aufbewahrt wie ihre Transkripte (und unbegrenzt, solange Transkripte unbegrenzt bleiben),
IP-Adresse/User-Agent nicht länger als das Audit-Protokoll, inaktive Konten frühestens nach 30
Tagen. Widersprüchliche
`.env`-Werte lassen API, Worker und Migration nicht starten.

**Update einer bestehenden Installation:** Hat die Datenbank beim Update schon Konten, startet die
Aufbewahrung im Modus `dry_run` (ein explizites `off` bleibt `off`) und mit der Markierung
„Vorschau ausstehend“. Solange sie gesetzt ist, läuft höchstens die Vorschau, auch wenn
`RETENTION_MODE=on` gesetzt und die Aufbewahrung mit `RETENTION_LOCKED=true` auf die `.env`
festgelegt ist. Erst ein Admin hebt sie auf, indem er den Modus auf `on` setzt bzw. die
Aufbewahrung aktiviert. „Auf `.env`-Werte zurücksetzen“ schaltet das Löschen nie ein: Aus einem
niedrigeren Modus wird `on` dabei zu `dry_run`.

**`RETENTION_LOCKED=true`:** Es gelten immer die `.env`-Werte (config as code); Ändern und
Zurücksetzen über die Admin-API werden mit `409` abgelehnt. Die Aktivierung nach einem Update
bleibt nötig und ist nur möglich, wenn `.env` selbst `RETENTION_MODE=on` setzt.

Admin-API (Admin-Sitzung, ändernde Aufrufe mit CSRF-Token):

| Aufruf | Wirkung |
|---|---|
| `GET /api/admin/settings` | konfigurierte Fristen, wirksamer Modus, `locked`, `preview_required`, `.env`-Werte, Pilotmodus, die Links zu Datenschutzhinweisen und Impressum (`privacy_url`, `imprint_url`, ihre `.env`-Werte `privacy_url_env`, `imprint_url_env` und `legal_links_locked`) |
| `PUT /api/admin/settings` | `{"retention": {…vollständige Fristen…}, "pilot_mode": true, "privacy_url": "/datenschutz.html", "imprint_url": ""}`; jeder Teil optional; `mode: "on"` beendet die ausstehende Vorschau; ein Link wird mit `422` abgelehnt, wenn er nicht erlaubt ist, und mit `409`, solange `LEGAL_LINKS_LOCKED=true` gilt |
| `POST /api/admin/settings/retention/activate` | Modus `on` und Ende der ausstehenden Vorschau |
| `POST /api/admin/settings/retention/reset` | `.env`-Werte übernehmen (ohne das Löschen einzuschalten) |
| `POST /api/admin/settings/retention/preview` | `{"retention": {…Fristen…}}` oder `{}` (die konfigurierten): Anzahlen je Schritt, als liefe der Modus `on`, und die wegen Inaktivität betroffenen Konten (höchstens 50, mit E-Mail-Adresse; nur in der Antwort, nie im Log); ändert nichts |
| `POST /api/admin/settings/retention/run` | „Jetzt ausführen“: `202`; der Wartungsdienst startet den Lauf beim nächsten Abfragen (30 s), im wirksamen Modus |
| `GET /api/admin/settings/retention/runs?limit=20` | Lauf-Verlauf (neueste zuerst), angeforderter Lauf, Anzahl ausstehender Kontolöschungen |
| `GET /api/admin/settings/retention/lifecycle` | gewünschte Lifecycle-Regel je Bereich und ob der Bucket sie hat (`ok`, `missing`, `drift`, `error`), jetzt aus MinIO gelesen |

Jede Änderung wird protokolliert (`retention_policy_changed` mit alten und neuen Werten,
`pilot_mode_changed`, `legal_links_changed` mit alten und neuen Links), ebenso „Jetzt ausführen“
(`retention_run_requested`, nur der Modus). Was der Pilotmodus bewirkt, steht im nächsten Abschnitt.

**Was Nutzer sehen:** Solange die Aufbewahrung aktiv ist (Modus `on`), steht in der Auftragsliste
unter dem Erstelldatum „gelöscht ab …“ und in der Auftragsansicht „Ergebnisse verfügbar bis“ und
„Eintrag wird gelöscht ab“; das Datum ist eine Untergrenze (gelöscht wird beim ersten Lauf danach)
und folgt den aktuellen Fristen. Hat die Aufbewahrung die Ergebnisse gelöscht, zeigt die
Auftragsansicht das Datum statt der Downloads. Die Kontoseite fasst die Fristen zusammen und nennt,
ab wann ein Konto ohne Anmeldung gelöscht würde (`GET /api/auth/me`: `inactive_deletion_after`). Die
Fristen liefert öffentlich (ohne Anmeldung) `GET /api/privacy/policy` (`active` ist nur im Modus
`on` wahr); die Seite „Aufbewahrungsfristen“ (`/retention`, verlinkt auf der Anmeldeseite und in der
Fußzeile) zeigt sie auch vor der Anmeldung. Ein Download gelöschter Ergebnisse oder einer im Speicher fehlenden Datei (etwa durch
eine Lifecycle-Regel) antwortet mit **`410 Gone`**; bisher kam `404`, eine Download-URL ins Leere
bzw. im Proxy-Modus `500`.

**Rückweg** auf die Version davor: Am saubersten ist der Dump von vor dem Update (siehe
„Restore“). Sonst zuerst wartende Konten freigeben oder ablehnen und ausstehende Kontolöschungen
abschließen (`make finish-erasures`), dann mit dem neuen Image
`docker compose run --rm migrate alembic downgrade 0001` (die Revision von 0.2.0) und erst danach die
alte Version starten.
Dabei gilt:

- Die Migration bricht ab (und ändert nichts), solange ein Konto als „Löschung läuft“ markiert ist:
  Die alte Version hat nichts, was die Löschung abschließen könnte, und würde die Markierung
  verlieren.
- Konten, die noch auf Freigabe warten, deaktiviert sie; ohne die Spalte `approval_status` wären sie
  unter der alten Version voll nutzbare Konten.
- `0002` schlüsselt die TOTP-Secrets auf den alten Schlüssel zurück, damit 2FA in der alten Version
  weiter funktioniert (mit demselben `app_secret_key`).
- Verloren gehen gespeicherte Fristen, Pilotmodus, Lauf-Protokoll, Aktivitätszeitpunkte und das
  Löschjournal in der Datenbank (`0007`; die Datei im Volume `erasurejournal` bleibt).
- `0006` lässt sich nicht rückgängig machen: E-Mail-Adressen im Audit-Protokoll bleiben
  Referenzen, Anzeigenamen von SSO-Konten bleiben leer.
- Das alte `minio-init` legt beim nächsten Start wieder die Lifecycle-Regeln mit 3 bzw. 30 Tagen
  an: MinIO löscht dann wieder nach Alter, ohne Vorschau. Den Dienst `maintenance` kennt die alte
  `docker-compose.yml` nicht; `docker compose up -d --remove-orphans` entfernt ihn.
- API und Worker der alten Version nutzen wieder die MinIO-Root-Zugangsdaten. Der Service-User
  bleibt in MinIO bestehen, ungenutzt (entfernen: `mcx admin user remove local …`, siehe „Secrets“).

### Pilotmodus: neue SSO-Konten erst nach Freigabe

Für einen Pilotbetrieb mit einem offenen Identitätsanbieter (etwa mit Selbstregistrierung): Ist der
Pilotmodus an, bekommt ein SSO-Konto, das sich **zum ersten Mal** anmeldet, den Status
„Freigabe ausstehend“ (`approval_status = pending`). Es kann sich anmelden und sieht eine Warteseite
mit der Support-Adresse aus `BRAND_SUPPORT_EMAIL` (ohne sie den Hinweis, sich an die Administration
zu wenden), „Status prüfen“ und „Abmelden“. Die API beantwortet für ein wartendes Konto jeden Aufruf
mit Sitzung mit `403` und `{"detail": "pending_approval"}` (Header `X-Reason: pending-approval`);
ausgenommen sind nur `GET /api/auth/me` (zeigt `approval_status`), `GET /api/auth/csrf` und
`POST /api/auth/logout`. Öffentliche Aufrufe ohne Sitzung (`/api/branding`, `/api/auth/config`,
`/api/privacy/policy`) bleiben erreichbar. Ein wartendes Konto kann also weder hochladen noch
Aufträge anlegen, exportieren oder sein Konto selbst löschen; Auskunft und Löschung erledigen Admins
(Export und Löschen in der Nutzerverwaltung).

**Nicht betroffen** sind Konten, die schon vorher bestanden, Konten, die angelegt wurden, während
der Pilotmodus aus war, lokale Konten (Bootstrap-Admin, `create-admin`) und SSO-Konten mit einer
Rolle aus `OIDC_ADMIN_ROLES`. Ein Admin-Konto ist immer freigegeben: Erhält ein wartendes Konto beim
Identitätsanbieter die Admin-Rolle, ist es bei seiner nächsten Anmeldung freigegeben (Audit
`user_approved` mit `via: oidc_admin_role`). So sperrt sich auch eine Installation im
Nur-SSO-Betrieb nicht selbst aus.

**Ein- und ausschalten:** unter **Administration → „Pilotbetrieb“** (wirkt sofort, Audit
`pilot_mode_changed`) oder per `PUT /api/admin/settings` mit `{"pilot_mode": true}`. `PILOT_MODE` in
der `.env` ist nur der Startwert (siehe oben), auch bei `RETENTION_LOCKED=true` bleibt der Schalter
änderbar. Beim Ausschalten bleiben wartende Konten wartend, bis ein Admin entscheidet.

**Entscheiden:** Die Nutzerverwaltung zeigt im Titel, wie viele Konten warten, und (solange welche
warten) einen Filter „Freigabe ausstehend“; der Menüpunkt „Administration“ trägt dieselbe Zahl. Je
Konto:

- **Freigeben**: Das Konto kann die App sofort nutzen, ohne neue Anmeldung. Ein abgelehntes Konto
  wird dabei wieder aktiviert; ein wartendes Konto, das ein Admin deaktiviert hat, bleibt
  deaktiviert.
- **Ablehnen** (nach Rückfrage): Das Konto wird deaktiviert (`approval_status = rejected`), seine
  Sitzungen enden. Es bleibt gespeichert (E-Mail-Adresse, SSO-Kennung), damit eine erneute
  SSO-Anmeldung abgewiesen wird (`/login?error=disabled`), statt eine neue Anfrage zu öffnen;
  Löschen ist ein eigener Schritt. Zurück geht es nur über „Freigeben“: „Aktivieren“ lehnt die API
  für abgelehnte Konten mit `409` ab. Ein gelöschtes SSO-Konto dagegen entsteht bei der nächsten
  SSO-Anmeldung neu und wartet im Pilotmodus wieder auf Freigabe.
- Ein Konto, dessen Löschung läuft, lässt sich weder freigeben noch ablehnen (`409`); es bleibt
  gesperrt, bis die Löschung abgeschlossen ist.

| Aufruf (Admin-Sitzung, ändernde mit CSRF-Token) | Wirkung |
|---|---|
| `GET /api/admin/users?approval=pending` | nur wartende Konten (auch solche, deren Löschung läuft); ohne Parameter alle |
| `GET /api/admin/users/pending-count` | `{"pending": n, "pilot_mode": …}`: offene Anfragen (ohne Konten, deren Löschung läuft) |
| `POST /api/admin/users/{id}/approve` | freigeben; Audit `user_approved` (`target`, `via: admin`) |
| `POST /api/admin/users/{id}/reject` | ablehnen (deaktivieren); nur für wartende Konten, sonst `409`; Audit `user_rejected` |

Wiederholte Aufrufe ändern nichts und erzeugen keinen weiteren Audit-Eintrag. Auf der Kommandozeile:
`make approve EMAIL=…` bzw. `docker compose exec api python -m app.manage approve --email …` (Audit
`user_approved` mit `via: cli`); `make create-admin` gibt ein befördertes Konto ebenfalls frei.
`python -m app.manage list-users` markiert wartende und abgelehnte Konten (`approval-pending`,
`approval-rejected`).

**E-Mail an die Admins:** Ist SMTP eingerichtet (`SMTP_HOST` und `SMTP_FROM`), schickt die API nach
einer neuen Anfrage jedem aktiven Admin mit bestätigter Adresse eine E-Mail mit der Zahl der offenen
Anfragen und dem Link `…/admin?approval=pending`, ohne Namen oder Adresse der anfragenden Person.
Höchstens eine solche E-Mail alle 10 Minuten (Sperre in Redis); weitere Anfragen in dieser Zeit
stehen in der Zahl der nächsten E-Mail und in der Nutzerverwaltung. Die 10 Minuten beginnen erst
mit einer E-Mail, die tatsächlich verschickt wurde: Hatte noch kein Admin eine bestätigte Adresse,
wartete niemand mehr oder schlug der Versand fehl, schickt die nächste Anfrage eine. Ohne SMTP gibt
es keine E-Mail. Ein Fehler beim Versand ändert an der Anmeldung nichts (Log
`approval_notification_failed`, nur der Fehlertyp).

**Aufbewahrung:** Wartende Konten zählen für die Frist inaktiver Konten wie andere Nutzerkonten;
abgelehnte sind deaktiviert und werden davon nicht gelöscht. Wer sie nicht mehr als Sperre braucht,
löscht sie in der Nutzerverwaltung.

### Nur Konten mit bestimmter Rolle (`OIDC_REQUIRED_ROLES`)

Unabhängig vom Pilotmodus: `OIDC_REQUIRED_ROLES` (Komma-Liste, Standard leer = aus) lässt eine
SSO-Anmeldung nur zu, wenn das Access-Token eine dieser Rollen trägt, gezählt wie bei
`OIDC_ADMIN_ROLES` (Realm-Rollen und Rollen des Clients `OIDC_CLIENT_ID`; gleichnamige Rollen
anderer Clients zählen nicht). Eine Rolle aus `OIDC_ADMIN_ROLES` genügt immer, damit sich Admins
nicht aussperren. Ohne passende Rolle leitet die API auf `/login?error=role` um, bevor ein Konto
angelegt oder aktualisiert wird und bevor eine Sitzung entsteht; protokolliert wird
`login_failure` mit `reason: role_missing` (bei einem bekannten Konto mit dessen ID, sonst ohne
Konto und ohne E-Mail-Adresse). Geprüft wird bei der Anmeldung und bei jeder Erneuerung des
Access-Tokens (spätestens nach dessen Laufzeit, bei Keycloak standardmäßig 5 Minuten): Entzieht
der Identitätsanbieter die Rolle, endet die laufende Sitzung bei der nächsten Erneuerung; zum
sofortigen Sperren das Konto hier deaktivieren. Beispiel: `OIDC_REQUIRED_ROLES=skriptor-user`, danach `docker compose up -d api`.
Ohne *Full Scope Allowed* landet eine Realm-Rolle nur mit Scope-Mapping im Token: Andere Rollen als
`skriptor-admin` und `skriptor-user` zuerst freigeben („Gebündelte Keycloak härten“, „Rollen im
Token“), sonst weist die API jede Anmeldung ab.

## Wartungsdienst & Löschläufe

Der Dienst `maintenance` (gleiches Image wie die API, Befehl `python -m app.maintenance`, kein
Profil, nur im Netz `data`) setzt die Aufbewahrung um. Er startet einen Lauf direkt nach seinem
Start und danach alle `RETENTION_INTERVAL_SECONDS` (Standard 3600 s, also stündlich). Ändern
Admins die Einstellungen, passt er die Lifecycle-Regeln der Buckets beim nächsten Abfragen an
(alle 30 s; läuft gerade ein Lauf, direkt danach), ohne auf den nächsten Lauf zu warten. Ein Lauf
hält eine Postgres-Advisory-Sperre: Läuft schon einer (etwa über die CLI), wird der zweite
übersprungen und beim nächsten Abfragen nachgeholt. Nach 10 Minuten oder bei `docker compose stop`
beendet ein Lauf den aktuellen Eintrag und hört auf; der nächste Lauf macht dort weiter.

Was ein Lauf tut, in dieser Reihenfolge. **Zeitbasierte** Schritte löschen nur im Modus `on`,
zählen im Modus `dry_run` (Vorschau) nur und entfallen bei `off`. Die mit **immer** markierten
Schritte gehören nicht zur Aufbewahrung, sondern schließen ausdrückliche Löschungen ab oder
beenden Aufträge, die kein Worker mehr bearbeitet; sie laufen in jedem Modus.

| Schritt | Modus | Wirkung |
|---|---|---|
| Hängende Aufträge beenden | immer | Status „fehlgeschlagen“ mit Hinweis, gelöscht wird dabei nichts: „wartend“ (`pending`) seit über 1 h, „in der Warteschlange“ (`queued`) seit über 7 Tagen, „läuft“ seit über dem harten Task-Zeitlimit (`MAX_AUDIO_SECONDS` + 40 min) plus 1 h, und jeder unbeendete Auftrag, der älter ist als 7 Tage plus dreimal diese Laufzeit |
| Kontolöschungen abschließen | immer | Phase 2 aller ausstehenden Löschungen (siehe „Konten löschen“) |
| Inaktive Konten | zeitbasiert | Konten ohne Anmeldung seit `inactive_account_days` werden gelöscht; nie Admins, nie deaktivierte Konten (Deaktivieren hält ein Konto an) |
| Audit-Protokoll | zeitbasiert | Einträge älter als `audit_days` werden gelöscht |
| IP/User-Agent im Audit-Protokoll | zeitbasiert | IP-Adresse, User-Agent und Request-ID verschwinden aus Einträgen älter als `audit_network_days` |
| 2FA-Einrichtung | zeitbasiert | ein 2FA-Geheimnis, das nicht binnen eines Tages bestätigt wurde, wird gelöscht |
| Originalaufnahmen | zeitbasiert | 10 min nach Ende des Auftrags (bei „nach Abschluss löschen“; der Worker löscht sie im Modus `on` schon beim Ende des Auftrags, der Lauf holt nach, was dabei scheiterte) bzw. `media_max_days` nach dem Anlegen des Auftrags (Sekunden nach dem Upload); nie, solange ein unbeendeter Auftrag dieselbe Datei nutzt |
| Transkripte | zeitbasiert | `transcript_days` nach Ende eines erfolgreichen Auftrags; mit ihnen der Dateiname |
| Auftragseinträge | zeitbasiert | erfolgreiche nach `job_days`, fehlgeschlagene und abgebrochene nach `failed_job_days`, jeweils ab Auftragsende, mit allen Dateien |
| Verwaiste Objekte | immer | Objekte älter als 24 h unter `uploads/<konto>/<upload>/…` bzw. `transcripts/<konto>/<auftrag>/…`, die kein Auftrag mehr braucht: Konto oder Auftrag gelöscht, Upload nie zu einem Auftrag geworden, oder nach dem Löschen der Originalaufnahme bzw. der Transkripte erneut hochgeladen. Objekte mit anderem Schlüsselaufbau bleiben unberührt. **Zurückgehalten** statt gelöscht werden sie, solange die Datenbank kein Konto oder keinen Auftrag hat, oder wenn mehr als 20 % der Objekte eines Buckets (und mindestens 20) keinen Auftrag haben (siehe unten) |
| Lifecycle-Regeln | immer | siehe unten |

Die Daten eines unbeendeten Auftrags fasst kein Schritt an. Objekte werden vor den
Datenbankeinträgen gelöscht; ist der Objektspeicher nicht erreichbar, bleibt der Eintrag, der
Fehler wird gezählt und der nächste Lauf versucht es erneut.

**Verwaiste Objekte und eine falsche Datenbank.** „Kein Auftrag braucht es“ stimmt nur, wenn die
Datenbank die richtige ist. Nach einem Verlust von `pgdata` (leeres Schema, höchstens der
Bootstrap-Admin) sähe jede Aufnahme und jedes Transkript verwaist aus, nach einem älteren Dump die
Dateien aller neueren Aufträge, und MinIO steht in keiner Sicherung. Deshalb listet der Schritt
jeden Bucket erst vollständig und löscht nichts, solange die Datenbank kein Konto oder keinen
Auftrag hat oder mehr als 20 % der gelisteten Objekte (und mindestens 20) keinen Auftrag haben. Der
Lauf zählt dann einen Fehler mit „held back“ und die Anzahl unter `orphan_uploads_held` bzw.
`orphan_transcripts_held`, und die Admin-Oberfläche erklärt das im Lauf-Verlauf. Erst wenn feststeht,
dass die Datenbank stimmt: `make retention-run FORCE_ORPHANS=1` (`retention run --force-orphans`)
löscht sie einmalig.

**Lifecycle-Regeln (MinIO-ILM)** sind das Sicherheitsnetz, falls der Wartungsdienst ausfällt. Die
App verwaltet sie selbst (`minio-init` legt keine mehr an): je Bucket eine Regel
`skriptor-retention-uploads` (Präfix `uploads/`) und `skriptor-retention-transcripts` (Präfix
`transcripts/`), auch wenn beide Bereiche denselben Bucket nutzen.

- Uploads: `media_max_days` + 7 Tage, mindestens aber so lange, wie ein Auftrag höchstens unbeendet
  bleiben kann, plus Wartezeit bis zum Auftrag und zwei Laufintervalle (mit den Standardwerten
  11 Tage). So löscht die Regel nie die Datei eines Auftrags, der noch wartet oder läuft, solange
  der Wartungsdienst arbeitet. Fällt er länger aus, kann ein Auftrag, der so lange wartet, mit
  „Datei konnte nicht aus dem Objektspeicher geladen werden“ fehlschlagen.
- Transkripte: `transcript_days` + 7 Tage, die App löscht also immer zuerst.
- Frist `0` (unbegrenzt): keine Regel für den Bereich.
- Außerhalb des Modus `on` (Vorschau, ausstehende Vorschau nach einem Update, `off`) entfernt der
  Dienst alle Regeln der beiden Buckets: Nichts verschwindet, bevor ein Admin aktiviert.

Die App ersetzt die gesamte Lifecycle-Konfiguration dieser Buckets: **von Hand angelegte Regeln
gehen verloren.** Wer eigene Regeln braucht, legt sie in anderen Buckets an. Den Zustand jedes
Bereichs (`ok`, `missing`, `drift`, `error`) hält jeder Lauf fest.

**Lauf-Protokoll:** Jeder Lauf schreibt eine Zeile in `retention_runs` (Auslöser, Modus, Anzahlen,
Fehler als feste englische Texte; nie Objektschlüssel, Dateinamen oder E-Mail-Adressen). Läufe, die
nichts geändert und keinen Fehler hatten (auch reine Vorschauen), bleiben 7 Tage, die übrigen
mindestens 90 Tage bzw. so lange wie das Audit-Protokoll (bei `audit_days` = 0 unbegrenzt). Hat ein
Lauf etwas geändert oder gelöscht oder ist etwas fehlgeschlagen, schreibt er zusätzlich das
Audit-Ereignis `retention_run` (nur Anzahlen, ohne Akteur und IP-Adresse).

In der Admin-Oberfläche zeigt „Läufe“ dieses Protokoll (Auslöser, Modus, was gelöscht bzw. nur
gezählt wurde, Fehler) und startet mit „Jetzt ausführen“ einen Lauf; wartet eine Anforderung länger
als zwei Minuten, weist sie darauf hin, dass der Dienst `maintenance` vermutlich nicht läuft.

CLI (im api-Container, dieselbe Sperre wie der Dienst):

```bash
make retention-preview          # zählt, was ein Lauf mit den konfigurierten Fristen löschen würde
make retention-run              # ein Lauf jetzt, im wirksamen Modus (Vorschau: nur zählen)
make retention-run DRY_RUN=1    # alles nur zählen, nichts ändern (auch keine Lifecycle-Regeln)
make retention-run FORCE_ORPHANS=1  # auch zurückgehaltene verwaiste Objekte löschen (siehe oben)
docker compose logs maintenance
```

`retention run` endet mit Code 1, wenn gerade ein anderer Lauf die Sperre hält oder ein Schritt
Fehler hatte. Einstellungen: `RETENTION_INTERVAL_SECONDS` (60 … 604800), `RETENTION_BATCH_SIZE`
(Einträge bzw. Objekte je Durchgang, 1 … 5000, Standard 200), `MAINTENANCE_MEM_LIMIT` (Standard
`256M`). Der Healthcheck des Dienstes prüft eine Heartbeat-Datei in `/tmp`, die er bei jeder
Abfrage und während eines Laufs zwischen den Einträgen erneuert.

Außerdem bittet der Dienst Redis einmal täglich (das erste Mal direkt nach seinem Start) um ein
Neuschreiben der Append-Only-Datei (`BGREWRITEAOF`). Die AOF enthält sonst jeden Schreibbefehl seit
dem letzten Neuschreiben, also auch längst abgelaufene oder gelöschte Sessions, Sperrzähler und
Queue-Nachrichten; Redis schreibt sie von selbst erst neu, wenn sie sich verdoppelt hat, was auf
kleinen Installationen selten passiert. Schlägt es fehl (etwa weil gerade ein Neuschreiben läuft),
steht das im Log, und am nächsten Tag folgt der nächste Versuch.

Schließlich führt der Dienst das **Löschjournal** (siehe „Backups“): Bei jeder Abfrage hängt er neue
Einträge an die Datei im Volume `erasurejournal` an, einmal täglich (das erste Mal direkt nach dem
Start) entfernt er Einträge, die älter als das Backup-Fenster plus 7 Tage sind, und warnt im Log,
wenn das Journal Konten oder Aufträge nennt, die es wieder gibt (nach einem Restore).

**Nach dem Update** (Migrationen `0002` bis `0007`, neuer Dienst): Hatte die Installation schon
Konten, startet die Aufbewahrung in der Vorschau (`0003`). Der Dienst entfernt dabei die alten
Lifecycle-Regeln aus `minio-init` (Uploads nach 3, Transkripte nach 30 Tagen). **Bis ein Admin die
Aufbewahrung aktiviert, verfällt damit gar nichts mehr:** Originalaufnahmen beendeter Aufträge und
Transkripte bleiben unbegrenzt, während sie vor dem Update nach 3 bzw. 30 Tagen verschwanden. Die
Vorschau daher bald prüfen und aktivieren. In jedem Modus erledigt der Dienst aber die mit „immer“
markierten Schritte: Er beendet hängende Aufträge, schließt ausstehende Kontolöschungen ab und
entfernt verwaiste Objekte, etwa Dateien von Konten und Aufträgen, die frühere Versionen beim
Löschen im Speicher zurückgelassen haben. Vor dem Aktivieren mit „Vorschau berechnen“ in der
Admin-Oberfläche (oder `make retention-preview`) prüfen, was die Fristen löschen würden.

## Konten löschen

„Löschen“ in der Nutzerverwaltung (`DELETE /api/admin/users/{id}`) löscht ein Konto mit allen
Aufträgen, hochgeladenen Dateien und Transkripten. Nutzer können ihr Konto auf der Kontoseite
selbst löschen („Konto löschen“, `DELETE /api/account`, siehe unten). Beides läuft in zwei
Phasen, damit kein Worker mitten in einem Auftrag die Daten verliert:

1. **Sperren:** Das Konto wird deaktiviert und als „Löschung läuft“ markiert. Es kann sich nicht
   mehr anmelden (Passwort und SSO), offene Sitzungen enden, und es lässt sich nicht wieder
   aktivieren, ändern oder per `create-admin` befördern. Wartende Aufträge werden abgebrochen,
   laufende bekommen das Abbruch-Signal (der Worker prüft es zwischen seinen Schritten).
2. **Löschen**, sobald kein Auftrag des Kontos mehr läuft: Dateien im Objektspeicher
   (`uploads/<id>/`, `transcripts/<id>/`), dann Konto, Aufträge und Transkript-Einträge.
   Audit-Einträge des Kontos bleiben als Ereignis (Typ, Zeit, Konto-UUID) erhalten, verlieren aber
   IP-Adresse, User-Agent, Request-ID und E-Mail-Adresse; das gilt auch für Einträge ohne Akteur
   (z. B. gesperrte Anmeldeversuche) mit der aktuellen oder einer früheren Adresse des Kontos.
   Lockout- und Stundenzähler in Redis werden entfernt. Protokolliert wird
   `user_deletion_requested` (wer, wann) und `user_deleted` (Konto-UUID, Anzahl Aufträge), ohne
   E-Mail-Adresse.

Läuft nichts, antwortet die API mit `204` und die Löschung ist abgeschlossen. Sonst antwortet sie
mit `202` und `{"status": "pending", "reason": …}`:

| `reason` | Bedeutung | Abschluss |
|---|---|---|
| `active_jobs` | ein Auftrag läuft noch | automatisch, sobald der Worker ihn beendet |
| `storage` | Objektspeicher oder Redis nicht erreichbar; nichts wurde gelöscht | „Löschung erneut versuchen“ bzw. `make finish-erasures` |
| `last_admin` | es gäbe danach keinen aktiven Admin mehr | nach dem Anlegen eines weiteren Admins erneut versuchen |
| `busy` | ein anderer Prozess schließt dieselbe Löschung gerade ab | erneut versuchen |

Ein Auftrag, der länger als das harte Zeitlimit eines Tasks (`MAX_AUDIO_SECONDS` + 40 min) plus
eine Stunde als „läuft“ gilt, hat keinen Worker mehr (etwa nach einem Absturz) und hält die
Löschung nicht mehr auf. Ausstehende Löschungen schließt der Wartungsdienst bei jedem Lauf ab;
`make finish-erasures` (`python -m app.manage finish-erasures`) tut das sofort für alle, bei denen
es möglich ist; `list-users` markiert sie mit `deletion-pending`. Löschungen hängen nicht vom
Aufbewahrungsmodus ab (auch nicht bei `off` oder `dry_run`).

Grenzen: Das Konto beim Identitätsanbieter bleibt bestehen; meldet sich die Person erneut per SSO
an, entsteht ein neues, leeres Konto. Den Zugang sperrt man beim Identitätsanbieter oder hier mit
„Deaktivieren“. Eine vor der Löschung ausgestellte Upload-URL bleibt bis zu ihrem Ablauf
(`UPLOAD_URL_TTL`, Standard 1 h) gültig; ein dann noch laufender Browser-Upload legt seine Datei
unter `uploads/<id>/` ab. Der Wartungsdienst entfernt sie als verwaistes Objekt, sobald sie älter
als 24 h ist (beim ersten Lauf danach, in jedem Modus). Kopien in Backups bleiben, bis die Backups
rotieren; nach einem Restore löscht `make erasure-replay` das Konto erneut (siehe „Backups“,
„Löschjournal“).

Beim Löschen eines einzelnen Auftrags entfernt die API zuerst dessen Dateien und dann den
Eintrag; ist der Objektspeicher nicht erreichbar, antwortet sie mit `503` und der Auftrag bleibt
bestehen.

Migration `0004` ergänzt `users.deletion_requested_by` (wer die Löschung angestoßen hat);
`alembic downgrade 0003` entfernt die Spalte wieder.

### Selbst löschen (Kontoseite)

Die Kontoseite bietet „Konto löschen“: endgültig, ohne Wartefrist und ohne Rückgängig (das
Konto ist sofort gesperrt, gelöscht wird wie oben, sobald kein Auftrag mehr läuft). Der Dialog weist darauf hin, die Daten vorher zu exportieren, und bei SSO-Konten,
dass das Konto beim Identitätsanbieter bestehen bleibt. Zur Bestätigung tippt die Person ihre
E-Mail-Adresse und meldet sich erneut an:

- **Lokale Konten:** Passwort, bei aktiver 2FA zusätzlich ein Code. Fehlversuche zählen wie beim
  Login auf die Kontosperre.
- **SSO-Konten:** eine Anmeldung beim Identitätsanbieter, die höchstens 15 Minuten zurückliegt
  (Claim `auth_time` im ID-Token). Sonst schickt die Seite die Person über „Erneut anmelden“ zum
  IdP, mit `prompt=login` und `max_age=0`, und danach zurück in den Dialog. Keycloak unterstützt
  beides und liefert `auth_time`. Ein externer IdP, der `prompt=login` ignoriert oder kein
  `auth_time` liefert, verhindert die Selbstlöschung (die Seite meldet „nicht bestätigt“); dann
  löscht ein Admin das Konto.

Der letzte aktive Admin kann sich nicht selbst löschen (`409`); zuerst einen weiteren Admin
ernennen. Antwort `200` (`status: deleted`) oder, während ein Auftrag noch läuft, `202`
(`status: pending`, wie oben); in beiden Fällen enden alle Sitzungen des Kontos, und die Seite
wechselt zur Anmeldung bzw. zur Abmeldung beim IdP. Protokolliert wird
`user_deletion_requested`/`user_deleted` mit `by: self`.

## Auskunft und Datenexport

„Daten exportieren“ auf der Kontoseite lädt ein ZIP-Archiv mit allem, was Skriptor über das
Konto speichert (Art. 15/20 DSGVO):

| Datei | Inhalt |
|---|---|
| `account.json` | Kontodaten: E-Mail, Rolle, Anmeldeart, SSO-Kennung, Zeitpunkte (Anlage, letzte Anmeldung/Aktivität), 2FA an/aus, Benachrichtigungen, Sperr- und Löschstatus |
| `jobs.json` | alle Aufträge mit Dateiname, Status, Einstellungen, Sprache, Fehlermeldung, Zeitpunkten, Löschdaten und Transkriptliste |
| `transcripts/<Auftrag>/result.<Format>` | die noch gespeicherten Transkripte |
| `audit_events.json` | Audit-Einträge, die das Konto selbst ausgelöst hat, mit IP-Adresse und User-Agent, soweit noch gespeichert |
| `account_events.json` | Aktionen von Admins am Konto (Ereignis, Zeit, Details), ohne Admin-Identität und Netzdaten |
| `README.txt` | Beschreibung auf Deutsch und Englisch, fehlende Transkripte |

Nicht enthalten: Originalaufnahmen, Passwort-Hash und 2FA-Secret, sowie IP-Adresse und User-Agent
bei fehlgeschlagenen Anmeldungen und Sperren (`network_data_withheld: true`). Diese können von
Dritten stammen, die die E-Mail-Adresse des Kontos eingegeben haben; ob und wie sie beauskunftet
werden, entscheidet der Betreiber im Einzelfall (direkt in `audit_events`). Ein Transkript, das
im Objektspeicher fehlt oder nicht lesbar ist, steht in `jobs.json` unter `unavailable` und in
`README.txt`.

Für Admins hat jede Zeile der Nutzerverwaltung „Daten exportieren“
(`POST /api/admin/users/{id}/export`). Das ist der Weg für Auskunftsanfragen, die beim Betreiber
eingehen, und für Konten, die sich nicht selbst anmelden können (deaktiviert, in Löschung).

Technik: `POST` (Session + CSRF) gibt einen einmal gültigen Link für 60 s aus, den der Browser
sofort lädt; ein Link aus einer fremden Seite löst so keinen Export aus. Limit: 5 Exporte pro
Stunde und Konto, 30 pro Stunde und Admin. Das Archiv entsteht beim Senden, ohne Temp-Datei auf
dem `apicache`-Volume. Jeder Export wird als `data_exported` protokolliert (Anzahl Aufträge und
Transkripte; beim Admin-Export mit `target`).

## Datensparsamkeit: Logs, Audit-Protokoll, Telemetrie

**Logs.** Container-Logs werden nur nach Größe rotiert, keine Aufbewahrungsfrist greift dort.
Deshalb schreiben API und Worker keine personenbezogenen Daten hinein, die sie nicht brauchen:

- Kein Access-Log von uvicorn (`--no-access-log` im Image; die App schaltet den Logger
  `uvicorn.access` zusätzlich ab, falls jemand die API anders startet). Es enthielt die Client-IP
  und die volle URL samt Query (Objektschlüssel, OIDC-`code`/`state`, Export-Token). Stattdessen
  schreibt die API je Anfrage eine Zeile `http_request` mit Methode, Routen-Vorlage (z. B.
  `/api/jobs/{job_id}`, ohne IDs und Query), Status und Dauer; Health- und Metrik-Abfragen nicht.
- Die Logzeile `audit` enthält weder IP-Adresse noch User-Agent (die stehen nur im Audit-Eintrag,
  bis die IP-Frist sie entfernt) und E-Mail-Adressen nur als Referenz (`email_ref`).
- Caddy schreibt je Anfrage eine Zeile ohne Query-String und ohne Header, die Client-IP nur als
  Netzpräfix (Abschnitt „Logs“).
- `bootstrap_admin_created` nennt die Konto-ID statt der Adresse, `notification_sent` nicht mehr
  den Empfänger.
- Ältere Logzeilen bleiben, bis Docker sie wegrotiert (`docker compose logs` zeigt sie weiter).

**Audit-Protokoll.**

- E-Mail-Adressen stehen in Audit-Einträgen nur als pseudonyme Referenz `email_ref` (HMAC der
  normalisierten Adresse mit einem aus `app_secret_key` abgeleiteten Schlüssel), auch Adressen ohne
  Konto, die jemand bei der Anmeldung eingetippt hat. Für eine Untersuchung:
  `make audit-ref EMAIL=…` (bzw. `docker compose exec api python -m app.manage audit-ref --email …
  [--list]`) berechnet die Referenz und listet die Einträge dazu. Wird `app_secret_key` geändert,
  passen ältere Referenzen nicht mehr. Dasselbe gilt für die Login-Sperre in Redis: ihr Schlüssel
  ist `lockout:<referenz>`, nicht mehr die Adresse.
- Die Client-IP wird voll gespeichert und nach `audit_network_days` entfernt (Aufbewahrung). Mit
  `AUDIT_TRUNCATE_IP=true` speichert die API von vornherein nur das Netz (IPv4 /24, IPv6 /48);
  Angriffe einzelner Adressen lassen sich dann nicht mehr auseinanderhalten.
- `X-Request-ID` eines Clients übernimmt die API als `correlation_id` nur, wenn der Header einmal
  gesendet wurde und wie eine ID aussieht (8–64 Zeichen aus `A-Za-z0-9._:-`, etwa UUID oder
  W3C-`traceparent`); sonst bekommt die Anfrage eine zufällige UUID. Alle Audit-Einträge einer
  Anfrage tragen dieselbe ID.
- Zusätzlich auditiert: das Anlegen von Konten (`user_created` mit `via`: `bootstrap`, `cli`,
  `oidc`), Beförderung, Reaktivierung und Passwort über `create-admin` (`role_changed`,
  `user_disabled`, `password_changed`, jeweils `via: cli`) und der Download eines fremden
  Transkripts durch einen Admin (`foreign_artifact_accessed` mit Auftrag, Besitzer und Format).

**SSO-Konten** speichern keinen Anzeigenamen mehr aus dem IdP (die Oberfläche zeigte ihn nie);
übernommen werden nur Issuer, Subject, die bestätigte E-Mail-Adresse und die Rolle. Der Scope
`profile` in `OIDC_SCOPES` (Standard `openid profile email`) ist damit entbehrlich; er bleibt
Standard, weil manche IdP-Clients darauf eingestellt sind. Optional `OIDC_SCOPES=openid email`
setzen; Keycloak gibt `profile` als Standard-Client-Scope in der Regel trotzdem mit, die App wertet
die Angaben daraus aber nicht aus.

**Telemetrie der Worker.** Beide Worker (`worker`, `worker-gpu`) setzen Folgendes; die letzte
Zeile betrifft keine Telemetrie, sondern hält Code aus dem Hub aus dem Worker heraus:

| Variable | Wirkung |
|---|---|
| `PYANNOTE_METRICS_ENABLED=false` | pyannote.audio 4.0.7 sendet sonst Nutzungsmetriken an `otel.pyannote.ai` (Laden von Modell und Pipeline; bei der Sprechererkennung Dauer der Aufnahme und Sprecherzahlen) |
| `OTEL_SDK_DISABLED=true` | das OpenTelemetry-SDK (Abhängigkeit von pyannote) erzeugt nur leere Tracer, exportiert also nichts |
| `HF_HUB_DISABLE_TELEMETRY=1`, `DO_NOT_TRACK=1` | keine Nutzungsmeldungen von huggingface_hub; Modell-Downloads funktionieren weiter |
| `USE_HUB_KERNELS=NO` | transformers (ab 5.25) kann sonst kompilierte Kernels aus Repositories des Hugging Face Hub (`kernels-community/*`) holen und ungehasht im Worker ausführen; so laufen die Modelle wie vor 5.25 auf dem eigenen torch-Code von transformers |

Dieselben Werte setzt der Worker-Code als Vorgabe, falls ein Worker ohne Compose startet; ein
ausdrücklich gesetzter Wert hat Vorrang. Geprüft am Quelltext von pyannote.audio 4.0.7,
opentelemetry-sdk 1.45.3 und transformers 5.25.1 (die verwendeten Versionen).
Modell-Downloads vom Hugging Face Hub bleiben ausgehende Verbindungen.

**Temporäre Dateien.** Kopien von Aufnahmen, die ein hart beendeter Prozess hinterlassen hat
(OOM-Kill, hartes Zeitlimit, Container-Stopp), entfernt:

- die API beim Start aus `UPLOAD_TMPDIR` (Volume `apicache`), älter als 6 h;
- der Worker beim Start eines Worker-Prozesses aus `TMPDIR` (`/models/tmp`), älter als das harte
  Task-Zeitlimit plus 1 h.

Nur Dateien `tmp*` direkt im Verzeichnis, nie Unterverzeichnisse (Caches der ML-Bibliotheken).

## Backups

Das Profil `backup` startet den Dienst `pg-backup` (Image `skriptor/backup`, gebaut aus
`backup/`). Er schreibt beim Start und danach alle `BACKUP_INTERVAL_SECONDS` (Standard 86400, also
täglich) einen **Satz** nach `./backups/`. Alle Dateien eines Satzes tragen denselben Zeitstempel
(UTC):

| Datei | Inhalt |
|---|---|
| `whisperx-<ts>.dump.age` | App-Datenbank (`pg_dump -Fc`) |
| `keycloak-<ts>.dump.age` | Datenbank der gebündelten Keycloak, nur mit `BACKUP_KEYCLOAK_DB=true` |
| `minio-transcripts-<ts>.tar.zst.age` | Bucket `transcripts` (die Transkripte), tar + zstd |

Daneben liegt `erasure-journal.jsonl`, die Kopie des Löschjournals (siehe „Löschjournal“).

**Aufbewahrung:** Von jeder Art bleiben die neuesten `BACKUP_KEEP` Dateien (Standard 14), dazu
alle Dateien der `BACKUP_KEEP` neuesten **vollständigen** Sätze. Scheitert ein Teil über viele
Läufe (z. B. MinIO nicht erreichbar), rotieren die übrigen Teile so nicht den letzten vollständigen
Satz heraus; `./backups` wächst in dieser Zeit bis auf das Doppelte. Ein `BACKUP_KEEP` oder
`BACKUP_INTERVAL_SECONDS`, das keine ganze Zahl ab 1 ist (auch mit führender Null, etwa `00` oder
`014`), lässt den Dienst mit einer Fehlermeldung beenden, statt Sicherungen zu löschen.

**Nicht gesichert:** der Bucket `uploads` (Originalaufnahmen, nur bis zum Ende des Auftrags
gebraucht), Redis (Sessions, Rate-Limits, Queue), Modell-Cache, Caddy-Zertifikate und das Volume
`erasurejournal` (nur seine Kopie, s. o.). `secrets/` und `.env` getrennt und sicher aufbewahren:
Ohne das **ursprüngliche** `secrets/app_secret_key` sind die TOTP-Secrets eines Restores unlesbar
(siehe [Secrets](#secrets)).

**Verschlüsselung:** Jede Datei eines Satzes wird schon beim Schreiben mit
[age](https://age-encryption.org) für die öffentlichen Schlüssel in `BACKUP_AGE_RECIPIENTS`
verschlüsselt (Post-Quanten-Schlüssel `age1pq1…`, wie sie `age-keygen` seit age 1.4 erzeugt, oder
klassische X25519-Schlüssel; ChaCha20-Poly1305); Klartext landet nie in `./backups/` (Ausnahme: die
Kopie des Löschjournals, nur UUIDs und Zeitpunkte). Der Server braucht nur den öffentlichen
Schlüssel. Den **privaten Schlüssel nicht auf dem Server** lagern: Wer ihn hat, kann alle Backups
lesen; ohne ihn lässt sich keines mehr einspielen. Mehrere Empfänger sind möglich (z. B. Admin
und Kopie im Tresor, durch Leerzeichen getrennt). Das age im Image (1.4) warnt im Log bei jeder
Datei, die es für einen klassischen Schlüssel verschlüsselt, und spätere Versionen verweigern
solche Schlüssel, sodass der Dienst dann nicht mehr startet: Wechsle auf einen
Post-Quanten-Schlüssel (sein öffentlicher Schlüssel ersetzt den alten in `BACKUP_AGE_RECIPIENTS`)
und heb den alten privaten Schlüssel auf, bis der letzte damit verschlüsselte Satz rotiert ist.
Ohne gültiges `BACKUP_AGE_RECIPIENTS` startet
der Dienst nicht (Neustart-Schleife mit Meldung im Log); unverschlüsselt sichert er nie. Den Bucket
liest er mit dem MinIO-Service-User der App, nicht mit den Root-Zugangsdaten. Für das
Bucket-Archiv kopiert er die Objekte zuerst unverschlüsselt in ein Arbeitsverzeichnis **im
Container** (`/tmp/bucket.*`, mit der Konfiguration des MinIO-Clients samt den Schlüsseln des
Service-Users) und löscht es nach diesem Teil und bei einem Abbruch. `/tmp` ist ein tmpfs: Die
Kopie liegt nur im Arbeitsspeicher und ist spätestens mit dem Stopp des Containers weg.
Arbeitsspeicher in der Größe des Buckets einplanen.

```bash
# 1. Schlüsselpaar auf einem Admin-Rechner erzeugen (Paket "age"):
age-keygen -pq -o skriptor-backup-key.txt  # ab age 1.3, gibt "Public key: age1pq1…" aus
#    Ohne lokales age geht es mit dem Image; die Datei danach vom Server holen und dort löschen:
#    docker compose build pg-backup && docker compose run --rm --no-deps -T pg-backup age-keygen > skriptor-backup-key.txt
# 2. In .env: "backup" zu COMPOSE_PROFILES, BACKUP_AGE_RECIPIENTS=age1…, mit der gebündelten
#    Keycloak zusätzlich BACKUP_KEYCLOAK_DB=true. Dann nur diesen Dienst bauen und starten:
docker compose build pg-backup && docker compose up -d pg-backup
docker compose ps pg-backup                        # nach dem ersten Lauf "(healthy)"
docker compose logs pg-backup | grep -E 'backup ok|BACKUP FAILED'
docker compose exec pg-backup skriptor-backup once # sofort einen Satz schreiben, z. B. vor Updates
```

- **Fehler sind sichtbar:** `BACKUP FAILED: <Teil>` im Log. Nach einem fehlgeschlagenen Lauf, oder
  wenn 2 Intervalle + 1 h lang kein Lauf vollständig war, wird der Container beim nächsten
  Healthcheck (alle 5 min) `unhealthy`. In der ersten Stunde nach dem Start zeigt Docker
  stattdessen `starting`; ein fehlgeschlagener erster Lauf fällt dort also erst danach auf, im Log
  sofort. Das ist nur ein Signal: Ein Monitoring muss es abfragen (z. B.
  `docker ps --filter health=unhealthy`). Jede Datei entsteht als `.part` und wird erst nach
  Erfolg umbenannt; ein fehlgeschlagener Teil hinterlässt so keine Datei, die als Backup zählt.
- **Stoppen während eines Laufs** (`docker compose stop`, Updates): Der gerade laufende Schritt
  (ein Dump oder die Bucket-Kopie) läuft zu Ende, der Rest des Laufs entfällt, das
  Arbeitsverzeichnis wird gelöscht. Dauert der Schritt länger als 1 min (`stop_grace_period`),
  beendet Docker den Dienst hart; das Arbeitsverzeichnis verschwindet dann mit dem tmpfs, die
  `.part`-Dateien in `./backups` räumt der nächste Start auf.
- **Gleicher Host:** `./backups` liegt neben den Daten. Gegen Plattendefekt, Host-Verlust oder
  Ransomware hilft erst eine Kopie außer Haus. Da die Sätze verschlüsselt sind, kann `./backups`
  unverändert z. B. per Cron und `rsync`/`rclone` auf ein NAS oder einen S3-Speicher gehen. Dort
  gilt dessen eigene Aufbewahrungsdauer (siehe unten, `ERASURE_JOURNAL_DAYS`).
- **Ältere Versionen** schrieben unverschlüsselte `whisperx-<ts>.dump`. Sie werden nicht mehr
  rotiert, der Dienst warnt bei jedem Lauf. Nach dem ersten verschlüsselten Satz löschen
  (`sudo rm backups/*.dump`).

**Gelöschte Daten in Sicherungen.** Ein Satz enthält alles, was zu seinem Zeitpunkt in der
App-Datenbank und im Bucket `transcripts` stand (mit `BACKUP_KEYCLOAK_DB=true` auch die
Keycloak-Konten), auch Konten, Aufträge, Transkripte und Audit-Einträge, die danach gelöscht wurden,
bis er rotiert: in der Regel nach `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS` (Standard 14 Tage). Fällt
ein Teil über mehrere Läufe aus, bleiben ältere vollständige Sätze entsprechend länger liegen
(„Aufbewahrung“); den Ausfall dann beheben. Die App liest beide Werte (sie stehen in `backend_env`
wie im Dienst `pg-backup`) und zeigt das Fenster in der Admin-Oberfläche unter „Aufbewahrung &
Löschung“ → „Sicherungen“; ist es länger als das Audit-Protokoll (`audit_days`), warnt
die Karte. Dann `BACKUP_KEEP` senken oder den längeren Zeitraum in den Datenschutzhinweisen nennen
([PRIVACY.md](PRIVACY.md)).

### Löschjournal

Damit ein Restore gelöschte Konten und Aufträge nicht dauerhaft zurückbringt, hält das
**Löschjournal** jede Löschung als UUID fest (keine E-Mail-Adresse, kein Dateiname;
`app/privacy/journal.py`):

- in der Tabelle `erasure_journal`, in derselben Transaktion wie die Löschung: Phase 2 einer
  Kontolöschung (die Aufträge des Kontos sind damit abgedeckt), das Löschen eines Auftrags durch
  Nutzer oder Admin und die Fristen für Auftragseinträge. Es gehört nicht zum Audit-Protokoll, die
  Audit-Frist löscht es also nicht;
- in der Datei `erasure-journal.jsonl` außerhalb der Datenbank: Der Wartungsdienst hängt neue
  Einträge bei jeder Abfrage (alle 30 s) an die Datei im Volume `erasurejournal` an
  (`/var/lib/skriptor/journal`, `ERASURE_JOURNAL_DIR`). Läuft das Profil `backup`, kopiert
  `pg-backup` sie nach jedem Dump der App-Datenbank und zwischen den Läufen alle 5 Minuten nach
  `./backups/erasure-journal.jsonl`, also neben die Sätze (unverschlüsselt, nur UUIDs; lesbar
  für alle, damit `make erasure-replay FILE=…` sie ohne root lesen kann).

Ein Eintrag bleibt so lange, wie ein Satz von vor der Löschung **im Regelfall** noch in `./backups`
liegt: das Backup-Fenster plus 7 Tage (Standard 21 Tage), in Tabelle und Datei. Ältere Sätze deckt
das Journal nicht ab: Löschungen aus der ersten Zeit nach einem solchen Satz sind schon vergessen,
nach seinem Restore kämen diese Konten und Aufträge zurück, ohne dass `erasure-replay` sie erneut
löscht. Solche Sätze entstehen, wenn ein Teil über viele Läufe ausfällt (die neuesten vollständigen
Sätze bleiben dann länger, siehe „Aufbewahrung“; ab etwa 7 Tagen Ausfall älter als das Journal),
und durch Kopien außer Haus. Dann `ERASURE_JOURNAL_DAYS` (Tage, `0` = automatisch) rechtzeitig
entsprechend höher setzen: Es wirkt nur auf Einträge, die noch da sind. `restore-probe` warnt bei
einem Satz, der älter ist als das Journal.
Migration `0007` legt die Tabelle an und übernimmt die Löschungen, die das Audit-Protokoll noch
verzeichnet (`user_deleted`, `job_deleted`, sofern Konto bzw. Auftrag nicht mehr bestehen).

### Restore-Probe

`restore-probe` entschlüsselt einen Satz und spielt ihn in eine Wegwerf-PostgreSQL **im
Container** ein; der laufende Stack bleibt unberührt. Der private Schlüssel kommt über stdin und
liegt nur für die Dauer der Probe im Container (im tmpfs).

```bash
make restore-probe KEY=/path/to/skriptor-backup-key.txt                   # neuester vollständiger Satz
make restore-probe KEY=/path/to/skriptor-backup-key.txt TS=20260101-030000 # bestimmter Satz
# ohne make (die Wegwerf-PostgreSQL läuft als Nutzer postgres; dafür braucht der einmalige
# Container drei Capabilities, die der Dienst selbst nicht hat):
docker compose run --rm --no-deps -T --cap-add CHOWN --cap-add SETUID --cap-add SETGID \
  pg-backup restore-probe < /path/to/skriptor-backup-key.txt
```

```
Restore probe of backup set 20260101-030000 in /backups
  app database           OK  revision 0007; 12 users, 340 jobs, 1210 artifacts, 5230 audit events
  Keycloak database      OK  2 realms, 14 users
  bucket transcripts     OK  1180 objects; 30 of 1210 artifact files missing
RESTORE PROBE OK: set 20260101-030000
```

Geprüft werden: Entschlüsselung und Integrität (age, zstd), das vollständige Einspielen jeder
Datenbank in **einer** Transaktion (Abbruch beim ersten Fehler), Alembic-Revision und Zeilenzahlen,
Keycloak-Realms und welche in der App-DB verzeichneten Transkriptdateien im Archiv fehlen. Fehlende
Dateien sind normal, wenn die Lifecycle-Regel des Buckets sie schon gelöscht hat, die Zeilen aber
noch bestehen, und für Aufträge, die während des Laufs gelöscht wurden (solche Objekte überspringt
die Bucket-Kopie); springt die Zahl plötzlich, nachsehen. Jeder Fehler endet mit
`RESTORE PROBE FAILED: …` und Exit-Code 1. Ohne `TS` nimmt die Probe den neuesten
**vollständigen** Satz und nennt übersprungene neuere. Empfehlung: nach der Einrichtung und dann
regelmäßig (z. B. quartalsweise) mit dem Schlüssel aus der sicheren Ablage; das beweist auch, dass
dieser Schlüssel noch passt. Auf einem anderen Host: `backup/` und `./backups` dorthin kopieren,
`docker build -t skriptor/backup:probe backup/` und
`docker run --rm -i -v "$PWD/backups:/backups:ro" skriptor/backup:probe restore-probe < key.txt`.

### Restore

Weitere Fälle (unverschlüsselte Dumps, Keycloak-Dumps ohne `BACKUP_KEYCLOAK_DB`, Totalverlust):
[RUNBOOKS.md](RUNBOOKS.md#wiederherstellung).

Nur im Wartungsfenster und erst nach einer erfolgreichen Restore-Probe des Satzes. Meldet sie
`WARNING: set … is … days old`, ist der Satz älter als das Löschjournal („Löschjournal“):
Konten und Aufträge, die in den ersten Tagen nach ihm gelöscht wurden, kämen zurück, und
`erasure-replay` löschte sie nicht erneut. Dann einen neueren Satz nehmen. App-DB,
Keycloak-DB und Bucket aus **demselben Satz** nehmen: SSO-Konten hängen an Issuer und `sub` der
Keycloak. Nur in dieselbe oder eine neuere Skriptor-Version einspielen (`migrate` hebt das Schema
an, ein Downgrade gibt es nicht). Die Befehle lesen Datenbank, Rolle und Bucket aus der Umgebung
der Container (`POSTGRES_DB`, `POSTGRES_USER`, `MINIO_BUCKET_TRANSCRIPTS`).

**Nach einem Verlust von `pgdata`** (Volume neu angelegt, Postgres neu initialisiert, falsche
`POSTGRES_DB`): den Dienst `maintenance` angehalten lassen (`docker compose stop maintenance`), bis
der richtige Satz eingespielt ist. Seine Läufe halten verwaiste Objekte zwar zurück, solange die
Datenbank kein Konto oder keinen Auftrag hat (siehe „Wartungsdienst & Löschläufe“), aber der
Bucket `uploads` und alle Objekte, die nach dem Satz entstanden sind, stehen in keiner Sicherung:
Was er dort löscht, ist endgültig weg.

1. **Vorher**, solange die Datenbank noch lesbar ist, das Journal und den aktuellen Stand sichern:
   `make erasure-export` (schreibt `backups/erasure-export-<Zeit>.jsonl`; oder
   `docker compose exec -T api python -m app.manage erasure-journal export > datei.jsonl`) und
   `docker compose exec pg-backup skriptor-backup once` (Rückweg). Ist die Datenbank schon
   verloren, reichen die Journaldatei im Volume und ihre Kopie in `./backups`.
2. Dienste anhalten, die schreiben oder löschen:
   `docker compose stop caddy api maintenance worker worker-gpu keycloak pg-backup`.
3. App-DB neu anlegen, den Dump in einer Transaktion einspielen und auf den aktuellen Stand
   bringen:

   ```bash
   TS=20260101-030000; KEY=/path/to/skriptor-backup-key.txt
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; export PGHOST=postgres PGUSER="$POSTGRES_USER" PGPASSWORD="$(cat /run/secrets/postgres_password)"
     dropdb --force "$POSTGRES_DB"; createdb -T template0 "$POSTGRES_DB"
     age -d -i /tmp/key /backups/whisperx-$TS.dump.age |
       pg_restore -d "$POSTGRES_DB" --exit-on-error --single-transaction
   ' < "$KEY"
   docker compose run --rm migrate
   ```

   Mit eingeschränkter DB-Rolle (`POSTGRES_APP_USER`) `pg_restore` zusätzlich `--no-privileges`
   geben, `migrate` vergibt ihre Rechte danach neu („Eingeschränkte DB-Rolle“). Die Datenbank wird
   neu angelegt, weil `pg_restore --clean` nur entfernt, was im Dump steht: Stammt der Dump von vor
   einem Update, blieben die Tabellen der neueren Migrationen stehen, und `migrate` bräche ab (API
   und Wartungsdienst starten dann nicht). `migrate` hebt einen älteren Dump auf den aktuellen
   Stand: Ein Dump von vor dem Update auf diese Version kommt mit „Vorschau ausstehend“ zurück
   (`0003`, es wird nichts nach Fristen gelöscht, bis ein Admin aktiviert), und `0007` übernimmt die
   Löschungen, die sein Audit-Protokoll verzeichnet, ins Journal. Schlägt das Einspielen nach
   `dropdb` fehl, den Schritt mit dem in Schritt 1 geschriebenen Satz wiederholen.
4. Keycloak-DB (nur gebündelte Keycloak), analog:

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; export PGHOST=keycloak-db PGUSER=keycloak PGPASSWORD="$(cat /run/secrets/kc_db_password)"
     dropdb --force keycloak; createdb -T template0 keycloak
     age -d -i /tmp/key /backups/keycloak-$TS.dump.age | pg_restore -d keycloak --exit-on-error --single-transaction
   ' < "$KEY"
   ```

5. Transkripte zurückspielen (ergänzt und überschreibt, löscht nichts im Bucket):

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; mkdir /tmp/r; B=$MINIO_BUCKET_TRANSCRIPTS
     age -d -i /tmp/key /backups/minio-$B-$TS.tar.zst.age | zstd -dc | tar --no-same-owner -C /tmp/r -xf -
     printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" |
       mcli --config-dir /tmp/.mcli alias set local http://minio:9000 --api S3v4 >/dev/null
     mcli --config-dir /tmp/.mcli mirror --overwrite --quiet "/tmp/r/$B" "local/$B"
   ' < "$KEY"
   ```

6. Aufträge, die beim Backup offen waren, stehen in keiner Queue mehr; als fehlgeschlagen markieren:

   ```bash
   docker compose exec -T postgres sh -c \
     'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "$1"' sh "UPDATE jobs
     SET status = 'failed', stage = 'failed', finished_at = now(), updated_at = now(),
         error = 'Durch eine Datenwiederherstellung abgebrochen. Bitte erneut starten.'
     WHERE status IN ('pending', 'queued', 'running')"
   ```

7. Aufbewahrung prüfen, ohne den Dienst zu starten: Die eingespielte Datenbank bringt ihre eigenen
   Einstellungen mit (etwa den Modus Vorschau oder andere Fristen).
   `docker compose run --rm --no-deps maintenance python -m app.manage retention preview` zeigt
   Modus und Anzahlen.
8. Löschungen wiederholen, erst zählen, dann ausführen:

   ```bash
   make erasure-replay DRY_RUN=1
   make erasure-replay FILE=backups/erasure-export-<Zeit>.jsonl   # Export aus Schritt 1, falls vorhanden
   ```

   Ohne `FILE` liest der Befehl die Journaldatei des Wartungsdienstes; mit `FILE` zusätzlich den
   Export (eine Kopie aus `./backups` ebenso). Er übernimmt fehlende Einträge in die Tabelle und
   löscht jedes Konto und jeden Auftrag aus dem Journal, die es wieder gibt: Konten über die
   normale zweiphasige Löschung (`deletion_requested_by: restore`, Audit `user_deletion_requested`
   und `user_deleted` mit `by: restore`), Aufträge mit ihren Objekten, also auch den in Schritt 5
   zurückgespielten Transkripten. Protokolliert wird `erasure_replayed` mit Anzahlen. Endcode 1,
   wenn etwas offen blieb: ein Konto mit laufendem Auftrag (der Wartungsdienst schließt es ab) oder
   der letzte aktive Admin (erst einen weiteren Admin anlegen, dann erneut ausführen).
9. **Erst jetzt** alle Dienste starten: `docker compose up -d`. Der erste Lauf des Wartungsdienstes
   folgt sofort. Er entfernt die MinIO-Objekte aller Aufträge, die **nach dem Satz** entstanden
   sind: Die Datenbank kennt sie nicht mehr, niemand kann sie abrufen, und auch ein später
   eingespielter neuerer Satz bekäme sie nicht zurück. Sind es mehr als 20 % der Objekte eines
   Buckets (und mindestens 20), hält er sie zurück und meldet „held back“ im Lauf-Verlauf; dann
   prüfen, ob der richtige Satz eingespielt ist, und erst danach `make retention-run FORCE_ORPHANS=1`.

Danach prüfen: lokale Anmeldung mit TOTP (beweist das passende `app_secret_key`), SSO-Anmeldung
eines bestehenden Kontos, Auftragsliste und ein Transkript laden. Zurückgespielte Transkripte löscht
der Wartungsdienst nach den Fristen ihrer Aufträge; die Lifecycle-Regel des Buckets (Rückfallebene)
zählt für sie ab dem Zurückspielen neu.

Die Wiederholung läuft nie von selbst: Wer einen Satz gerade einspielt, um eine versehentliche
Löschung rückgängig zu machen, nimmt dieses Konto bzw. diesen Auftrag vor Schritt 8 (Wartungsdienst
noch angehalten, er schreibt dieselbe Datei) aus dem Journal: `make erasure-forget ID=<UUID>` (bzw.
`docker compose run --rm --no-deps maintenance python -m app.manage erasure-journal forget --id …`)
entfernt den Eintrag aus Tabelle und Datei; aus einem Export oder der Kopie in `./backups` die Zeile
von Hand löschen (die Kopie gehört root: mit `sudo` oder in einer eigenen Kopie, die dann `FILE`
erhält). Die UUID liefert nach dem Einspielen die Datenbank selbst, etwa
`docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "SELECT id FROM users WHERE email = '…'"`.
Findet der Wartungsdienst beim Start (und danach täglich)
Konten oder Aufträge, die laut Journal gelöscht sind, schreibt er die Warnung
`erasure_journal_replay_needed` mit ihrer Anzahl ins Log (`docker compose logs maintenance`).

`erasure-replay` und `erasure-forget` laufen in einem einmaligen Container des Dienstes
`maintenance` (`docker compose run --rm --no-deps`), weil nur er die Journaldatei eingebunden hat;
der Dienst selbst und seine Läufe bleiben dabei aus. Ohne die Datei zählen nur die Einträge der
Datenbank und die mit `--file` übergebenen. Fehlt die Journaldatei (Volume neu angelegt), schreibt
der Dienst beim nächsten Abfragen alle Einträge der Tabelle neu hinein
(`erasure_journal_file_recreated` im Log).

## E-Mail-Benachrichtigungen (optional)

Sobald `SMTP_HOST` **und** `SMTP_FROM` gesetzt sind, mailt der Worker dem Auftraggeber, wenn eine
Transkription fertig ist, die länger als `NOTIFY_MIN_SECONDS` (Default 120 s) lief. Relevante
`.env`-Schlüssel:

```
SMTP_HOST=              # leer = Benachrichtigungen aus
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=          # leer = secrets/smtp_password (Docker-Secret); sonst .env schützen (chmod 600)
SMTP_FROM=skriptor@example.com
SMTP_STARTTLS=true
SMTP_SSL=false
NOTIFY_MIN_SECONDS=120
NOTIFY_INCLUDE_FILENAME=false   # true = Dateiname der Aufnahme in Betreff und Text
```

Der Versand ist best-effort: schlägt er fehl, wird das geloggt (nur Auftrags-ID und Fehlerart, nie
die Empfängeradresse), der Job bleibt davon unberührt.

Sparsam ausgelegt (die Mail verlässt den Einflussbereich der App, Relays und Postfächer behalten
sie):

- Inhalt: Status und Link zum Auftrag. Den Dateinamen der Aufnahme nur mit
  `NOTIFY_INCLUDE_FILENAME=true`; Transkripttext nie.
- Empfänger: nur Konten mit bestätigter Adresse (`email_verified`; bei SSO-Konten nur, solange der
  IdP die gespeicherte Adresse beim letzten Login als verifiziert gemeldet hat; SSO-Konten ohne
  bestätigte Adresse haben eine Platzhalteradresse `…@sso.local` und bekommen nichts), die die Mails
  nicht abgeschaltet haben. Deaktivierte Konten und Konten, deren Löschung läuft, bekommen keine.
- Abschalten: Jede Person kann die Mails auf der Kontoseite („Benachrichtigungen“) abschalten
  (`PATCH /api/account/preferences`, `notify_on_completion`). Der Schalter erscheint nur, wenn SMTP
  eingerichtet ist.

**TLS:** `SMTP_STARTTLS=true` (Submission, meist Port 587) oder `SMTP_SSL=true` (implizites TLS,
meist Port 465; hat Vorrang vor `SMTP_STARTTLS`). In beiden Fällen prüfen Worker und API
(Freigabe-Mails im Pilotmodus) das Zertifikat des Relays gegen die System-CAs des Images (Paket
`ca-certificates`) und den Hostnamen gegen `SMTP_HOST`; erlaubt ist TLS ab 1.2. `SMTP_HOST` muss
deshalb so im Zertifikat stehen (Subject Alternative Name); eine IP-Adresse oder ein interner
Alias, die dort fehlen, scheitern. Selbstsignierte Zertifikate und Zertifikate einer privaten CA
werden abgelehnt. Bietet der Server trotz `SMTP_STARTTLS=true` kein STARTTLS an, bricht der
Versand ab, statt unverschlüsselt weiterzumachen. Anmeldung (`SMTP_USER`/`SMTP_PASSWORD`) und Mail
laufen erst über die geprüfte Verbindung. Abgelehnte Verbindungen stehen als `notification_failed`
im Worker-Log bzw. `approval_notification_failed` im API-Log, mit dem Fehlertyp
(`SSLCertVerificationError` bei fremder CA oder falschem Hostnamen, `SMTPNotSupportedError` ohne
STARTTLS-Angebot). Mit `SMTP_STARTTLS=false` und `SMTP_SSL=false` geht alles unverschlüsselt über
das Netz, auch die Zugangsdaten; das nur für ein Relay im selben vertrauenswürdigen Netz nutzen.

## Observability

`observability`-Profil startet Prometheus, das die API intern unter `/api/metrics` scrapt
(am Edge geblockt, also nicht öffentlich) und die Alert-Regeln aus `observability/alerts.yml`
auswertet. Jeder Scrape liest Postgres und den Celery-Broker in Redis; fehlt einer davon, schlägt
der Scrape fehl.

| Metrik | Bedeutung |
|---|---|
| `whisperx_users_total` | Anzahl der Konten |
| `whisperx_jobs_total{status}` | Jobs je Status; jeder Status erscheint, auch mit 0 |
| `whisperx_job_oldest_age_seconds{state="waiting"}` | Alter des ältesten wartenden Jobs (`pending`/`queued`) seit Anlage; 0 = keiner |
| `whisperx_job_oldest_age_seconds{state="running"}` | Laufzeit des ältesten laufenden Jobs seit Start; 0 = keiner |
| `whisperx_job_time_limit_seconds` | hartes Zeitlimit pro Job (`MAX_AUDIO_SECONDS` + 2400 s) |
| `whisperx_celery_queue_length` | Nachrichten in der Broker-Queue `transcription` |
| `whisperx_celery_unacked_messages` | Nachrichten, die ein Worker hält, aber noch nicht bestätigt hat (laufende oder gerade abgeholte Jobs) |
| `whisperx_jobs_stuck` | laufende Jobs, deren Worker die Lease nicht mehr hält (siehe „Hängende Jobs“). Nach dem Absturz eines Kindprozesses kann der Wert für wenige Sekunden steigen, bis die Neuzustellung den Job übernimmt |
| `whisperx_http_request_duration_seconds{method,route,status}` | Histogramm der Anfragedauer bis zum vollständig gesendeten Response |

Im Histogramm ist `route` das Routen-Template (z. B. `/api/jobs/{job_id}`, nie eine Job-ID) bzw.
`unmatched`, wenn keine Route passt; `status` ist die Klasse (`2xx` … `5xx`). Es zählt im
API-Prozess und beginnt nach einem Neustart der API bei 0. Beispiel, 95-%-Quantil je Route:
`histogram_quantile(0.95, sum by (le, route) (rate(whisperx_http_request_duration_seconds_bucket[5m])))`.

**Alerts.** Ein Alertmanager gehört nicht zum Stack. Ausgelöste Alerts zeigt Prometheus selbst:

```bash
docker compose exec prometheus wget -qO- http://localhost:9090/api/v1/alerts
```

Für Benachrichtigungen einen Alertmanager betreiben und im auskommentierten `alerting`-Block in
`observability/prometheus.yml` eintragen. Die Regeln haben Unit-Tests
(`observability/alerts.test.yml`, `promtool test rules`); die CI prüft Konfiguration und Regeln
mit dem gepinnten Prometheus-Image.

| Alert | Auslöser | Vorgehen |
|---|---|---|
| `SkriptorApiDown` (critical) | Scrape schlägt 5 min lang fehl | `docker compose ps api`, `make logs S=api`; `/api/readyz` zeigt, ob Postgres oder Redis fehlt |
| `SkriptorApiErrors` | in 10 min mindestens 5 und mehr als 5 % der Anfragen mit 5xx | `make logs S=api`; die betroffene Route zeigt `whisperx_http_request_duration_seconds_count{status="5xx"}` |
| `SkriptorQueueStuck` | 15 min lang warten Jobs, aber keiner läuft | Worker prüfen: `docker compose ps`, `make logs S=worker` (bzw. `S=worker-gpu`). Läuft er fehlerfrei, siehe `SkriptorBrokerMessageLost` |
| `SkriptorBrokerMessageLost` | 15 min lang mehr wartende Jobs als Broker-Nachrichten, die sie starten können | Nachrichten verloren, z. B. nach einem Redis-Restore oder einem Absturz zwischen Anlage und Einreihen. Diese Jobs startet kein Worker mehr, sie belegen aber das Kontingent `MAX_ACTIVE_JOBS_PER_USER`. Der Eigentümer bricht sie ab und legt sie neu an; sonst setzt der Wartungsdienst sie auf „fehlgeschlagen“ (`pending` nach 1 h, `queued` nach 7 Tagen) |
| `SkriptorJobStuck` | 5 min lang laufende Jobs ohne Worker (`whisperx_jobs_stuck`) | Worker hart beendet oder Job am harten Zeitlimit abgebrochen. `docker compose exec api python -m app.manage stuck-jobs` listet sie, `--fail` setzt sie auf „fehlgeschlagen“ (siehe „Hängende Jobs“); der Eigentümer startet sie danach neu |
| `SkriptorJobNotCompleting` | ältester laufender Job über dem harten Zeitlimit + 10 min | Der Worker-Prozess wurde hart beendet oder die Nachricht ging verloren; der Job wird nicht mehr fertig. `app.manage stuck-jobs --fail` setzt ihn sofort auf „fehlgeschlagen“ (siehe „Hängende Jobs“), sonst tut das der Wartungsdienst nach dem harten Zeitlimit plus 1 h; der Eigentümer startet ihn danach neu |

Unerledigte Jobs auflisten (nur lesend; Default-Nutzer und -Datenbank `whisperx`):

```bash
docker compose exec -T postgres psql -U whisperx -d whisperx -c \
  "SELECT id, user_id, status, created_at, started_at FROM jobs
   WHERE status IN ('pending', 'queued', 'running') ORDER BY created_at"
```

## Logs

Alle Dienste schreiben auf stdout/stderr, Docker rotiert nach Größe (`json-file`, 5 × 10 MB je
Dienst); `make logs S=<dienst>` zeigt sie.

- **api, Worker und maintenance**: mit `ENVIRONMENT=prod` eine JSON-Zeile je Ereignis (`timestamp`,
  `level`, `event`; Zeilen aus Bibliotheken wie uvicorn, SQLAlchemy oder Celery zusätzlich mit
  `logger`), in `dev` lesbare Key-Value-Zeilen. `LOG_LEVEL` gilt für alle, das `--loglevel` im
  Worker-Kommando wirkt nicht mehr. Klartext bleiben die zwei Startzeilen von uvicorn vor dem
  App-Start und das Startbanner von Celery. uvicorns Access-Log ist aus, die API schreibt je
  Anfrage eine Zeile `http_request` („Datensparsamkeit: Logs, Audit-Protokoll, Telemetrie“). httpx
  loggt nur Warnungen, sonst stünde jede ausgehende URL im Log (auch das HIBP-Präfix eines
  Passwort-Hashes).
- **Caddy**: JSON-Zeilen für jeden Request (`http.log.access`) und für Fehler beim Bearbeiten
  (`http.log.error`, z. B. `502`). Query-Strings sind zu `?REDACTED` gekürzt (sie tragen
  OIDC-`code`/`state`, presigned S3-Signaturen und Upload-Keys), Request- und Response-Header fehlen
  (CSRF-Token, `Location` mit OIDC-Code), Client-IPs stehen nur als Netzpräfix im Log: `/24` (IPv4)
  bzw. `/48` (IPv6), einstellbar über `CADDY_LOG_IPV4_PREFIX`/`CADDY_LOG_IPV6_PREFIX` (`32`/`128`
  = volle Adresse). Die volle IP für Login-Analysen steht im Audit-Log (bis zur IP-Frist, mit
  `AUDIT_TRUNCATE_IP` nur das Netz). Ein äußerer Proxy (Subpath-Betrieb) loggt nach seiner eigenen
  Konfiguration; dort dieselbe Kürzung setzen.

```bash
# Caddy: Requests der letzten Stunde, die nicht mit 2xx/3xx beantwortet wurden
docker compose logs --no-log-prefix --since 1h caddy | grep '"logger":"http.log.access"' | grep -v '"status":[23]'
```

## Skalierung

- **GPU-gebunden**: ein Worker-Prozess pro GPU (`--concurrency=1`, Modell bleibt warm). Für mehr
  Durchsatz mehr GPUs + je einen Worker (`CUDA_VISIBLE_DEVICES`, eigener `-n`-Name, eigene Queue optional).
  Eine Lease je Job (`lease:<job_id>` in Redis) sorgt dafür, dass ein erneut zugestellter Auftrag
  nicht ein zweites Mal startet, solange ein anderer Worker ihn noch bearbeitet.
- **API** ist zustandslos (Sessions in Redis) → horizontal skalierbar hinter Caddy.

## Ressourcenlimits

Per `.env` einstellbar (cgroup-Limits). Sie greifen bei `docker compose up -d`; die betroffenen
Container werden dabei neu erstellt.

| Variable | Default | Dienst | Hinweis |
|---|---|---|---|
| `API_MEM_LIMIT` | `512M` | api | |
| `API_PIDS_LIMIT` | `256` | api | zählt Prozesse **und** Threads; `-1` = unbegrenzt |
| `WORKER_MEM_LIMIT` | `8G` | worker (CPU) | Modelle bleiben je Größe/Ausrichtungssprache resident |
| `WORKER_PIDS_LIMIT` | `1024` | worker, worker-gpu | Torch-/OpenMP-Threadpools wachsen mit der Kernzahl |
| `WORKER_GPU_MEM_LIMIT` | `0` (aus) | worker-gpu | opt-in, siehe unten |
| `MAINTENANCE_MEM_LIMIT` | `256M` | maintenance | PIDs fest auf 64 |

Die Dauerdienste der Infrastruktur haben feste PID-Limits und kein Speicherlimit (Abschnitt
„Container-Härtung“).

Reißt ein Worker sein Speicherlimit, beendet der Kernel-OOM-Killer in der Regel den
Celery-Kindprozess. Dank `acks_late`/`reject_on_worker_lost` wird der Job erneut zugestellt (er startet
nach bis zu zwei Minuten, sobald die Lease des abgestürzten Prozesses abgelaufen ist); nach drei
Abbrüchen gilt er als fehlgeschlagen („Job wiederholt abgebrochen“). Limits daher großzügig wählen.

**Unified Memory (DGX Spark / GB10):** Die GPU nutzt den System-DRAM mit. GPU-Allokationen
(`cudaMalloc`) werden laut Messungen im NVIDIA-Developer-Forum **nicht** auf das cgroup-Limit
angerechnet. `WORKER_GPU_MEM_LIMIT` begrenzt also nur den CPU-Anteil (Python, Audio-Puffer, Laden der
Modelle) und schützt den Host **nicht** vor erschöpftem GPU-Speicher. Deshalb ist es standardmäßig aus.
Vor dem Setzen auf der Zielhardware messen, während kein Job läuft:

```bash
docker compose up -d --force-recreate worker-gpu   # frische cgroup => memory.peak ab Start
C=$(docker compose ps -q worker-gpu)
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max   # max / 1024
# Referenzjob starten (z. B. 30-min-MP3 mit Diarization) und parallel mitschreiben:
while sleep 2; do docker stats --no-stream --format '{{.MemUsage}} {{.PIDs}}' "$C"; \
  nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader; done | tee /tmp/wx-mem.log
# nach dem Job:
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events
```

`memory.peak` (Bytes) ist der CPU-seitige Spitzenwert. Er enthält zurückgewinnbaren Page-Cache und ist
daher eher zu hoch. Empfehlung: `WORKER_GPU_MEM_LIMIT` ≥ 2 × `memory.peak` setzen und danach denselben
Job sowie einen kurzen Job in einer zweiten Sprache wiederholen. Erwartet werden gleiche Laufzeit,
`oom_kill 0` in `memory.events` und `docker inspect -f '{{.State.OOMKilled}}' "$C"` = `false`.
Zurücksetzen mit `WORKER_GPU_MEM_LIMIT=0`.

## Container-Härtung

Alle Dienste laufen mit `no-new-privileges` und `cap_drop: ALL` (Anker `x-hardened` in
`docker-compose.yml`). Images, die als root starten, bekommen nur die Capabilities zurück, die ihr
Entrypoint braucht. `backend/tests/test_compose_hardening.py` hält die Matrix fest.

| Dienst | Prozess | `cap_add` | Rootfs | tmpfs | PID-Limit |
|---|---|---|---|---|---|
| caddy | root | `NET_BIND_SERVICE` | read-only | `/tmp` | 512 |
| api | uid 10001 | – | read-only | `/tmp` | `API_PIDS_LIMIT` |
| migrate | uid 10001 | – | read-only | `/tmp` | – (Einmaljob) |
| maintenance | uid 10001 | – | read-only | `/tmp` | 64 |
| worker | uid 10001 | – | read-only | `/tmp` | `WORKER_PIDS_LIMIT` |
| worker-gpu | uid 10001 | – | read-only, abschaltbar | `/tmp` | `WORKER_PIDS_LIMIT` |
| frontend | root | – | read-only | – | – (Einmaljob) |
| postgres, keycloak-db | root → `postgres` | `CHOWN DAC_OVERRIDE FOWNER SETGID SETUID` | read-only | `/var/run/postgresql` | 512 |
| redis | root → `redis` (uid 999) | `CHOWN DAC_OVERRIDE SETGID SETUID` | read-only | – | 128 |
| minio | root | – | read-only | `/tmp` | 1024 |
| minio-init | root | – | read-only | `/tmp` | – (Einmaljob) |
| keycloak | uid 1000 | – | beschreibbar | – | 1024 |
| prometheus | `nobody` | – | read-only | – | 512 |
| pg-backup | root | `DAC_OVERRIDE` | read-only | `/tmp`, `/var/tmp` | 128 |

- **Capabilities:** Die von Postgres und Redis braucht nur der Entrypoint, solange er als root
  läuft. Er prüft bzw. übernimmt das Datenverzeichnis (`find … -exec chown`; ab dem zweiten Start
  ist es `0700`, daher `DAC_OVERRIDE`) und wechselt dann den Nutzer (`gosu` bzw. `setpriv`). Die
  Server selbst laufen ohne Capabilities. `/usr/bin/caddy` trägt die Datei-Capability
  `cap_net_bind_service`; ohne sie scheitert schon der Start (`operation not permitted`).
  `pg-backup` behält `DAC_OVERRIDE`, damit `./backups` auch dann beschreibbar bleibt, wenn das
  Verzeichnis dem Betreiber statt root gehört, und damit es das Löschjournal (uid 10001, `0640`)
  lesen kann. `make restore-probe` gibt nur dem einmaligen Container der Probe zusätzlich `CHOWN`,
  `SETUID` und `SETGID` (die Wegwerf-PostgreSQL läuft als Nutzer `postgres`; „Backups“).
- **Dateirechte:** Ohne `DAC_OVERRIDE` liest root nur, was ihm gehört oder world-readable ist. Die
  Secret-Dateien müssen deshalb wie dokumentiert `0644` sein (Abschnitt „Secrets“), und
  `redis/redis.conf` muss world-readable sein, weil Redis sie als uid 999 liest (sonst bricht Redis
  mit `can't open config file … Permission denied` ab; `chmod 644 redis/redis.conf`, Standard bei
  `git clone` mit umask `022`). MinIO startet bei
  leeren oder unlesbaren Zugangsdaten nicht, statt auf die bekannten Default-Zugangsdaten
  zurückzufallen.
- **Limits:** PID-Limits zählen Prozesse und Threads. Die festen Werte liegen weit über dem
  gemessenen Leerlauf (Keycloak ≈ 55, MinIO ≈ 15, Caddy ≈ 13, Postgres ≈ 7 plus ein Prozess je
  Verbindung); ändern per `docker-compose.override.yml`. Speicherlimits haben nur api, maintenance
  und Worker: Ein OOM-Kill von Postgres, Redis, MinIO oder Keycloak wöge schwerer als der Schutz.
- **Keycloak** behält ein beschreibbares Rootfs: Im Produktionsmodus (`start --optimized`) baut
  sie den Server zwar nicht mehr bei jedem Start neu, der Betrieb mit read-only-Rootfs ist aber noch
  nicht geprüft (sie schreibt unter `/opt/keycloak/data`).

**Update einer bestehenden Installation:** Vorher `stat -c '%a %n' secrets/* redis/redis.conf`
prüfen (überall `644`). `docker compose up -d` erstellt die geänderten Dienste neu, auf einem
GPU-Host auch den Worker (vorher drainen, Abschnitt „Updates und Neustarts ohne Jobverlust“). Redis läuft
danach als uid 999; sein Entrypoint übernimmt beim ersten Start einmalig die bisher root-eigenen
Dateien in `/data`. Rückweg: die vorherige `docker-compose.yml` wiederherstellen und
`docker compose up -d`; Redis läuft dann wieder als root mit Default-Capabilities und liest seine
Dateien weiter.

**GPU-Worker read-only:** Beschreibbar sind nur `/models` (HOME, TMPDIR, die HF-, Torch- und
XDG-Caches, `CUDA_CACHE_PATH`; Triton und Matplotlib legen ihre Caches per Default unter HOME ab)
und `/tmp`. Die CI kann das nicht prüfen (keine GPU). Vor dem ersten Update auf dem GPU-Host
deshalb in einem eigenen Compose-Projekt testen, das weder die laufenden Container noch deren
Volumes berührt:

```bash
nvidia-ctk --version    # 1.20.0 startet read-only-Container mit CDI ggf. nicht (behoben in 1.20.1)
docker compose -p skriptor-ro -f docker-compose.yml run --rm --no-deps worker-gpu python -c \
  "import torch, ctranslate2, whisperx, pyannote.audio; print(torch.cuda.is_available(), ctranslate2.get_cuda_device_count())"
docker compose -p skriptor-ro -f docker-compose.yml down -v
```

Erwartet: `True 1` und keine `read-only file system`-Meldung. Startet der Worker read-only nicht,
in `.env` `WORKER_GPU_READ_ONLY=false` setzen und `docker compose up -d worker-gpu`; der Rest der
Härtung bleibt aktiv.

Prüfen nach dem Update:

```bash
docker compose ps                     # alles running/healthy, keine Restart-Schleifen
docker compose top redis postgres     # redis-server und postgres laufen nicht als root
docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' $(docker compose ps -q worker-gpu)   # GPU-Host: true
docker compose logs --since 10m | grep -i -E 'operation not permitted|permission denied|read-only file system'
```

## Updates und Neustarts ohne Jobverlust (Drain)

`docker compose up -d` (bei geändertem Image oder geänderter Konfiguration), `stop`, `restart` und
`down` schicken den betroffenen Containern `SIGTERM` und warten höchstens deren `stop_grace_period`.
Danach folgt `SIGKILL` (Docker-Default: 10 s).

| Dienst | Wartezeit | Verhalten bei `SIGTERM` |
|---|---|---|
| `worker`, `worker-gpu` | `WORKER_STOP_GRACE_PERIOD` (Default `30m`, Format wie `90s`, `1h`) | Celery fährt warm herunter: Es nimmt keinen neuen Job mehr an, rechnet den laufenden zu Ende und beendet sich. Ohne laufenden Job endet der Worker sofort. Solange er wartet, startet `up -d` keinen der neu erstellten Container, auch nicht die API: **Ausfall, bis der Job endet, höchstens für die Wartezeit (Default 30 Minuten)** (siehe unten). |
| `api` | 75 s | uvicorn nimmt keine neuen Verbindungen mehr an. Laufende Anfragen (v. a. Uploads im Proxy-Modus) dürfen noch 60 s weiterlaufen (`UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`). Danach bricht uvicorn sie ab, und die API löscht vor dem Beenden die halb geschriebene Upload-Datei (bis zu 10 s). Ab dem Stopp bis zum Start der neuen API antwortet Caddy mit `502`. |
| `maintenance` | 60 s | Ein laufender Löschlauf endet nach dem aktuellen Eintrag und hält sich im Lauf-Protokoll fest; der nächste Lauf nach dem Start macht weiter. |

**Ausfall bei Updates ohne Drain:** `docker compose up -d` stoppt zuerst alle Container, die es neu
erstellt, und startet die neuen erst, wenn der letzte alte gestoppt ist. `api` und Worker entstehen
aus denselben Backend-Quellen, ein Backend-Update (`make up`, `docker compose up -d --build`) erstellt
also beide neu. Läuft dabei ein Job, bleibt die API bis zu dessen Ende aus, höchstens
`WORKER_STOP_GRACE_PERIOD`, und Caddy antwortet so lange mit `502`. Jeder andere Dienst, den derselbe
Aufruf neu erstellt (etwa Caddy mit neuem Image oder Dienste mit geänderten Ressourcenlimits), bleibt
ebenso lange aus.

Wird der Worker-Container per `SIGKILL` beendet (Job länger als die Wartezeit, `docker kill`,
Absturz des Hosts), bleibt sein Job auf „läuft“, bis Redis ihn nach dem `visibility_timeout`
(hartes Zeitlimit plus 1 h, Default rund 7 h 40 min ab Zustellung) erneut zustellt und er von vorn
beginnt, oder bis der Wartungsdienst ihn als hängend beendet (siehe „Hängende Jobs“). Jeder solche
Abbruch verbraucht einen der drei Zustellversuche („Job wiederholt abgebrochen“). Nach einem
Update ohne Drain daher `docker compose exec api python -m app.manage stuck-jobs` prüfen.

Den Worker daher **vor jedem Update, das ihn neu erstellt, drainen** (Schritte 1 und 2 vor `up -d`).
Währenddessen bleibt die API erreichbar, neue Jobs warten in der Queue. Der leere Worker stoppt danach
sofort, und die API fehlt nur für den Wechsel der Container. Ebenso drainen:

- vor einem Neustart des Hosts: Beim Herunterfahren stoppt Docker alle Container gleichzeitig und
  ignoriert `depends_on`. Postgres, Redis und MinIO enden also, während der Job noch läuft, und der
  Job scheitert trotz Wartezeit. Außerdem beendet systemd den Docker-Dienst nach seinem eigenen
  Stop-Timeout (oft 90 s).
- beim ersten Update von Version 0.2.0 oder älter: Ein bestehender Container behält die Wartezeit,
  mit der er erstellt wurde, dort 10 s.

```bash
W=worker-gpu                                   # CPU-Profil: W=worker
# Funktion statt Variable, damit es in bash und zsh (macOS) gleich funktioniert:
cel() { docker compose exec "$W" celery -A app.transcription.celery_app.celery_app "$@"; }
# 1. Keine neuen Jobs mehr annehmen (gilt für alle Worker am Broker). Neue Jobs bleiben in der Queue:
cel control cancel_consumer transcription
# 2. Wiederholen, bis kein Job mehr läuft (Ausgabe "- empty -"). Die API bleibt so lange erreichbar:
cel inspect active
# 3. Update bzw. Neustart wie gewohnt; ein neu erstellter Worker liest die Queue beim Start wieder:
docker compose up -d --build
# 4. Prüfen, dass der Worker die Queue "transcription" wieder liest:
cel inspect active_queues
#    Fehlt sie (der Worker wurde in Schritt 3 nicht neu erstellt), wieder aufnehmen:
cel control add_consumer transcription
```

Die API nicht vorab mit `docker compose up -d --build api` aktualisieren, um den Ausfall zu umgehen:
Über die Abhängigkeit `migrate` laufen dabei neue Migrationen, während der alte Worker noch rechnet.

Uploads im Proxy-Modus (`STORAGE_PROXY_MODE=true`) laufen durch die API. Ein laufender Upload
verzögert den Stopp der alten API um bis zu 60 s und wird danach abgebrochen. Ob gerade einer läuft,
zeigt vor Schritt 3 `docker compose exec api find /var/cache/wx -type f -ls` (leere Ausgabe: keiner).
Auch eine Datei, die sich nicht mehr ändert, kann zu einem laufenden Upload gehören: Die API überträgt
sie gerade an MinIO, oder der Client stockt. Reste früher hart beendeter API-Prozesse (`SIGKILL`,
Absturz) erkennt man am weit zurückliegenden Zeitstempel. Die API löscht sie bei ihrem nächsten
Start, sobald sie älter als 6 h sind („Temporäre Dateien“ unter „Datensparsamkeit: Logs,
Audit-Protokoll, Telemetrie“); vorher lassen sie sich mit
`docker compose exec api rm /var/cache/wx/<datei>` löschen (sie enthalten hochgeladenes Audio).

Bewusst sofort abbrechen, etwa in der Entwicklung: `docker compose down -t 5` bzw. `stop -t 5`, oder
`WORKER_STOP_GRACE_PERIOD=30s` in `.env`. Mehr Zeit für API-Uploads: in einer
`docker-compose.override.yml` beim Dienst `api` `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` (Sekunden) und
`stop_grace_period` gemeinsam erhöhen, `stop_grace_period` mindestens 15 s größer.

## Health / Betrieb

```bash
curl -k https://<app>/api/healthz    # Liveness
curl -k https://<app>/api/readyz     # Readiness (Postgres + Redis + MinIO)
docker compose ps                    # Health-Status der Container
make logs S=worker                   # Worker-Logs (Pipeline-Ereignisse)
```

`/api/readyz` antwortet mit `503` (`"status": "degraded"`), sobald einer der Dienste fehlt, und
nennt in `checks` je Dienst nur `ok` oder den Fehlertyp. Für MinIO prüft die API mit einem
signierten `HEAD` je Bucket Erreichbarkeit, Zugangsdaten und beide Buckets (`BucketMissing`:
`minio-init` hat sie nicht angelegt; der Service-User der App darf keine Buckets anlegen, also
`docker compose run --rm minio-init`). Verbindungsaufbau und Antwort haben je 2 s Zeit, ohne
Wiederholung; es laufen höchstens zwei solcher Prüfungen gleichzeitig.

Container-Healthchecks (`docker compose ps`, `docker inspect`):

| Dienst | Prüfung |
|---|---|
| `api` | `/api/healthz` (Liveness, ohne Abhängigkeiten) |
| `caddy` | Site `:8099` nur auf dem Loopback des Containers; nicht veröffentlicht, aus anderen Containern nicht erreichbar. Wer per `CADDYFILE` eine eigene Datei einbindet, übernimmt den Block, sonst bleibt `caddy` `unhealthy` |
| `minio` | `/minio/health/live` |
| `worker`, `worker-gpu` | Alter von `/tmp/worker-heartbeat`: Der Worker erneuert die Datei alle 15 s, solange er mit dem Broker verbunden ist und seine Hauptschleife läuft (auch während eines Jobs, der im Kindprozess läuft). Älter als 90 s ⇒ `unhealthy`, etwa bei Redis-Ausfall; nach dem Reconnect wieder `healthy`. Rechnet ein Worker beim Stoppen noch seinen Job zu Ende (warmer Shutdown, „Drain“), erneuert er die Datei nicht mehr und kann `unhealthy` werden, ohne Folgen |
| `maintenance` | `python -m app.maintenance --healthcheck`: Alter einer Heartbeat-Datei in `/tmp`, die der Dienst bei jeder Abfrage und während eines Laufs erneuert („Wartungsdienst & Löschläufe“) |
| `postgres`, `keycloak-db` | `pg_isready` |
| `redis` | `PING` |
| `keycloak` | `/health/ready` |

Die Healthchecks zeigen nur den Status: Docker startet einen `unhealthy` Container **nicht** neu,
das Monitoring muss den Status abfragen. Auf `service_healthy` warten nur `caddy` (auf `api`) und
die Dienste hinter Postgres, Redis und Keycloak-DB; `minio-init` wartet weiter mit eigener Schleife.

**Hängende Jobs:** Die Broker-Nachricht eines Jobs bleibt bis zu seinem Ende unbestätigt
(`acks_late`). Redis stellt sie erst nach dem `visibility_timeout` erneut zu; der liegt eine Stunde
über dem harten Zeitlimit (`MAX_AUDIO_SECONDS` + 40 min), beim Default also bei rund 7 h 40 min. So
kommt ein noch laufender Job nie ein zweites Mal in die Queue. Wird ein Worker aber hart beendet
(`SIGKILL`, Stromausfall) oder reißt ein Job das harte Zeitlimit (Celery bestätigt dann die Nachricht
und beendet den Prozess), steht der Job auf „läuft“, bis der Broker ihn erneut zustellt oder der
Wartungsdienst ihn nach dem harten Zeitlimit plus 1 h beendet (siehe „Wartungsdienst &
Löschläufe“). Bis dahin zählt er auf das Kontingent des Nutzers und lässt sich nicht abbrechen.
Schneller erkennt Skriptor solche Jobs an der fehlenden Lease: Der Worker erneuert sie alle 30 s,
spätestens 2 min nach seinem Ausfall gilt der Job als hängend.

```bash
docker compose exec api python -m app.manage stuck-jobs          # auflisten; Exit-Code 1, wenn es welche gibt
docker compose exec api python -m app.manage stuck-jobs --fail   # als fehlgeschlagen markieren
```

`--fail` setzt den Status sofort auf „fehlgeschlagen“ mit dem Hinweis, dass der Worker nicht mehr
erreichbar war; der Nutzer startet den Auftrag danach neu. Stellt der Broker die alte Nachricht später
doch noch zu, überspringt der Worker sie. Ohne Prometheus eignet sich der Aufruf ohne `--fail` auch
als Cron-Check. API und Worker im selben Schritt aktualisieren: Ein Worker ohne Lease (ältere
Version) ließe jeden laufenden Job als hängend erscheinen; dann kein `--fail`.
Vor einem Neustart oder Neubau des Workers laufende Jobs abwarten: „Updates und Neustarts ohne
Jobverlust (Drain)“ bzw. [Worker drainen](RUNBOOKS.md#worker-drainen).

Migrationen laufen automatisch beim Start (`migrate`-Service). Manuell: `make migrate`.
Vor einem Rollback auf ein älteres Release die Datenbank mit dem **neuen** Image auf dessen
Revision zurückführen, erst danach das alte Image starten, z. B. zurück auf 0.3.0:
`docker compose run --rm migrate alembic downgrade 0007` (Revision `0008` verwirft die in der
Administration gesetzten Links; 0.3.0 verlinkt, was `PRIVACY_URL` und `IMPRINT_URL` sagen), zurück
auf 0.2.0: `docker compose run --rm migrate alembic downgrade 0001`. Revision `0002` schlüsselt dabei die
TOTP-Secrets auf den alten Schlüssel zurück; ohne diesen Schritt startet `migrate` des alten
Images nicht (unbekannte Revision). Vollständiger Ablauf unter „Updates & Rollback“.

**Authenticator verloren** (lokales Konto mit 2FA): `make reset-totp EMAIL=…` (bzw.
`docker compose exec api python -m app.manage reset-totp --email …`) schaltet die 2FA des Kontos ab
und schreibt den Audit-Eintrag `totp_disabled` (`via: cli`). Danach meldet sich der Nutzer nur mit
dem Passwort an und richtet die 2FA im Konto neu ein. Ist das Konto nach Fehlversuchen gesperrt,
zusätzlich `make unlock EMAIL=…`. Bestehende Sessions bleiben gültig; bei Verdacht auf Missbrauch
das Konto in der Admin-Oberfläche deaktivieren (beendet alle Sessions) und neu aktivieren.
