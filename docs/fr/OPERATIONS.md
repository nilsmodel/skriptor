[English](../OPERATIONS.md) · [Deutsch](../de/OPERATIONS.md) · **Français**

# Exploitation et production

Maintenance et incidents (drainage du worker, rotation des secrets, restauration, limites d’exploitation) :
[RUNBOOKS.md](RUNBOOKS.md).

## Profils

`COMPOSE_PROFILES` détermine ce qui s’exécute (dans `.env` ou sous forme de variable d’environnement) :

| Profil | Rôle |
|---|---|
| `cpu` | worker CPU (développement / Apple Silicon) |
| `gpu` | worker CUDA (DGX Spark) — voir [GPU.md](GPU.md) |
| `keycloak` | Keycloak intégré pour le développement et les tests, en mode production (+ son propre Postgres) |
| `observability` | Prometheus (collecte interne des métriques) |
| `backup` | sauvegardes chiffrées : base de données de l’application, base de données Keycloak, bucket `transcripts` (voir « Sauvegardes ») |

Les services de base (proxy, API, service de maintenance `maintenance`, Postgres, Redis, MinIO) s’exécutent toujours.

## Keycloak externe en production

Le Keycloak intégré est destiné au développement et aux tests (un seul nœud, realm de développement). En production, utilisez un
Keycloak externe durci :

1. **Omettez** le profil `keycloak`.
2. Définissez dans `.env` :
   ```
   OIDC_ISSUER=https://sso.example.com/realms/<realm>
   OIDC_INTERNAL_URL=https://sso.example.com/realms/<realm>   # sans backchannel interne : = issuer
   OIDC_CLIENT_ID=skriptor
   OIDC_ADMIN_ROLES=skriptor-admin
   ```
3. Enregistrez le secret client dans `secrets/oidc_client_secret`.
4. **Configuration du client Keycloak** (liste de contrôle pour l’administrateur) :
   - Confidential Client, Standard Flow activé, Direct Access Grants désactivé.
   - `pkce.code.challenge.method = S256`.
   - URI de redirection : `https://<app-domain>/api/auth/oidc/callback`
   - URI de redirection après déconnexion : `https://<app-domain>` (+ `/*`)
   - Origine web : `https://<app-domain>`
   - **Mappeur d’audience** (ajoute `skriptor` comme `aud` au jeton d’accès) — sinon, la validation échoue.
   - Créez les utilisateurs avec **« Email verified »** (ou activez l’action Verify Email) : Skriptor
     ne reprend que les adresses vérifiées ; sinon, le compte reçoit `<sub>@sso.local`.
     `make create-admin` ne promeut pas les comptes SSO — pour le SSO, les droits d’administrateur proviennent du rôle Keycloak.
   - Créez et attribuez les rôles de realm `skriptor-admin` et `skriptor-user` (ou bien des rôles client
     **du client `OIDC_CLIENT_ID`** ; les rôles de même nom dans d’autres clients sont ignorés).
     Le rôle des comptes SSO est repris de Keycloak à chaque connexion et ne peut pas être modifié dans
     l’interface d’administration. Si seuls les comptes ayant `skriptor-user` doivent pouvoir se connecter :
     `OIDC_REQUIRED_ROLES=skriptor-user` (voir « Uniquement les comptes ayant un rôle donné »).
   - *Full Scope Allowed* désactivé (obsolète depuis Keycloak 26.8), et accordez les rôles de realm (`skriptor-admin`,
     `skriptor-user`, ainsi que les éventuels autres rôles de `OIDC_ADMIN_ROLES` et `OIDC_REQUIRED_ROLES`) par mappage de scopes :
     *Client scopes → `<Client>-dedicated` → Scope* ; vérifiez avec *Client scopes →
     Evaluate*. Les rôles client de ce client lui-même n’ont besoin d’aucun mappage.
5. **Facultatif : SSO uniquement** avec `LOCAL_LOGIN_ENABLED=false` dans `.env`, puis
   `docker compose up -d api`. La page de connexion n’affiche alors que le bouton SSO,
   `POST /api/auth/login` répond par `403`, et les sessions ouvertes par mot de passe prennent fin à la
   requête suivante. Auparavant, un compte SSO disposant du rôle d’administrateur doit s’être connecté une fois
   (`docker compose exec api python -m app.manage list-users` l’affiche comme `admin keycloak`).
   Sans `OIDC_ENABLED=true`, la connexion locale reste de toute façon activée, afin que personne ne se retrouve bloqué
   (avertissement `local_login_kept_on` dans le journal de l’api).
   L’administrateur initial et `make create-admin` fonctionnent sans changement ; les comptes locaux ainsi créés
   ne peuvent toutefois se reconnecter que lorsque la connexion locale est activée. Accès de secours :
   définissez `LOCAL_LOGIN_ENABLED=true`, `docker compose up -d api`, puis
   `make create-admin EMAIL=…`. L’adresse e-mail d’un compte local (y compris `BOOTSTRAP_ADMIN_EMAIL`)
   ne doit pas être l’adresse vérifiée d’un compte SSO ; sinon, Skriptor refuse la
   première connexion SSO de ce compte.

## Déploiement sous un sous-chemin derrière un Caddy externe (your-host.example/skriptor/)

Pour l’exploitation sur le DGX Spark, l’application tourne **sous un chemin**, à côté d’autres
services sur le même hôte (p. ex. une application web existante sur `/` et une API sous
`/internal`). Le Caddy externe achemine
`your-host.example/skriptor/*` vers le Caddy de cette pile. Dans ce mode, tous les
composants s’exécutent sous **une seule origine** ; les téléversements et téléchargements passent par l’API (mode proxy),
de sorte que MinIO n’a pas besoin de route propre.

> **Vous pouvez choisir librement le segment.** Cette section utilise partout `/skriptor` ;
> d’autres endroits (README, CHANGELOG) montrent `/whisperx` — ce ne sont, dans les deux cas, que des exemples.
> L’essentiel est que **`BASE_PATH`, `BASE_SEG`, `VITE_BASE_PATH`, `KC_RELATIVE_PATH`,
> `KC_HOSTNAME_URL`, `APP_PUBLIC_URL` et les blocs `handle` du proxy externe utilisent le même
> segment**. Si vous mélangez deux valeurs, vous obtenez une erreur 404 ou une page blanche.

**1. `.env` pour le mode sous-chemin :**
```
COMPOSE_PROFILES=gpu                 # gpu sur le Spark ; en local cpu (+ keycloak, voir ci-dessous)
BASE_PATH=/skriptor
BASE_SEG=skriptor
VITE_BASE_PATH=/skriptor/
STORAGE_PROXY_MODE=true
CADDYFILE=Caddyfile.subpath
APP_HOSTNAME=your-host.example
APP_PUBLIC_URL=https://your-host.example/skriptor
MAX_UPLOAD_SIZE=5GB
# ce Caddy sur des ports élevés, car le Caddy externe occupe 80/443 — uniquement sur
# loopback, afin que personne ne contourne le proxy externe (les ports Docker contournent ufw) :
CADDY_BIND_ADDRESS=127.0.0.1
CADDY_HTTP_PORT=8080
CADDY_HTTPS_PORT=8443
# SSO via un IdP externe (recommandé, voir « Keycloak externe en production ») :
OIDC_ENABLED=true
OIDC_ISSUER=https://sso.example.com/realms/your-realm
OIDC_INTERNAL_URL=https://sso.example.com/realms/your-realm
# ou bien le Keycloak intégré — uniquement durci (scripts/patch-keycloak-realm.py) :
#   COMPOSE_PROFILES=gpu,keycloak
#   KC_HOSTNAME_URL=https://your-host.example/skriptor/auth   # URL COMPLÈTE, chemin compris
#   KC_RELATIVE_PATH=/skriptor/auth                           # argument de build (voir ci-dessous)
#   OIDC_ISSUER=https://your-host.example/skriptor/auth/realms/skriptor
#   OIDC_INTERNAL_URL=http://keycloak:8080/skriptor/auth/realms/skriptor
```
Démarrage : `make secrets && docker compose up -d --build`. Important : `VITE_BASE_PATH` est un
**argument de build** — après l’avoir modifié, reconstruisez le frontend (`docker compose build frontend`).
Il en va de même pour `KC_RELATIVE_PATH` et l’image Keycloak (`docker compose build keycloak`) ;
sans reconstruction, le Keycloak intégré refuse de démarrer (`build time options have values that
differ from what is persisted`).
Il n’existe pas de sélecteur de mode distinct : `CADDYFILE`,
`BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` et `STORAGE_PROXY_MODE` constituent ensemble le mode sous-chemin. Un
`DEPLOY_MODE` provenant d’anciens fichiers `.env` n’a jamais été pris en compte et peut être supprimé.

**2. Contrat avec le proxy externe (votre proxy inverse existant).**
Six règles — en pratique, chacune d’elles correspond à exactement une erreur typique :

1. **NE PAS retirer le préfixe** → `handle`, *pas* `handle_path`. Le Caddy interne le retire lui-même.
   S’il est retiré, aucun de ses matchers ne s’applique.
2. **`header_up Host <APP_HOSTNAME>` est obligatoire.** Le Caddy interne route selon l’hôte
   HTTP ; par défaut, `reverse_proxy` envoie l’adresse de connexion (`skriptor-caddy-1:443`)
   comme hôte → aucun bloc de site ne correspond → **réponse `200` vide** (`Content-Length: 0`,
   page blanche). `tls_server_name` ne définit que le **SNI TLS** (quel certificat) et
   ne remplace *pas* l’en-tête Host — avec `tls internal`, il vous faut **les deux**.
3. **Cibles de redirection sous forme d’URL complète.** `redir /skriptor/ 302` est mal analysé : Caddy
   lit le `/skriptor/` initial comme **matcher de chemin** et `302` comme cible → la redirection
   ne se déclenche jamais. D’où `redir https://<host>/skriptor/ 302`.
4. **Blocs spécifiques avant le bloc catch-all**, et enveloppez le catch-all dans `handle { … }`
   (un `reverse_proxy` nu entre en collision avec les blocs `handle`). Écrivez les blocs **sur plusieurs
   lignes** : Caddy n’analyse pas `{ … }` avec du contenu sur la même ligne
   (`Unexpected next token after '{' on same line`).
5. **IP du client : `header_up X-Forwarded-For {remote_host}`** dans le proxy externe (écrase au lieu
   d’ajouter), et restreignez `TRUSTED_PROXIES` dans la pile Skriptor au réseau du proxy externe
   (`docker network inspect <netz> --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}'`).
   Sinon, tous les utilisateurs partagent l’IP du proxy externe → une seule limitation du débit de connexion pour tous,
   des IP d’audit sans valeur.
6. **À partir de Caddy 2.11.6 : augmentez globalement les délais d’inactivité.** Les versions récentes de Caddy interrompent
   un corps de requête ou de réponse bloqué pendant 1 minute → les téléversements volumineux se terminent par `502`. Définissez-les dans
   le bloc d’options globales du Caddy externe (un `timeouts` par route ne suffit pas ; la
   valeur par défaut du serveur a priorité) :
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
    # services existants (exemple)
    handle /internal* {
        reverse_proxy <anderer-dienst>
    }

    # /skriptor sans barre oblique -> /skriptor/  (la cible DOIT être une URL complète)
    handle /skriptor {
        redir https://your-host.example/skriptor/ 302
    }

    # Skriptor sous /skriptor/ — NE PAS retirer le préfixe :
    handle /skriptor/* {
        reverse_proxy https://127.0.0.1:8443 {
            transport http {
                tls_insecure_skip_verify        # le Caddy interne utilise une CA interne
                tls_server_name your-host.example
            }
            header_up Host your-host.example    # sans cela : réponse 200 vide
            header_up X-Forwarded-For {remote_host}   # fait foi : IP réelle du client
        }
    }

    # application principale existante en dernier (catch-all)
    handle {
        reverse_proxy <haupt-app>
    }
}
```
**Adresse amont :** Si votre proxy externe s’exécute en tant que *conteneur*, adressez-vous au Caddy interne via
le réseau Docker partagé, avec son **nom de conteneur et le port 443**
(`https://skriptor-caddy-1:443`) — le port publié sur l’hôte n’a alors aucune importance. S’il s’exécute
directement sur l’hôte, utilisez `https://127.0.0.1:${CADDY_HTTPS_PORT}` (par défaut `8443`).

**Sécuriser les ports de l’hôte (`CADDY_BIND_ADDRESS`) :** Les ports publiés par Docker contournent
ufw. Sans `CADDY_BIND_ADDRESS`, ce Caddy écoute sur **toutes** les interfaces, et n’importe qui
sur le réseau atteint directement `https://<host>:8443/` — en contournant le proxy externe (règles d’accès,
journalisation). En mode sous-chemin, définissez donc `CADDY_BIND_ADDRESS=127.0.0.1` ; un proxy externe sur
l’hôte et les tests locaux (`https://127.0.0.1:8443`, `scripts/e2e_smoke.py`) continuent de
fonctionner. Un proxy externe *conteneurisé* qui s’adresse au port de l’hôte via l’IP de la passerelle du bridge
ou via `host.docker.internal` n’atteint **pas** l’interface loopback — dans ce cas, utilisez le réseau
Docker partagé (voir ci-dessus). Avant Docker Engine 28.0, les hôtes du même segment L2 pouvaient également atteindre
les ports publiés sur `127.0.0.1`.

**3. État de la vérification :**
- ✅ **Vérifié en exploitation sur un DGX Spark (GB10) :** routage par sous-chemin derrière un
  Caddy externe, connexion locale avec des cookies limités au sous-chemin, CSRF,
  téléversement et téléchargement via le proxy, transcription GPU **y compris la reconnaissance des locuteurs**
  (~12× temps réel, voir [GPU.md](GPU.md)), ainsi que le Keycloak intégré sous
  `/<segment>/auth`, y compris des ressources statiques servies correctement.
- ⚠️ **En suspens :** la **connexion SSO de bout en bout** complète via le Keycloak *intégré* sous
  le sous-chemin. Pour cela, le realm doit être patché **avant le premier démarrage** ; sinon,
  la connexion échoue avec `Invalid parameter: redirect_uri` ou `invalid_client` :
  `python3 scripts/patch-keycloak-realm.py --public-url https://your-host.example/skriptor`
  et définissez `KEYCLOAK_REALM_FILE=./keycloak/realm-skriptor.local.json` dans `.env`
  (URI de redirection et origines web pour l’hôte, secret aléatoire dans `secrets/oidc_client_secret`,
  utilisateurs de démonstration supprimés). `--import-realm` ne met **pas** à jour un realm déjà importé
  (dans ce cas, utilisez la console d’administration ou `kcadm.sh`). Pour la production, un **Keycloak externe** est le choix robuste
  (faites pointer `OIDC_ISSUER`/`OIDC_INTERNAL_URL` vers lui, omettez le profil `keycloak`).

### Durcir le Keycloak intégré

- **Mode production :** Keycloak démarre avec `kc.sh start --optimized` à partir d’une image
  construite localement (`keycloak/Dockerfile` : épinglage de version, base de données, point de terminaison de santé et
  `KC_RELATIVE_PATH` comme options de build). Les URL publiques proviennent uniquement de `KC_HOSTNAME_URL`
  (`KC_HOSTNAME_STRICT=true`), la terminaison TLS a lieu au niveau de Caddy (`KC_HTTP_ENABLED`,
  `KC_PROXY_HEADERS=xforwarded`), et `KC_CACHE=local` tient le nœud unique à l’écart de tout
  cluster ; les sessions sont stockées dans la base de données et survivent aux redémarrages. Après une modification de
  `KC_RELATIVE_PATH` ou de `keycloak/Dockerfile` : `docker compose up -d --build keycloak`
  (`docker compose pull` ignore ce service). Les installations existantes en `start-dev` basculent
  sans migration : même version de Keycloak, même base de données ; le realm, les utilisateurs et les
  sessions sont conservés. `scripts/test-keycloak-prod.sh` le construit et le démarre en mode multi-hôte et en
  mode sous-chemin (CI).
- **Console d’administration / realm master :** Caddy répond par `403` à `…/admin/*` et `…/realms/master/*`,
  sauf pour les IP clientes figurant dans `KC_ADMIN_ALLOW` (CIDR séparés par des espaces ;
  par défaut `private_ranges`) — p. ex. uniquement le réseau VPN des administrateurs. En mode sous-chemin,
  Caddy ne voit l’IP réelle du client que si `TRUSTED_PROXIES` contient le réseau du proxy externe.
  Accès de secours sans le proxy : `kcadm.sh` via `docker compose exec keycloak …`.
  Caddy y répond par `400` aux chemins contenant `;` : les versions de Keycloak antérieures à 26.8 ignorent
  les paramètres de chemin `;`, que le matcher lit comme faisant partie du chemin. `scripts/test-kc-admin-block.sh` vérifie ce
  blocage (CI).
- **Protection contre la force brute :** le realm fourni l’active (verrouillage temporaire après 10
  tentatives échouées, d’une durée croissante de 1 min à 15 min). `--import-realm` ignore un realm **déjà
  existant** — pour les installations existantes (et toujours pour `master`), définissez-la une fois :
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
  (demande le mot de passe administrateur de Keycloak ; valeur par défaut dans `secrets/keycloak_admin_password`).
  Déverrouiller les comptes verrouillés : console d’administration → Users → *Unlock*, ou
  `$K delete attack-detection/brute-force/users -r skriptor $C`.
- **Rôles dans le jeton (mappage de scopes au lieu de *Full Scope Allowed*) :** Keycloak 26.8 marque
  l’interrupteur *Full Scope Allowed* du client comme obsolète et, chaque fois qu’il émet un jeton pour un
  client qui l’utilise encore, journalise un avertissement (`…TokenEndpoint.full-scope-allowed`). Le
  realm fourni le désactive sur le client `skriptor` et, par mappage de scopes, n’accorde que les
  rôles de realm `skriptor-admin` et `skriptor-user` : le jeton d’accès ne contient désormais que ceux-ci
  au lieu de tous les rôles de l’utilisateur (`offline_access`, `default-roles-skriptor`, rôles `account`).
  Les rôles du client `skriptor` lui-même figurent toujours dans le jeton. Convertissez une fois les realms existants
  (d’abord les mappages de scopes, puis l’interrupteur ; s’interrompt avant l’interrupteur en cas d’erreur) :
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
  La sortie doit se terminer par `skriptor,false` et les deux rôles ; une deuxième exécution est sans
  danger. Si `OIDC_ADMIN_ROLES` ou `OIDC_REQUIRED_ROLES` nomment d’autres rôles de realm, ceux-ci doivent figurer dans
  la liste `for` : Skriptor reprend le rôle du jeton à chaque connexion SSO ; sans
  mappage de scopes, les administrateurs SSO y perdent leurs droits d’administrateur, et les connexions sans le rôle obligatoire
  sont refusées. Cela s’applique à partir du prochain jeton émis ; pour revenir en arrière :
  `$K update clients/$CID $R $C -s fullScopeAllowed=true`. Ne convertissez pas les clients prédéfinis `admin-cli` et
  `security-admin-console` (realm `master`) : Keycloak les exempte de l’avertissement,
  et sans *Full Scope Allowed*, la connexion à la console d’administration peut échouer.

## TLS / domaines

En développement, l’autorité de certification interne de Caddy est utilisée (`tls internal`, codé en dur dans les Caddyfiles ; il n’existe pas de commutateur `.env`
pour cela, et un `TLS_MODE` provenant d’anciens fichiers `.env` n’a jamais été pris en compte).
Pour la production, dans `caddy/Caddyfile` :
- Remplacez les noms d’hôte `*.localhost` par de vrais domaines (`APP_HOSTNAME`, `AUTH_HOSTNAME`, `S3_HOSTNAME`).
- Supprimez les lignes `tls internal` → Caddy obtient automatiquement des certificats Let’s Encrypt.
- Définissez `email <address>` dans le bloc global (ACME).
- Faites pointer le DNS des domaines vers l’hôte et rendez les ports 80/443 accessibles.
- **HSTS** (`HSTS_VALUE`, par défaut `max-age=31536000`) : s’applique uniquement à cet hôte, pas à
  ses sous-domaines. N’ajoutez `includeSubDomains` qu’une fois que **tous** les sous-domaines parlent HTTPS
  de façon permanente. `preload` uniquement si `APP_HOSTNAME` est le domaine principal et que vous souhaitez délibérément l’inscrire sur
  la liste de préchargement des navigateurs (hstspreload.org) : l’entrée s’applique à tous les sous-domaines et
  ne peut en être retirée qu’au bout de plusieurs mois. Exemple :
  `HSTS_VALUE="max-age=31536000; includeSubDomains; preload"`. En mode sous-chemin, HSTS s’applique à
  l’hôte **tout entier**, donc aussi aux autres applications situées derrière le proxy externe ; convenez de valeurs plus strictes
  avec son exploitant. Ensuite, `docker compose up -d caddy`.

## Secrets

- `make secrets` génère des valeurs aléatoires robustes dans `./secrets/` — **répertoire `0700`, fichiers
  `0644`**, ignorés par Git. Le bit de lecture pour tous est intentionnel : les conteneurs s’exécutent sans droits root
  (uid 10001) et ne pourraient sinon pas lire les secrets montés par bind mount sous Linux natif
  (`SettingsError … from SecretsSettingsSource`). La protection est assurée par le répertoire `0700`.
- **Régénérez-les avant la production** et définissez `secrets/oidc_client_secret` sur le véritable secret client.
- **Secrets facultatifs** `secrets/hf_token` (reconnaissance des locuteurs) et `secrets/smtp_password`
  (relais SMTP avec authentification) : `make secrets` les crée vides. Compose ne monte `hf_token` que dans les
  workers, `smtp_password` dans les workers et l’API (e-mails d’approbation en mode pilote) ; migrate et
  maintenance ne reçoivent ni l’un ni l’autre. Les valeurs peuvent aussi être définies sous la forme `HF_TOKEN` ou `SMTP_PASSWORD` dans
  `.env` : une valeur non vide y a priorité ; une valeur vide est considérée comme non définie. Avec le jeton
  dans le fichier, définissez aussi `DIARIZATION_ENABLED=true` dans `.env` (l’API ne voit pas le jeton).
  Après la modification d’un fichier, recréez les services qui l’utilisent
  (`docker compose up -d --force-recreate api worker`, GPU : `api worker-gpu`).
  **Lors de la mise à jour** vers cette version, `secrets/smtp_password` doit exister ; sinon, l’API et le
  worker ne démarrent pas : `make secrets` ajoute les fichiers manquants et n’en écrase aucun (il
  n’affiche que les mots de passe qu’il vient de créer ; pour les existants, il indique seulement
  leur fichier), ou `touch secrets/smtp_password && chmod 644 secrets/smtp_password`.
- **MinIO :** `minio_access_key`/`minio_secret_key` sont les identifiants **root** ; seuls `minio` et
  `minio-init` les montent. api, migrate, maintenance et le worker utilisent l’utilisateur de service défini par
  `minio_app_access_key`/`minio_app_secret_key` (dans le conteneur, sous les noms
  `/run/secrets/minio_access_key|minio_secret_key`, que l’application lit). Sa politique `skriptor-app`
  n’autorise que les objets des deux buckets et leur cycle de vie (maintenance définit les règles, voir
  « Conservation et mode pilote ») : pas d’API d’administration, pas d’autres buckets, ni création ni suppression
  de buckets. `minio-init` crée ou met à jour les buckets, l’utilisateur et la politique à chaque `up` ;
  si une étape échoue, api, maintenance et le worker ne démarrent pas
  (`docker compose logs minio-init`). Si MinIO n’est pas joignable ou refuse les
  identifiants root (p. ex. après la régénération de `secrets/minio_secret_key` avec un
  volume de données existant), `minio-init` en indique la raison et abandonne au bout d’environ 2 minutes. Il s’interrompt également
  si l’utilisateur de service est désactivé (il ne le réactive pas) ou dispose de plus de droits que
  `skriptor-app` (politiques ou groupes supplémentaires ; supprimez-les avec `mcx admin policy detach …` ou
  `mcx admin group rm …`). **Lors de la mise à jour** vers cette version, exécutez `make secrets` avant le `up`
  (ajoute `minio_app_access_key`/`minio_app_secret_key` et n’écrase
  rien ; `make up`/`make up-gpu` le font d’eux-mêmes) ; sinon, Compose s’interrompt et les anciens conteneurs
  continuent de tourner avec les identifiants root. Avec des fichiers de surcharge (`-f`, `COMPOSE_FILE`), vérifiez qu’aucun
  d’eux ne rattache de nouveau les secrets root à api, maintenance ou au worker (un `- minio_access_key` dans le
  fichier de surcharge l’emporte silencieusement) ; résultat attendu : `['minio', 'minio-init']` :

  ```bash
  docker compose config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]; print(sorted(n for n, v in s.items() if {x["source"] for x in v.get("secrets", [])} & {"minio_access_key", "minio_secret_key"}))'
  ```
- **Utiliser MinIO directement** (`mcx`, avec les identifiants root de `minio-init`, sans qu’ils apparaissent dans la
  liste des processus) :

  ```bash
  mcx() { docker compose run --rm --no-deps -T --entrypoint /bin/sh minio-init -c \
    'printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" \
       | mc alias set local http://minio:9000 >/dev/null && mc "$@"' mc "$@"; }
  mcx admin user info local "$(cat secrets/minio_app_access_key)"   # PolicyName: skriptor-app
  mcx ilm rule ls local/uploads
  ```
- **Rotation de l’utilisateur de service** (uniquement le secret ; une nouvelle clé d’accès laisserait l’ancien utilisateur
  actif) : `rm secrets/minio_app_secret_key && make secrets`, puis
  `docker compose run --rm minio-init` (définit le nouveau secret), et recréez api, maintenance et
  le worker : `docker compose up -d --no-deps --force-recreate api maintenance worker`, sur l’hôte
  GPU `docker compose up -d --no-deps --force-recreate api maintenance worker-gpu` (un
  service nommé explicitement démarre même en dehors des profils actifs, si bien que `worker` y démarrerait le worker CPU) ;
  avec le profil `backup`, également `pg-backup`, qui lit le bucket avec le même utilisateur.
  Entre-temps, les accès au stockage échouent brièvement.
- **Utilisateur de service compromis :** désactivez-le, générez de nouvelles clés, supprimez l’ancien utilisateur. `minio-init` ne
  réactive pas l’ancien utilisateur et crée le nouveau :

  ```bash
  old="$(cat secrets/minio_app_access_key)"
  mcx admin user disable local "$old"
  rm secrets/minio_app_access_key secrets/minio_app_secret_key && make secrets
  docker compose run --rm minio-init
  docker compose up -d --no-deps --force-recreate api maintenance worker   # hôte GPU : worker-gpu ; profil backup : + pg-backup
  mcx admin user remove local "$old"
  ```
- **Fail-fast en production :** Avec `ENVIRONMENT=prod`, api, migrate et le worker refusent de démarrer si
  `app_secret_key` compte moins de 32 caractères, si `postgres_password`/`redis_password`/les clés MinIO sont vides
  ou des valeurs factices, si `COOKIE_SECURE=false` est défini ou si, avec `OIDC_ENABLED=true`, le
  secret client public de développement se trouve encore dans `secrets/oidc_client_secret`. Le message n’indique que des
  noms de champs, jamais de valeurs. **Attention :** ne régénérez **pas** la clé `app_secret_key` d’une
  instance existante — des clés distinctes pour TOTP (les secrets 2FA stockés deviendraient
  illisibles, les comptes avec 2FA ne pourraient plus se connecter) et pour les signatures CSRF en sont dérivées via HKDF.
  Rotation de tous les secrets, pour cette clé uniquement en cas d’urgence :
  [RUNBOOKS.md](RUNBOOKS.md#rotation-des-secrets).
- Pour une véritable gestion des secrets (Vault, secrets Docker Swarm/K8s), faites pointer les entrées `secrets:` de
  `docker-compose.yml` vers des sources externes.

## Rôle de base de données restreint pour api, service de maintenance et worker (facultatif)

Par défaut, api, `maintenance`, le worker et `migrate` se connectent en tant que `POSTGRES_USER`. L’image
Postgres crée ce compte comme **superutilisateur**, propriétaire de toutes les tables. Si
`POSTGRES_APP_USER` est défini dans `.env`, api, `maintenance` et le worker (y compris
`docker compose exec api python -m app.manage …` et les commandes `make` pour la conservation et le
journal des effacements) se connectent à la place avec un rôle distinct qui ne peut que lire et écrire des lignes (`SELECT`,
`INSERT`, `UPDATE`, `DELETE`) : pas de DDL, pas de `TRUNCATE`, pas de droits de superutilisateur tels que
`COPY … TO PROGRAM` ou la lecture de fichiers du serveur, `alembic_version` en lecture seule. Les exécutions de suppression,
la pseudonymisation et le journal des effacements n’ont besoin de rien de plus. Le mot de passe du propriétaire ne se trouve alors plus dans
ces conteneurs. `migrate` et `pg-backup` restent propriétaires : après chaque `alembic upgrade`,
`migrate` crée le rôle ou réinitialise son mot de passe et ses droits, dans la même transaction que les
migrations (`app/db_roles.py`). Cela vaut aussi pour les volumes existants, car les scripts d’initialisation de l’image
ne s’exécutent que lorsque le répertoire de données est vide.

```bash
make secrets                                  # ne crée que le fichier manquant secrets/postgres_app_password
echo 'POSTGRES_APP_USER=skriptor_app' >> .env
docker compose up -d                          # migrate crée le rôle, les services se reconnectent
docker compose exec postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB> \
  -c '\du skriptor_app' -c '\dp audit_events'  # skriptor_app=arwd, aucun attribut
```

- **Prérequis :** Le nom du rôle se compose de lettres minuscules, de chiffres et de `_`, ne commence pas
  par `pg_` et diffère de `POSTGRES_USER`. Le mot de passe compte au moins 16 caractères
  (`make secrets` : 64 caractères hexadécimaux). Un rôle existant portant ce nom ne doit ni être
  superutilisateur ni avoir d’autres attributs ou appartenances à des rôles. Sinon, `migrate` s’interrompt
  (les migrations sont annulées), et api, `maintenance` et le worker ne démarrent pas.
- **Rotation du mot de passe :** remplacez `secrets/postgres_app_password`, puis
  `docker compose run --rm migrate` et
  `docker compose up -d --force-recreate api maintenance worker` (GPU : `worker-gpu`).
- **Retour au propriétaire :** supprimez `POSTGRES_APP_USER` de `.env` et exécutez `docker compose up -d`. Le rôle
  peut rester ; supprimez-le en tant que propriétaire avec `DROP OWNED BY skriptor_app; DROP ROLE skriptor_app;`.
- **Restauration :** `pg_dump` ne contient aucun rôle. Sur un cluster neuf, le rôle est absent, et
  `pg_restore --exit-on-error` s’interromprait à `GRANT … TO skriptor_app` ; un dump antérieur au
  basculement ne contient aucun droit pour ce rôle. C’est pourquoi, à l’étape 3 de « Restauration » (section
  « Sauvegardes »), passez aussi `--no-privileges` à `pg_restore` ; le
  `docker compose run --rm migrate` qui suit recrée le rôle et les droits.
- **Limites :** Le rôle lit et modifie toujours toutes les lignes de l’application, c.-à-d. les comptes (y compris
  `app_role`), les tâches et le journal d’audit (`audit_events`, y compris `UPDATE`/`DELETE`). Il empêche
  l’abus des droits de superutilisateur et les modifications de schéma depuis une api compromise, un
  service de maintenance ou un worker compromis, mais pas la manipulation des données de l’application.

## Épinglage des images

Les images tierces sont épinglées sous la forme **tag + digest d’index multi-architecture** (`name:tag@sha256:…`), dans
`docker-compose.yml` et dans les lignes `FROM` de `backend/Dockerfile`, `frontend/Dockerfile`,
`backup/Dockerfile`, `minio/Dockerfile` et `keycloak/Dockerfile`, ainsi que le frontend BuildKit dans
la ligne `# syntax=` de `backend/Dockerfile`.
Docker télécharge les images par digest (même épinglage pour amd64 et arm64) ; le tag indique la version.
Dependabot met à jour le tag et le digest ensemble et propose aussi un nouveau digest lorsqu’un
tag a été reconstruit avec des mises à jour de sécurité de l’image de base. Restent manuels : les versions majeures, les versions mineures de Python,
Prometheus hors de la branche LTS, le frontend BuildKit `docker/dockerfile` (Dependabot ne lit pas
la ligne `# syntax=`) et le démon BuildKit avec lequel la CI construit les images
(`driver-opts: image=moby/buildkit:…` dans `.github/workflows/ci.yml` ; le digest d’une version publiée
depuis au moins 7 jours, via `docker buildx imagetools inspect moby/buildkit:vX.Y.Z`). La CI
(`scripts/check-image-pins.py`) rejette les images tierces sans digest : les images Compose qu’aucun
service Compose ne construit lui-même, la ligne `# syntax=` et toute image qu’un Dockerfile nomme
(`FROM`, `COPY --from`, `RUN --mount=…,from=…`). Seul un nom déclaré par un
`FROM … AS` précédent compte comme étape de build ; un nom nu comme `redis` désigne une image.

Les images construites localement (`skriptor/api`, `skriptor/worker-cpu`, `skriptor/worker-gpu`,
`skriptor/frontend`, `skriptor/backup`, `skriptor/minio`) sont toujours construites par Compose à partir du code source,
jamais téléchargées
(`pull_policy: build`). Le nom `skriptor/…` pointe vers Docker Hub, et l’espace de noms `skriptor`
de Docker Hub n’appartient pas à ce projet : sans ce paramètre, `docker compose pull` (et `up`,
tant que l’image manque localement) téléchargerait une image tierce portant ce nom et la démarrerait avec les secrets.
Conséquences :

- `docker compose pull` signale ces services comme `Skipped` et ne télécharge que les images tierces.
- Chaque `docker compose up` et `docker compose run` les reconstruit, comme `--build` (que `make up`
  définit de toute façon). À partir du cache de build, cela prend quelques secondes ; après `docker builder prune`, le
  worker GPU reconstruit aussi CTranslate2. `--no-build` démarre avec les images existantes, sans construire
  (c’est ainsi que le retour arrière décrit sous « Mises à jour et retour arrière » démarre les images de l’ancien tag).
- `--pull always` sur `up` ou `run` sans `--build` prend le pas sur `pull_policy` et télécharge malgré tout les
  images `skriptor/*` depuis Docker Hub : ne l’utilisez pas.
- Le Keycloak intégré (`keycloak/Dockerfile`) n’a pas de nom d’image ; Compose ne le télécharge donc jamais
  non plus. Il n’a délibérément pas de `pull_policy: build` : un `up` sans `--build` conserve son
  image construite ; après une montée de version de Keycloak (migration de schéma irréversible), la nouvelle version ne démarre
  qu’avec `--build` (voir ci-dessous).

Renouvellement à la main (toujours modifier le tag et le digest ensemble, garder identiques les trois épinglages `postgres`) :

```bash
docker buildx imagetools inspect postgres:17.12-alpine          # linux/amd64 et linux/arm64 ?
docker buildx imagetools inspect postgres:17.12-alpine --format '{{.Manifest.Digest}}'
```

Les images téléchargées par digest apparaissent dans `docker images` sans tag (`<none>`) : n’exécutez pas
`docker image prune` entre `docker compose pull` et `up`.

Les versions de Caddy antérieures à 2.11.6 ne connaissent pas les options `timeouts` des Caddyfiles : un retour arrière de Caddy vers
une version plus ancienne nécessite aussi les Caddyfiles de cette version.

Les mises à jour mineures et correctives de Postgres et Redis s’effectuent sur place, sans dump ni restauration. **Keycloak**
migre de manière irréversible son schéma de base de données et les données des realms au premier démarrage d’une nouvelle version,
même pour les versions correctives (26.8.2 : nouveau client scope `kc-admin-api` dans chaque realm,
sans lequel l’API REST d’administration refuse un jeton ; `kcadm.sh` via `admin-cli`, comme dans ce guide,
le reçoit automatiquement ; vos propres clients pour l’API d’administration en ont besoin). Sauvegardez d’abord :

```bash
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > kc-$(date +%F).dump
```

La version figure dans la ligne `FROM` de `keycloak/Dockerfile` ; après la montée de version,
`docker compose up -d --build keycloak` (un `up` sans `--build` conserve l’image construite).

Rétablir uniquement l’ancienne image ne suffit **pas** : l’ancienne version semble démarrer sans problème sur le schéma
migré, mais la connexion se termine par une erreur HTTP 500. Le retour arrière ne passe que par le dump (les modifications
effectuées depuis la mise à niveau sont perdues) :

```bash
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < kc-<datum>.dump
# rétablir l’ancienne ligne FROM dans keycloak/Dockerfile, puis :
docker compose up -d --build keycloak
```

Ouvrez ensuite la page de connexion ; `docker compose logs keycloak` ne doit pas contenir
`Possibly incorrect state of migration`.

### Mises à jour de sécurité lors de la reconstruction

`backend/Dockerfile` (api, worker CPU), `frontend/Dockerfile`, `backup/Dockerfile` et
`minio/Dockerfile` (`minio`, `minio-init`) appliquent, pendant le build, les mises à jour de sécurité Debian ou
Alpine qui manquent encore dans l’image de base épinglée
(`apt-get upgrade`, `apk upgrade`). Docker place cette couche dans le cache de build : chaque
`docker compose up`, `run` ou `build` ultérieur (y compris `make up`) la reprend de là tant que
l’image de base et l’argument de build ne changent pas, et n’apporte **aucun** paquet plus récent. La CI reconstruit la
couche à chaque exécution (argument de build `OS_UPGRADE_CACHE_BUST` = identifiant de l’exécution) et analyse les images
avec Trivy.

Pour récupérer des mises à jour récentes : définissez `OS_UPGRADE_CACHE_BUST` dans `.env` sur une nouvelle valeur (p. ex.
la date, `OS_UPGRADE_CACHE_BUST=2026-12-04`), puis procédez comme pour toute mise à jour (drainez d’abord le worker,
« Mises à jour et redémarrages sans perte de tâches (Drain) ») :

```bash
docker compose up -d --build
```

- **La valeur reste dans `.env`.** Compose reconstruit les images construites localement à chaque `up` et `run`
  (`pull_policy: build`) ; sans la valeur (par défaut `0`), il reprendrait l’ancienne couche dans le
  cache. Un `docker compose build --build-arg OS_UPGRADE_CACHE_BUST=…` ponctuel ne vaut donc que
  jusqu’au prochain `up`.
- La couche de mise à niveau et tout ce qui la suit sont reconstruits (dans l’image api, également les
  dépendances Python ; dans le worker CPU, torch et la pile ML) ; le reste provient du cache.
- Les nouvelles images remplacent celles du `IMAGE_TAG` actuel ; la révision des sources est la même. Si vous
  voulez conserver les précédentes pour un retour arrière, définissez en même temps un nouvel `IMAGE_TAG`
  (« Mises à jour et retour arrière »).
- Alternative : `docker compose build --no-cache`, puis `docker compose up -d`. Cela reconstruit toutes les images
  actives sans le cache, et elles restent ensuite dans le cache, mais cela prend plus de temps (avec le worker GPU, également
  CTranslate2).
- Le worker GPU (`backend/Dockerfile.gpu`) n’a pas de couche de mise à niveau ; son image de base (NGC)
  est montée de version à la main (docs/fr/GPU.md), et seul `--no-cache` renouvelle ses couches apt. Le
  Keycloak intégré n’a pas de gestionnaire de paquets ; Keycloak publie des reconstructions intégrant les
  mises à jour de base sous le tag `X.Y.Z-N`, que Dependabot propose. Les autres images tierces s’exécutent
  sans modification ; leurs mises à jour arrivent sous forme de nouveaux tags ou digests via Dependabot (Postgres, Redis,
  Caddy, Prometheus). Le serveur et le client MinIO sont fournis sous forme de paquets Alpine avec la couche de mise à niveau
  de `minio/Dockerfile` ; un nouveau build Alpine de MinIO atteint donc l’hôte avec un nouveau
  `OS_UPGRADE_CACHE_BUST`.

## Mises à jour et retour arrière

Les images construites localement `skriptor/api` (également utilisée pour `migrate` et `maintenance`),
`skriptor/worker-cpu`, `skriptor/worker-gpu`, `skriptor/frontend`, `skriptor/backup` et
`skriptor/minio` (également utilisée pour `minio-init`) partagent
le tag `IMAGE_TAG` ; sans entrée dans `.env`, il s’agit de la version publiée indiquée dans
`docker-compose.yml`. En revanche, Compose construit le Keycloak intégré (`keycloak/Dockerfile`)
sans `IMAGE_TAG`, sous le nom `skriptor-keycloak` ; un retour arrière le reconstruit à partir de l’ancienne version si
Keycloak a changé (étape 4). Si une mise à jour est construite sous un
**nouveau** tag, les images de la version précédente restent en place, et un retour arrière se contente de rebasculer
sur l’ancien tag, sans reconstruction (important pour l’image GPU). Le nom du tag ne modifie pas le cache de build :
seul ce qui a changé dans la révision des sources ou dans `OS_UPGRADE_CACHE_BUST` (« Mises à jour de sécurité lors de la reconstruction »)
est reconstruit. Un `up` sans `--no-build` après un retour arrière avec une valeur plus récente
reconstruit donc les images api, worker CPU, frontend, backup et MinIO de l’ancien tag (pas celle du worker GPU).

- **Schéma des tags :** pour une version publiée, le numéro de version (supprimez la ligne `IMAGE_TAG` dans `.env`) ; pour les
  versions intermédiaires, le numéro de version suivi du commit, p. ex. `0.2.0-1a2b3c4` (`git rev-parse --short HEAD`). Sans
  tag propre, une version intermédiaire écrase les images de la version publiée sur laquelle elle repose.
- **`IMAGE_TAG` doit figurer dans `.env`**, pas seulement dans le shell : chaque appel ultérieur
  (`docker compose up`, `run --rm migrate`, `make migrate`) doit résoudre le même tag ; sinon,
  il construit et démarre les images sous le tag par défaut (`pull_policy: build`, « Épinglage des images ») et
  écrase au passage celles de la version publiée. À l’inverse, un `IMAGE_TAG` exporté dans le
  shell a priorité sur `.env` (`unset IMAGE_TAG`). Une ligne `image:` pour ces services
  dans un `docker-compose.override.yml` prend également le pas sur `IMAGE_TAG`.
  `docker compose config --images` affiche les images que Compose utilise réellement.
- **Entre `git pull` et le nouvel `IMAGE_TAG`**, aucun `docker compose up` ou `run` sans
  `--no-build` : Compose reconstruit à chaque appel les images construites localement et construirait la nouvelle version sous
  l’ancien tag, c.-à-d. écraserait les images destinées à un retour arrière.
- Dans les versions sans `IMAGE_TAG` (jusqu’à 0.2.0 incluse), le tag est codé en dur dans
  `docker-compose.yml`. Un retour arrière vers ces versions fonctionne de la même manière ; `IMAGE_TAG` n’y a simplement aucun effet.

Mise à jour (notez les valeurs marquées `->` en vue d’un retour arrière) :

```bash
git rev-parse --short HEAD                                    # -> OLD_REF
docker compose ps -a --format '{{.Image}}' | grep '^skriptor/' | sort -u   # -> OLD_TAG (après ':')
docker compose run --rm migrate alembic current               # -> OLD_REV (uniquement l’ID, p. ex. 0002)
# dumps des deux bases de données ; non chiffrés, avec des données à caractère personnel, d’où 0700 et
# hors de ./backups (dont les jeux chiffrés peuvent être copiés hors site) :
install -d -m 700 backups-pre-update
D=backups-pre-update/$(date +%Y%m%d-%H%M%S); echo "$D"        # -> DUMP
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -F c' \
  > "$D-app.dump"
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c \
  > "$D-kc.dump"                                              # uniquement avec le profil keycloak
ls -l "$D"-*.dump                                             # aucun fichier de 0 octet
git checkout main && git pull                                 # version publiée : ensuite git checkout v<Version>
# .env: IMAGE_TAG=<new tag> (version publiée : supprimer la ligne). Le tag ne doit pas encore exister :
for i in $(docker compose config --images | grep '^skriptor/' | sort -u); do
  docker image inspect "$i" >/dev/null 2>&1 && echo "ALREADY EXISTS: $i"
done
# drainer le worker ; sinon, l’API reste arrêtée jusqu’à la fin de la tâche en cours
# (« Mises à jour et redémarrages sans perte de tâches (Drain) », étapes 1 et 2)
docker compose up -d --build
docker compose restart caddy                                  # charger les Caddyfiles de la nouvelle version
docker image ls 'skriptor/*'                                  # ancien et nouveau tag côte à côte
```

Lorsque le profil `keycloak` est actif, effectuez le dump Keycloak avant **chaque** mise à jour : seule la nouvelle
version montre si l’image Keycloak change, et `up` démarre immédiatement la nouvelle version, qui
migre au passage son schéma de manière irréversible (« Épinglage des images »). Contrairement aux jeux de sauvegarde du profil
`backup`, les dumps ne sont pas chiffrés : un retour arrière doit pouvoir fonctionner sans la clé privée age, qui
n’est pas stockée sur le serveur. C’est pourquoi ils se trouvent dans `backups-pre-update/` (ignoré par Git), en dehors de
`./backups`, dont la rotation ne les couvre pas et qui peut être copié hors site
tel quel. L’horodatage dans le nom empêche qu’une deuxième mise à jour le même jour n’écrase le dump.
Caddy ne lit les Caddyfiles (montage bind) qu’au
démarrage, et Compose ne le redémarre pas si seuls `api` ou `frontend` changent ; d’où
le redémarrage.

Retour arrière sans reconstruction :

```bash
OLD_REF=<…> OLD_TAG=<…> OLD_REV=<…> DUMP=<…>                 # les valeurs notées
# 1. Vérifier avant que quoi que ce soit ne soit arrêté :
git status --porcelain --untracked-files=no                   # doit être vide, voir ci-dessous
for i in $(docker compose config --images | grep '^skriptor/' | cut -d: -f1 | sort -u); do
  docker image inspect "$i:$OLD_TAG" >/dev/null || echo "MISSING: $i:$OLD_TAG"   # dans ce cas, abandonner
done
git diff "$OLD_REF" -- docker-compose.yml keycloak/Dockerfile \
  | grep '^[-+].*keycloak/keycloak:'                          # correspondance : étapes 3 et 4
ls -l "$DUMP"-*.dump                                          # pour l’étape 3 et la procédure de secours (voir ci-dessous)
# 2. Uniquement si `alembic current` n’affiche pas OLD_REV : rétrograder avec la NOUVELLE image
#    (drainer d’abord les tâches en cours, voir « Drain »)
docker compose run --rm migrate alembic current
docker compose stop api maintenance worker worker-gpu
docker compose run --rm migrate alembic downgrade "$OLD_REV"
# 3. Uniquement avec le profil keycloak et une correspondance à l’étape 1 : restaurer le dump Keycloak d’avant la mise à jour
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error \
  < "$DUMP-kc.dump"
# 4. Revenir à l’ancienne version (checkout), rebasculer le tag, démarrer sans construire les images de l’application
git checkout "$OLD_REF"
# .env: IMAGE_TAG=<OLD_TAG> (versions jusqu’à 0.2.0 : sans effet, tag codé en dur dans docker-compose.yml)
docker compose build keycloak                     # uniquement avec le profil keycloak et une correspondance à l’étape 1
docker compose up -d --no-build
docker compose restart caddy
```

`--no-build` empêche Compose de reconstruire, sous l’ancien tag, les images construites localement à partir de la révision des sources qui vient d’être extraite ;
sans cette option, Compose les reconstruit (versions avec
`pull_policy: build`, « Épinglage des images ») ou, si une image manque, tente d’abord de la télécharger depuis
le registre (versions plus anciennes comme 0.2.0). Avec l’option, `up` s’interrompt si une image manque (Compose v5 :
`No such image`) ; les versions plus anciennes de Compose peuvent d’abord tenter un téléchargement. C’est pourquoi l’étape 1 détecte
les images manquantes avant que quoi que ce soit ne soit arrêté. Le fichier Compose et les Caddyfiles proviennent du
répertoire de travail et font donc partie du retour arrière. Sans Git sur le serveur (version copiée),
conservez les fichiers de l’ancienne version et recopiez-les ; `.env`, `secrets/`, `backups/` et
`backups-pre-update/` restent tels quels.

- Les **modifications locales** apportées aux fichiers versionnés (p. ex. `caddy/Caddyfile`, « TLS / domaines ») sont affichées par
  `git status` à l’étape 1. Mettez-les de côté avec `git stash` avant l’étape 2 et récupérez-les avec
  `git stash pop` après l’étape 4 (résolvez les conflits à la main). Sinon, `git checkout` s’interrompt à l’étape 4,
  à un moment où l’API et le worker sont déjà arrêtés et où la base de données a été rétrogradée.
- **Sans Git, un répertoire par version :** décompressez la nouvelle version à côté de l’ancienne
  et, avant le premier `make secrets` ou `up`, copiez-y vos propres fichiers ignorés par Git : `.env`
  (avec le nouvel `IMAGE_TAG`), `docker-compose.override.yml`, `secrets/`, le fichier de realm
  désigné par `KEYCLOAK_REALM_FILE` (`keycloak/*.local.json`), vos logos `frontend/public/brand-*` et
  `custom-*` (sinon l’image du frontend est construite sans eux), votre ensemble `deploy-*/` et, si
  vous les y conservez, `backups/`, `backups-pre-update/` et `backups-keycloak/`. Reportez vos
  modifications des fichiers versionnés (p. ex. `caddy/Caddyfile`, « TLS / domaines ») dans les
  nouveaux fichiers, qui peuvent eux aussi avoir changé ; votre propre Caddyfile, si `CADDYFILE` en
  désigne un, va dans le nouveau `caddy/`. `docker-compose.yml` fixe le nom de projet `skriptor` :
  le nouveau répertoire exploite donc la même pile avec les mêmes volumes, et l’ancien reste le
  chemin de retour. Décompressée depuis un `git archive`, la version indique aussi son commit dans
  l’administration (« Version et vérification des mises à jour »).
- **Migrations :** Sans l’étape 2, `migrate` s’interrompt avec l’ancienne image (révision inconnue),
  et l’API et le worker ne démarrent pas ; exemple 0002 sous « Santé / exploitation ». Si la rétrogradation
  échoue, restaurez plutôt le dump de l’application d’avant la mise à jour dans une base de données vide et poursuivez avec
  l’étape 3 (les données postérieures à la mise à jour sont perdues) :

  ```bash
  docker compose stop api maintenance worker worker-gpu
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE $POSTGRES_DB WITH (FORCE)" \
    -c "CREATE DATABASE $POSTGRES_DB OWNER $POSTGRES_USER"'
  docker compose exec -T postgres \
    sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$DUMP-app.dump"
  ```

  Le dump ramène aussi les comptes et les tâches supprimés depuis la mise à jour. À partir de
  cette version, le journal des effacements les connaît (fichier dans le volume `erasurejournal`) : après l’étape 4,
  `docker compose stop maintenance`, `make erasure-replay DRY_RUN=1`, `make erasure-replay`, puis
  de nouveau `docker compose up -d --no-build` (« Sauvegardes », « Restauration », étapes 8 et 9). Avec une
  version cible plus ancienne, sans journal des effacements, supprimez de nouveau ces comptes et ces tâches à la main.

- **Keycloak :** Un retour arrière de l’image n’annule pas la migration de schéma de Keycloak ; l’ancienne
  version répond aux connexions par une erreur HTTP 500 sur le schéma migré. Exécutez donc l’étape 3 avec
  le dump `$DUMP-kc.dump` du bloc de mise à jour dès que le `git diff` de l’étape 1 montre une ligne
  Keycloak modifiée. La comparaison s’effectue par rapport au répertoire de travail et est vide après
  `git checkout "$OLD_REF"` ; elle doit donc avoir lieu avant l’étape 4. Les modifications effectuées dans Keycloak depuis la mise à jour
  (comptes, mots de passe, rôles) sont alors perdues.
- **Ensuite**, le dépôt se trouve sur une HEAD détachée (`detached HEAD`), sur laquelle `git pull`
  échoue. La prochaine mise à jour commence donc par `git checkout main` (inclus dans le bloc de mise à jour)
  ou par le tag cible.
- **Navigateur :** La tâche ponctuelle `frontend` remplace les fichiers de la SPA ; rechargez les onglets ouverts après une mise à jour ou un
  retour arrière.
- **Nettoyage :** Ne supprimez les tags plus anciens qu’une fois la nouvelle version validée, et conservez au moins la
  version immédiatement précédente, p. ex. `docker image rm skriptor/worker-gpu:<tag>`. Les dumps de
  `backups-pre-update/` contiennent des données à caractère personnel, y compris celles de comptes supprimés : ne les conservez pas
  plus longtemps que les images de la version dont ils proviennent ([PRIVACY.md](PRIVACY.md),
  copies résiduelles). Vérifiez l’espace avec `docker system df` : les tags partagent des
  couches communes ; à partir de la première couche modifiée, une image existe en double. `docker image prune -a` et
  `docker system prune -a` suppriment toutes les images sans conteneur, c.-à-d. aussi les images destinées au retour arrière.

### Version et vérification des mises à jour

La carte **« Système »** de l’administration indique aux admins la version en cours d’exécution,
la révision (les sept premiers caractères du commit, le SHA complet en info-bulle) et un lien vers
la page des versions sur GitHub (`GET /api/admin/system`, réservé aux admins). Sans session
d’admin, on n’apprend rien de la version : ni le pied de page ni `/api/branding` ne l’indiquent.

La révision provient de `backend/app/REVISION`. `git archive` et les archives de sources de GitHub
écrivent le SHA du commit dans ce fichier (`export-subst` dans `.gitattributes`) ; une
installation à partir d’une telle archive (un répertoire par version, voir ci-dessus) connaît
ainsi son commit sans répertoire `.git` dans l’image. Un clone Git conserve l’espace réservé
`$Format:%H$`, et la carte affiche « inconnue (pas d’archive de version) ». Une archive d’un tag
de version (à partir de la première version qui a cette carte ; les tags plus anciens n’ont pas
de `REVISION`) :

```bash
V=X.Y.Z   # le tag de version sans « v »
git archive --format=tar.gz --prefix="skriptor-$V/" -o "skriptor-$V.tar.gz" "v$V"
```

La carte n’indique si une version plus récente existe qu’avec `UPDATE_CHECK=true` dans le `.env`
(par défaut `false`) :

- **Quand :** uniquement lorsqu’un admin ouvre l’administration, jamais en arrière-plan : tant que
  personne ne l’ouvre, aucune requête ne quitte le serveur. L’API conserve le résultat 24 heures
  dans son processus, une heure après un échec ; un redémarrage l’oublie.
- **Quoi :** une requête HTTPS vers `https://api.github.com/repos/<UPDATE_CHECK_REPO>/tags`
  (délai de 5 s, pas de redirection, 1 Mio au plus), avec le User-Agent `Skriptor-update-check` et
  sans identifiants, cookies, données d’utilisateurs, version ni nom d’hôte. GitHub voit l’adresse
  IP du serveur ([PRIVACY.md](PRIVACY.md), « Connexions sortantes »).
- **Évaluation :** seuls comptent les tags de la forme `v1.2.3` ou `1.2.3` (pas de préversions) ;
  le plus élevé est comparé à la version en cours. La carte renvoie vers la page de ce tag ; les
  liens sont construits à partir de `UPDATE_CHECK_REPO` et du tag, jamais repris de la réponse.
- **Échecs** (pas d’accès à Internet, limite de GitHub de 60 requêtes anonymes par heure et par
  adresse IP, réponse inattendue) : la carte affiche « Échec de la vérification » et le lien vers
  les versions ; l’API journalise `update_check_failed` avec le motif, sans la réponse.
- **`UPDATE_CHECK_REPO`** (par défaut `nilsmodel/skriptor`) : un autre dépôt sous la forme
  `owner/name`, p. ex. votre propre fork ; il détermine aussi le lien vers les versions. Toute
  autre valeur arrête l’API au démarrage. Seul le service `api` reçoit les deux variables.

Sans vérification, la carte affiche le lien vers les versions et indique que la vérification est
désactivée ; le navigateur ne contacte GitHub que lorsqu’un admin suit un lien.

### torch dans le worker CPU

Le worker CPU installe torch, torchaudio et torchcodec depuis l’index CPU de PyTorch, dans les
versions indiquées par `TORCH_SPEC` (actuellement torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0). La valeur
apparaît deux fois : comme valeur par défaut dans `backend/Dockerfile` (la CI construit et analyse avec elle) et comme
argument de build du service `worker` dans `docker-compose.yml` ; un test veille à ce que les deux restent identiques. whisperx
est ajouté avec `--no-deps`, car il épingle encore lui-même torch 2.8 ; pip résout le reste de `[worker]`
par rapport à ce torch, et un `pip check` fait échouer le build si certains éléments ne sont pas
compatibles entre eux. Dependabot ne voit pas `TORCH_SPEC` : montez la version de torch à la main (aux deux endroits ; la
version de torchcodec doit correspondre à celle de torch), construisez le worker et exécutez une tâche avec alignement.
Le worker GPU utilise le torch de son image NGC et n’est pas concerné
(docs/fr/GPU.md).

## Personnalisation de la marque et i18n

La marque, l’organisation, les logos et les couleurs d’accent sont configurables au moyen des
variables d’environnement `BRAND_*` et sont fournis à la SPA via `/api/branding` — aucune
reconstruction du backend n’est nécessaire. Les fichiers de logo se trouvent dans `frontend/public/`
(après une modification : `docker compose build frontend`). L’interface web existe en allemand, en
anglais et en français. `DEFAULT_LOCALE` (`de`|`en`|`fr`) définit la langue des visiteurs qui n’en
ont choisi aucune et dont la langue du navigateur n’est pas proposée par l’interface ; sans cette
variable, c’est l’allemand. La casse et la région sont ignorées (`EN`, `en-US` et `en_GB`
équivalent à `en`). Pour toute autre langue, c’est également l’allemand : l’API consigne alors
l’avertissement `default_locale_unsupported` au démarrage et démarre normalement.

**Couleurs d’accent et contraste :** `BRAND_PRIMARY` (thème clair) et `BRAND_PRIMARY_DARK` (thème
sombre) servent de couleur de fond aux boutons principaux, dont le texte est blanc (`#fff`) dans le
thème clair et presque noir (`#0d0f13`) dans le thème sombre. Pour que ce texte reste lisible
(WCAG 1.4.3, 4,5:1), `BRAND_PRIMARY` doit offrir au moins **un contraste de 4,5:1 par rapport à
`#fff`** et `BRAND_PRIMARY_DARK` au moins **4,5:1 par rapport à `#0d0f13`**. Les liens utilisent les
mêmes couleurs sur la page et sur les cartes ; prévoyez donc une certaine marge : les couleurs par
défaut `#2563eb` et `#5b7cfa` atteignent 5,17:1 et 5,21:1.

**Informations sur la protection des données et mentions légales** (décision D15) : la page de
connexion, la page d’attente du mode pilote et le pied de page placent un lien vers les
informations sur la protection des données et les mentions légales de l’exploitant (nouvel onglet).
Les administrateurs définissent les deux liens sous **Administration → « Liens juridiques »** (ou
avec `PUT /api/admin/settings`, voir « Conservation et mode pilote ») ; ils sont enregistrés dans la
table `runtime_settings` et s’appliquent immédiatement, y compris dans le pied de page de leur
propre page, sans redémarrage. Sont autorisés les URL absolues `http(s)` avec un hôte et les chemins
sur cet hôte qui commencent par un seul `/` (`/datenschutz.html`), 2048 caractères au maximum et
sans espaces ; vide = pas de lien. L’API vérifie à nouveau chaque valeur lors de l’enregistrement
(sinon `422`), et chaque modification figure dans le journal d’audit (`legal_links_changed` avec
l’ancienne et la nouvelle valeur de chaque lien modifié). À côté figure toujours le lien « Durées de
conservation » vers la page publique `/retention`, qui présente en toutes lettres les durées
configurées (à partir de `GET /api/privacy/policy`, sans connexion). Skriptor ne rédige lui-même
aucun texte juridique ; ce que ces textes doivent contenir : [PRIVACY.md](PRIVACY.md).

`PRIVACY_URL` et `IMPRINT_URL` dans le `.env` ne sont que des **valeurs initiales** : elles sont
appliquées une seule fois, lors d’une nouvelle installation ou lors de la mise à jour qui introduit
ce paramètre (la migration `0008` copie les valeurs actuelles dans la ligne enregistrée), ainsi
que lorsque la ligne manque (base de données restaurée ou vidée). Ensuite, les modifier dans le
`.env` reste sans effet. Une valeur non autorisée empêche toujours l’API, le worker et la migration
de démarrer.

**`LEGAL_LINKS_LOCKED=true` :** Les valeurs du `.env` s’appliquent toujours (configuration en tant
que code) : la carte les affiche en lecture seule, et les modifications via l’API d’administration
sont refusées avec `409`. Les liens enregistrés restent tels quels et s’appliquent de nouveau dès
que l’interrupteur repasse à `false`. Seul le service `api` lit cet interrupteur.

## Conservation et mode pilote

Les administrateurs modifient les durées de conservation et le mode pilote à l’exécution ; ceux-ci
sont enregistrés dans la table `runtime_settings` (exactement une ligne, qui contient aussi les
liens vers les informations sur la protection des données et les mentions légales, voir
« Personnalisation de la marque et i18n »). Les valeurs du `.env`
(`RETENTION_*`, `PILOT_MODE`, voir `.env.example`) ne sont que des **valeurs initiales** : elles sont
appliquées une seule fois, lors d’une nouvelle installation ou lors de la mise à jour qui crée la
table (migration `0003`). Ensuite, c’est la ligne enregistrée qui s’applique.

Les administrateurs modifient les durées sous **Administration → « Conservation et suppression »**
(ou via l’API d’administration ci-dessous) ; le service `maintenance` les met en application (voir
« Service de maintenance et exécutions de suppression »). La carte affiche le mode effectif, vérifie
les règles pendant la saisie, calcule un **aperçu** (ce qu’une exécution supprimerait maintenant avec
les valeurs du formulaire, même non enregistrées ; rien n’est modifié ce faisant), lance une
exécution (**« Exécuter maintenant »**) et affiche l’historique des exécutions ainsi que l’état des
règles de cycle de vie. Avant que la suppression soit activée, ou qu’une durée soit raccourcie alors
que la suppression est active, elle montre ce que la prochaine exécution supprimerait et demande
confirmation : les durées raccourcies s’appliquent aussi aux données existantes.
Après une mise à jour, elle affiche l’avis « uniquement en mode aperçu » avec le bouton « Activer la
conservation » ; avec `RETENTION_LOCKED=true`, elle est en lecture seule (l’aperçu et « Exécuter
maintenant » fonctionnent toujours). Sur un téléphone, le formulaire et l’historique des exécutions
s’affichent respectivement sur une seule colonne et sous forme de cartes.

**Mode** (`RETENTION_MODE`) : `off` (aucune durée n’est appliquée, rien n’est même compté ; les étapes marquées « toujours »
dans la section « Service de maintenance et exécutions de suppression » s’exécutent malgré tout),
`dry_run` ou `preview` (aperçu : compter seulement ce qui serait supprimé) ou `on` (supprimer). Un
`RETENTION_MODE` vide signifie `dry_run` ; `.env.example` définit `on` pour les nouvelles
installations. Durées en jours, `0` = illimité. Règles que la base de données impose également : les
tâches terminées avec succès sont conservées au moins aussi longtemps que leurs fichiers de
transcription (et indéfiniment tant que les fichiers de transcription sont conservés sans limite), l’adresse
IP/l’agent utilisateur pas plus longtemps que le journal d’audit, les comptes inactifs au plus tôt
après 30 jours. Des valeurs contradictoires dans le
`.env` empêchent l’API, le worker et la migration de démarrer.

**Mise à jour d’une installation existante :** Si la base de données contient déjà des comptes au
moment de la mise à jour, la conservation démarre en mode `dry_run` (un `off` explicite reste `off`)
et avec le marqueur « aperçu en attente ». Tant que ce marqueur est positionné, seul l’aperçu peut
s’exécuter, même si `RETENTION_MODE=on` est défini et que la conservation est figée sur le `.env`
avec `RETENTION_LOCKED=true`. Seul un administrateur le lève, en passant le mode à `on` ou en
activant la conservation. « Rétablir les valeurs du `.env` » n’active jamais la suppression : à
partir d’un mode inférieur, `on` devient alors `dry_run`.

**`RETENTION_LOCKED=true` :** Les valeurs du `.env` s’appliquent toujours (configuration en tant que
code) ; les modifications et les réinitialisations via l’API d’administration sont refusées avec
`409`. L’activation après une mise à jour reste nécessaire et n’est possible que si le `.env`
lui-même définit `RETENTION_MODE=on`.

API d’administration (session d’administrateur, appels de modification avec un jeton CSRF) :

| Appel | Effet |
|---|---|
| `GET /api/admin/settings` | durées configurées, mode effectif, `locked`, `preview_required`, valeurs du `.env`, mode pilote, les liens vers les informations sur la protection des données et les mentions légales (`privacy_url`, `imprint_url`, leurs valeurs du `.env` `privacy_url_env`, `imprint_url_env`, et `legal_links_locked`) |
| `PUT /api/admin/settings` | `{"retention": {…all periods…}, "pilot_mode": true, "privacy_url": "/datenschutz.html", "imprint_url": ""}` ; chaque partie est facultative ; `mode: "on"` met fin à l’aperçu en attente ; un lien est refusé avec `422` s’il n’est pas autorisé et avec `409` tant que `LEGAL_LINKS_LOCKED=true` s’applique |
| `POST /api/admin/settings/retention/activate` | mode `on` et fin de l’aperçu en attente |
| `POST /api/admin/settings/retention/reset` | appliquer les valeurs du `.env` (sans activer la suppression) |
| `POST /api/admin/settings/retention/preview` | `{"retention": {…Fristen…}}` ou `{}` (les durées configurées) : décomptes par étape comme si le mode `on` s’exécutait, et les comptes concernés par l’inactivité (50 au maximum, avec adresse e-mail ; uniquement dans la réponse, jamais dans le journal) ; ne modifie rien |
| `POST /api/admin/settings/retention/run` | « Exécuter maintenant » : `202` ; le service de maintenance lance l’exécution lors de la prochaine interrogation (30 s), dans le mode effectif |
| `GET /api/admin/settings/retention/runs?limit=20` | historique des exécutions (les plus récentes d’abord), exécution demandée, nombre de suppressions de compte en attente |
| `GET /api/admin/settings/retention/lifecycle` | règle de cycle de vie souhaitée par zone et présence ou non de cette règle dans le bucket (`ok`, `missing`, `drift`, `error`), lue dans MinIO au moment de l’appel |

Chaque modification est enregistrée (`retention_policy_changed` avec les anciennes et les nouvelles
valeurs, `pilot_mode_changed`, `legal_links_changed` avec les anciens et les nouveaux liens), de
même que « Exécuter maintenant » (`retention_run_requested`, uniquement le mode). Le fonctionnement du mode pilote est décrit dans la section suivante.

**Ce que voient les utilisateurs :** Tant que la conservation est active (mode `on`), la liste des
tâches affiche « suppression à partir du … » sous la date de création, et la page de la tâche affiche
« Résultats disponibles jusqu’au » et « L’entrée sera supprimée » … « à partir du … » ; la date est une
limite inférieure (la suppression a lieu lors de la première exécution qui suit) et suit les durées
actuelles. Si la conservation a supprimé les résultats, la page de la tâche affiche la date à la
place des téléchargements. La page du compte résume les durées et indique à partir de quand un
compte serait supprimé si personne ne s’y connecte (`GET /api/auth/me` : `inactive_deletion_after`).
Les durées sont fournies publiquement (sans connexion) par `GET /api/privacy/policy` (`active` n’est
vrai qu’en mode `on`) ; la page « Durées de conservation » (`/retention`, accessible par un lien sur
la page de connexion et dans le pied de page) les affiche aussi avant la connexion. Le téléchargement
de résultats supprimés ou d’un fichier absent du stockage (par exemple à cause d’une règle de cycle
de vie) renvoie **`410 Gone`** ; auparavant, on obtenait `404`, une URL de téléchargement qui ne
menait nulle part, ou `500` en mode proxy.

**Retour arrière** vers la version précédente : le plus propre est d’utiliser le dump d’avant la mise
à jour (voir « Restauration »). Sinon, approuvez ou refusez d’abord les comptes en attente et
terminez les suppressions de compte en attente (`make finish-erasures`), puis exécutez, avec la
nouvelle image, `docker compose run --rm migrate alembic downgrade 0001` (la révision de 0.2.0), et ne
démarrez l’ancienne version qu’ensuite. Les points suivants s’appliquent :

- La migration s’interrompt (sans rien modifier) tant qu’un compte est marqué « En cours de
  suppression » : l’ancienne version ne dispose d’aucun moyen de mener la suppression à terme et
  perdrait le marqueur.
- Elle désactive les comptes encore en attente d’approbation ; sans la colonne `approval_status`, ils
  seraient des comptes pleinement utilisables sous l’ancienne version.
- `0002` rechiffre les secrets TOTP avec l’ancienne clé, afin que la 2FA continue de fonctionner dans
  l’ancienne version (avec le même `app_secret_key`).
- Les durées enregistrées, le mode pilote, le journal des exécutions, les horodatages d’activité et
  le journal des effacements dans la base de données sont perdus (`0007` ; le fichier dans le volume
  `erasurejournal` est conservé).
- `0006` est irréversible : les adresses e-mail dans le journal d’audit restent des références, les
  noms d’affichage des comptes SSO restent vides.
- À son prochain démarrage, l’ancien `minio-init` recrée les règles de cycle de vie de 3 et 30
  jours : MinIO supprime alors de nouveau selon l’âge, sans aperçu. L’ancien `docker-compose.yml` ne
  connaît pas le service `maintenance` ; `docker compose up -d --remove-orphans` le supprime.
- L’API et le worker de l’ancienne version utilisent de nouveau les identifiants root de MinIO.
  L’utilisateur de service reste dans MinIO, inutilisé (pour le supprimer :
  `mcx admin user remove local …`, voir « Secrets »).

### Mode pilote : nouveaux comptes SSO seulement après approbation

Pour un fonctionnement en mode pilote avec un fournisseur d’identité ouvert (par exemple avec
auto-inscription) : si le mode pilote est activé, un compte SSO qui se connecte **pour la première
fois** reçoit le statut « En attente d’approbation » (`approval_status = pending`). Il peut se
connecter et voit une page d’attente avec l’adresse d’assistance tirée de `BRAND_SUPPORT_EMAIL` (à
défaut, l’invitation à contacter les administrateurs), « Vérifier le statut » et « Se déconnecter ».
Pour un compte en attente, l’API répond à tout appel effectué avec une session par `403` et
`{"detail": "pending_approval"}` (en-tête `X-Reason: pending-approval`) ; les seules exceptions sont
`GET /api/auth/me` (affiche `approval_status`), `GET /api/auth/csrf` et `POST /api/auth/logout`. Les
appels publics sans session (`/api/branding`, `/api/auth/config`, `/api/privacy/policy`) restent
accessibles. Un compte en attente ne peut donc ni téléverser, ni créer de tâches, ni exporter, ni
supprimer son propre compte ; ce sont les administrateurs qui traitent les demandes d’accès et la
suppression (export et suppression dans la gestion des utilisateurs).

**Ne sont pas concernés** les comptes qui existaient déjà auparavant, les comptes créés pendant que
le mode pilote était désactivé, les comptes locaux (administrateur initial, `create-admin`) et les
comptes SSO ayant un rôle figurant dans `OIDC_ADMIN_ROLES`. Un compte administrateur est toujours
approuvé : si un compte en attente reçoit le rôle d’administrateur auprès du fournisseur d’identité,
il est approuvé lors de sa prochaine connexion (audit `user_approved` avec `via: oidc_admin_role`).
Ainsi, même une installation fonctionnant en SSO uniquement ne s’exclut pas elle-même.

**Activation et désactivation :** sous **Administration → « Mode pilote »** (prend effet
immédiatement, audit `pilot_mode_changed`) ou avec `PUT /api/admin/settings` et
`{"pilot_mode": true}`. `PILOT_MODE` dans le `.env` n’est que la valeur initiale (voir ci-dessus) ;
même avec `RETENTION_LOCKED=true`, l’interrupteur reste modifiable. Lors de la désactivation, les
comptes en attente restent en attente jusqu’à ce qu’un administrateur décide.

**Décider :** La gestion des utilisateurs indique dans son titre combien de comptes sont en attente
et (tant qu’il y en a) propose un filtre « En attente d’approbation » ; l’élément de menu
« Administration » porte le même nombre. Pour chaque compte :

- **Approuver** : Le compte peut utiliser l’application immédiatement, sans se reconnecter. Un compte
  refusé est réactivé à cette occasion ; un compte en attente qu’un administrateur a désactivé reste
  désactivé.
- **Refuser** (après confirmation) : Le compte est désactivé (`approval_status = rejected`), ses
  sessions prennent fin. Il reste enregistré (adresse e-mail, identifiant SSO) afin qu’une nouvelle
  connexion SSO soit rejetée (`/login?error=disabled`) au lieu d’ouvrir une nouvelle demande ; la
  suppression est une étape distincte. Le seul retour possible passe par « Approuver » : l’API refuse
  « Activer » pour les comptes refusés avec `409`. Un compte SSO supprimé, en revanche, est recréé
  lors de la prochaine connexion SSO et, en mode pilote, attend de nouveau une approbation.
- Un compte dont la suppression est en cours ne peut être ni approuvé ni refusé (`409`) ; il reste
  verrouillé jusqu’à ce que la suppression soit terminée.

| Appel (session d’administrateur, appels de modification avec un jeton CSRF) | Effet |
|---|---|
| `GET /api/admin/users?approval=pending` | uniquement les comptes en attente (y compris ceux dont la suppression est en cours) ; sans le paramètre, tous |
| `GET /api/admin/users/pending-count` | `{"pending": n, "pilot_mode": …}` : demandes ouvertes (hors comptes dont la suppression est en cours) |
| `POST /api/admin/users/{id}/approve` | approuver ; audit `user_approved` (`target`, `via: admin`) |
| `POST /api/admin/users/{id}/reject` | refuser (désactiver) ; uniquement pour les comptes en attente, sinon `409` ; audit `user_rejected` |

Les appels répétés ne modifient rien et ne créent aucune entrée d’audit supplémentaire. En ligne de
commande : `make approve EMAIL=…` ou `docker compose exec api python -m app.manage approve --email …`
(audit `user_approved` avec `via: cli`) ; `make create-admin` approuve également un compte qu’il
promeut. `python -m app.manage list-users` signale les comptes en attente et refusés
(`approval-pending`, `approval-rejected`).

**E-mail aux administrateurs :** Si SMTP est configuré (`SMTP_HOST` et `SMTP_FROM`), l’API envoie,
après une nouvelle demande, à chaque administrateur actif disposant d’une adresse confirmée un e-mail
indiquant le nombre de demandes ouvertes et le lien `…/admin?approval=pending`, sans le nom ni
l’adresse de la personne à l’origine de la demande.
Au plus un tel e-mail toutes les 10 minutes (verrou dans Redis) ; les autres demandes arrivées
pendant ce délai sont comprises dans le décompte de l’e-mail suivant et affichées dans la gestion des
utilisateurs. Seul un e-mail effectivement parti fait courir les 10 minutes : si aucun
administrateur n’avait encore d’adresse confirmée, si plus personne n’attendait ou si l’envoi a
échoué, la demande suivante en envoie un. Sans SMTP, aucun e-mail n’est envoyé. Une erreur d’envoi
n’a aucune incidence sur la connexion (journal `approval_notification_failed`, uniquement le type
d’erreur).

**Conservation :** Les comptes en attente sont pris en compte pour la durée applicable aux comptes
inactifs, comme les autres comptes d’utilisateur ; les comptes refusés sont désactivés et ne sont pas
supprimés par celle-ci. Si vous n’avez plus besoin qu’ils fassent office de blocage, supprimez-les
dans la gestion des utilisateurs.

### Uniquement les comptes ayant un rôle donné (`OIDC_REQUIRED_ROLES`)

Indépendamment du mode pilote : `OIDC_REQUIRED_ROLES` (liste séparée par des virgules, vide par
défaut = désactivé) n’admet une connexion SSO que si le jeton d’accès porte l’un de ces rôles, pris
en compte comme pour `OIDC_ADMIN_ROLES` (rôles de realm et rôles du client `OIDC_CLIENT_ID` ; les
rôles du même nom provenant d’autres clients ne comptent pas). Un rôle figurant dans
`OIDC_ADMIN_ROLES` suffit toujours, afin que les administrateurs ne s’excluent pas eux-mêmes. Sans
rôle correspondant, l’API redirige vers `/login?error=role` avant qu’un compte soit créé ou mis à
jour et avant qu’une session existe ; `login_failure` est journalisé avec `reason: role_missing`
(pour un compte connu avec son identifiant, sinon sans compte et sans adresse e-mail). La
vérification a lieu à la connexion et à chaque renouvellement du jeton d’accès (au plus tard à
l’expiration de sa durée de vie, 5 minutes par défaut avec Keycloak) : si le fournisseur d’identité
retire le rôle, la session en cours prend fin au prochain renouvellement ; pour verrouiller le compte
immédiatement, désactivez-le ici. Exemple : `OIDC_REQUIRED_ROLES=skriptor-user`, puis `docker compose up -d api`.
Sans *Full Scope Allowed*, un rôle de realm ne figure dans le jeton que par un mappage de scopes :
accordez d’abord les rôles autres que `skriptor-admin` et `skriptor-user` (« Durcir le Keycloak
intégré », « Rôles dans le jeton »), sinon l’API refuse toute connexion.

## Service de maintenance et exécutions de suppression

Le service `maintenance` (même image que l’API, commande `python -m app.maintenance`, aucun profil,
uniquement sur le réseau `data`) met en application la conservation. Il lance une exécution juste
après son démarrage, puis à chaque intervalle `RETENTION_INTERVAL_SECONDS` (par défaut 3600 s,
c.-à-d. toutes les heures). Si les administrateurs modifient les paramètres, il ajuste les règles de
cycle de vie des buckets lors de la prochaine interrogation (toutes les 30 s ; si une exécution est en
cours, juste après celle-ci), sans attendre l’exécution suivante. Une exécution détient un verrou
consultatif Postgres (advisory lock) : si une exécution est déjà en cours (par exemple via la CLI), la
seconde est ignorée et rattrapée lors de la prochaine interrogation. Au bout de 10 minutes ou lors
d’un `docker compose stop`, une exécution termine l’entrée en cours et s’arrête ; l’exécution
suivante reprend à partir de là.

Ce que fait une exécution, dans cet ordre. Les étapes **selon la durée** ne suppriment qu’en mode
`on`, se contentent de compter en mode `dry_run` (aperçu) et sont ignorées avec `off`. Les étapes
marquées **toujours** ne font pas partie de la conservation ; elles mènent à terme des suppressions
explicites ou mettent fin à des tâches qu’aucun worker ne traite plus ; elles s’exécutent dans tous
les modes.

| Étape | Mode | Effet |
|---|---|---|
| Terminer les tâches bloquées | toujours | statut « Échec » avec une mention, rien n’est supprimé ce faisant : « En attente » (`pending`) depuis plus de 1 h, « En file d’attente » (`queued`) depuis plus de 7 jours, « En cours » depuis plus longtemps que la limite de temps stricte de la tâche (`MAX_AUDIO_SECONDS` + 40 min) plus 1 h, et toute tâche non terminée datant de plus de 7 jours plus trois fois cette durée |
| Terminer les suppressions de compte | toujours | phase 2 de toutes les suppressions en attente (voir « Supprimer des comptes ») |
| Comptes inactifs | selon la durée | les comptes qui ne se sont pas connectés depuis `inactive_account_days` sont supprimés ; jamais les administrateurs, jamais les comptes désactivés (la désactivation met un compte en suspens) |
| Journal d’audit | selon la durée | les entrées plus anciennes que `audit_days` sont supprimées |
| IP/agent utilisateur dans les entrées d’audit | selon la durée | l’adresse IP, l’agent utilisateur et l’identifiant de requête sont retirés des entrées plus anciennes que `audit_network_days` |
| Configuration 2FA | selon la durée | un secret 2FA qui n’a pas été confirmé dans un délai d’un jour est supprimé |
| Enregistrements sources | selon la durée | 10 min après la fin de la tâche (avec « Supprimer une fois la tâche terminée » ; en mode `on`, le worker les supprime dès la fin de la tâche, et l’exécution rattrape ce qui a échoué à ce moment-là) ou `media_max_days` après la création de la tâche (quelques secondes après le téléversement) ; jamais tant qu’une tâche non terminée utilise le même fichier |
| Fichiers de transcription | selon la durée | `transcript_days` après la fin d’une tâche réussie ; le nom de fichier est supprimé avec eux |
| Entrées de tâches | selon la durée | celles des tâches réussies après `job_days`, celles des tâches en échec et annulées après `failed_job_days`, chaque fois à compter de la fin de la tâche, avec tous les fichiers |
| Objets orphelins | toujours | objets de plus de 24 h sous `uploads/<konto>/<upload>/…` ou `transcripts/<konto>/<auftrag>/…` dont plus aucune tâche n’a besoin : compte ou tâche supprimés, téléversement jamais devenu une tâche, ou objet téléversé de nouveau après la suppression de l’enregistrement source ou des fichiers de transcription. Les objets ayant une autre structure de clé ne sont pas touchés. Ils sont **retenus** au lieu d’être supprimés tant que la base de données ne contient aucun compte ou aucune tâche, ou si plus de 20 % des objets d’un bucket (et au moins 20) n’ont pas de tâche (voir ci-dessous) |
| Règles de cycle de vie | toujours | voir ci-dessous |

Aucune étape ne touche aux données d’une tâche non terminée. Les objets sont supprimés avant les
entrées de la base de données ; si le stockage objet est injoignable, l’entrée est conservée,
l’erreur est comptée et l’exécution suivante fait une nouvelle tentative.

**Objets orphelins et base de données erronée.** « Aucune tâche n’en a besoin » n’est vrai que si la
base de données est la bonne. Après une perte de `pgdata` (schéma vide, tout au plus
l’administrateur initial), chaque enregistrement et chaque fichier de transcription sembleraient
orphelins ; après un dump plus ancien, ce serait le cas des fichiers de toutes les tâches plus
récentes ; et MinIO ne figure dans aucune sauvegarde. C’est pourquoi l’étape commence par lister
intégralement chaque bucket et ne supprime rien tant que la base de données ne contient aucun compte
ou aucune tâche, ou que plus de 20 % des objets listés (et au moins 20) n’ont pas de tâche.
L’exécution compte alors une erreur avec « held back » et le nombre sous `orphan_uploads_held` ou
`orphan_transcripts_held`, et l’interface d’administration l’explique dans l’historique des
exécutions. Uniquement lorsqu’il est établi que la base de données est la bonne : `make retention-run FORCE_ORPHANS=1` (`retention run --force-orphans`)
les supprime ponctuellement.

Les **règles de cycle de vie (MinIO ILM)** sont le filet de sécurité au cas où le service de
maintenance serait en panne. L’application les gère elle-même (`minio-init` n’en crée plus
aucune) : par bucket, une règle `skriptor-retention-uploads` (préfixe `uploads/`) et une règle
`skriptor-retention-transcripts` (préfixe `transcripts/`), même si les deux zones utilisent le même
bucket.

- Téléversements : `media_max_days` + 7 jours, mais au moins la durée maximale pendant laquelle une
  tâche peut rester non terminée, plus le temps d’attente avant la tâche et deux intervalles
  d’exécution (11 jours avec les valeurs par défaut). Ainsi, la règle ne supprime jamais le fichier
  d’une tâche encore en attente ou en cours, tant que le service de maintenance fonctionne. S’il est
  en panne plus longtemps, une tâche qui attend depuis aussi longtemps peut échouer avec « Datei
  konnte nicht aus dem Objektspeicher geladen werden » (« le fichier n’a pas pu être chargé depuis le
  stockage objet »).
- Fichiers de transcription : `transcript_days` + 7 jours ; l’application supprime donc toujours en
  premier.
- Durée `0` (illimitée) : aucune règle pour cette zone.
- En dehors du mode `on` (aperçu, aperçu en attente après une mise à jour, `off`), le
  service supprime toutes les règles des deux buckets : rien ne disparaît avant qu’un administrateur
  active la conservation.

L’application remplace l’intégralité de la configuration de cycle de vie de ces buckets : **les
règles créées manuellement sont perdues.** Si vous avez besoin de vos propres règles, créez-les dans
d’autres buckets. Chaque exécution enregistre l’état de chaque zone (`ok`, `missing`, `drift`,
`error`).

**Journal des exécutions :** Chaque exécution écrit une ligne dans `retention_runs` (déclencheur,
mode, décomptes, erreurs sous forme de textes anglais fixes ; jamais de clés d’objet, de noms de
fichiers ni d’adresses e-mail). Les exécutions qui n’ont rien modifié et n’ont rencontré aucune
erreur (y compris les simples aperçus) sont conservées 7 jours, les autres au moins 90 jours ou aussi
longtemps que le journal d’audit (sans limite si `audit_days` = 0). Si une exécution a modifié ou
supprimé quelque chose, ou si quelque chose a échoué, elle écrit en outre l’événement d’audit
`retention_run` (décomptes uniquement, sans acteur ni adresse IP).

Dans l’interface d’administration, « Exécutions » affiche ce journal (déclencheur, mode, ce qui a été
supprimé ou seulement compté, erreurs) et lance une exécution avec « Exécuter maintenant » ; si une
demande reste en attente plus de deux minutes, l’interface signale que le service `maintenance` ne
fonctionne probablement pas.

CLI (dans le conteneur api, même verrou que le service) :

```bash
make retention-preview          # compte ce qu’une exécution supprimerait avec les durées configurées
make retention-run              # une exécution immédiate, dans le mode effectif (aperçu : comptage seul)
make retention-run DRY_RUN=1    # ne fait que tout compter, ne modifie rien (pas même les règles de cycle de vie)
make retention-run FORCE_ORPHANS=1  # supprime aussi les objets orphelins retenus (voir ci-dessus)
docker compose logs maintenance
```

`retention run` se termine avec le code 1 si une autre exécution détient actuellement le verrou ou si
une étape a rencontré des erreurs. Paramètres : `RETENTION_INTERVAL_SECONDS` (60 … 604800),
`RETENTION_BATCH_SIZE` (entrées ou objets par lot, 1 … 5000, par défaut 200), `MAINTENANCE_MEM_LIMIT`
(par défaut `256M`). Le contrôle de santé du service teste un fichier de heartbeat dans `/tmp`, que
le service renouvelle à chaque interrogation et, pendant une exécution, entre les entrées.

En outre, une fois par jour (la première fois juste après son démarrage), le service demande à Redis
de réécrire le fichier append-only (`BGREWRITEAOF`). Sans cela, l’AOF contient toutes les commandes
d’écriture depuis la dernière réécriture, y compris des sessions expirées ou supprimées depuis
longtemps, des compteurs de verrouillage et des messages de file d’attente ; Redis ne le réécrit de
lui-même qu’une fois sa taille doublée, ce qui arrive rarement sur les petites installations. Si
cette opération échoue (par exemple parce qu’une réécriture est déjà en cours), cela est consigné
dans le journal, et la tentative suivante a lieu le lendemain.

Enfin, le service tient à jour le **journal des effacements** (voir « Sauvegardes ») : à chaque
interrogation, il ajoute les nouvelles entrées au fichier du volume `erasurejournal` ; une fois par
jour (la première fois juste après son démarrage), il supprime les entrées plus anciennes que la
fenêtre de sauvegarde plus 7 jours, et il émet un avertissement dans le journal si le journal des
effacements mentionne des comptes ou des tâches qui existent de nouveau (après une restauration).

**Après la mise à jour** (migrations `0002` à `0007`, nouveau service) : Si l’installation comportait
déjà des comptes, la conservation démarre en mode aperçu (`0003`). Ce faisant, le service supprime
les anciennes règles de cycle de vie de `minio-init` (téléversements après 3 jours, fichiers de
transcription après 30 jours). **Tant qu’un administrateur n’a pas activé la conservation, plus rien
n’expire du tout :** les enregistrements sources des tâches terminées et les fichiers de transcription
sont conservés indéfiniment, alors qu’avant la mise à jour ils disparaissaient respectivement après 3
et 30 jours. Vérifiez donc rapidement l’aperçu et activez la conservation. Dans tous les modes,
toutefois, le service exécute les étapes marquées « toujours » : il met fin aux tâches bloquées,
termine les suppressions de compte en attente et supprime les objets orphelins, par exemple les
fichiers de comptes et de tâches que des versions antérieures avaient laissés dans le stockage lors
de leur suppression. Avant l’activation, utilisez « Calculer l’aperçu » dans l’interface
d’administration (ou `make retention-preview`) pour vérifier ce que les durées supprimeraient.

## Supprimer des comptes

« Supprimer » dans la gestion des utilisateurs (`DELETE /api/admin/users/{id}`) supprime un compte
avec toutes ses tâches, tous ses fichiers téléversés et tous ses fichiers de transcription. Les
utilisateurs peuvent supprimer leur propre compte sur la page du compte (« Supprimer le compte »,
`DELETE /api/account`, voir ci-dessous). Dans les deux cas, la suppression se déroule en deux
phases, afin qu’aucun worker ne perde les données au milieu d’une tâche :

1. **Verrouillage :** Le compte est désactivé et marqué « En cours de suppression ». Il ne peut plus
   se connecter (mot de passe et SSO), les sessions ouvertes prennent fin, et il ne peut plus être
   réactivé, modifié ni promu via `create-admin`. Les tâches en attente sont annulées, celles en
   cours reçoivent le signal d’annulation (le worker le vérifie entre ses étapes).
2. **Suppression**, dès qu’aucune tâche du compte n’est plus en cours : les fichiers dans le stockage
   objet (`uploads/<id>/`, `transcripts/<id>/`), puis le compte, les tâches et les entrées de
   transcription. Les entrées d’audit du compte sont conservées en tant qu’événements (type,
   horodatage, UUID du compte), mais perdent l’adresse IP, l’agent utilisateur, l’identifiant de
   requête et l’adresse e-mail ; cela s’applique aussi aux entrées sans acteur (p. ex. les tentatives
   de connexion bloquées) portant l’adresse actuelle ou une adresse antérieure du compte. Les
   compteurs de verrouillage et les compteurs horaires dans Redis sont supprimés.
   `user_deletion_requested` (qui, quand) et `user_deleted` (UUID du compte, nombre de tâches) sont
   journalisés, sans adresse e-mail.

Si rien n’est en cours, l’API répond `204` et la suppression est terminée. Sinon, elle répond `202`
et `{"status": "pending", "reason": …}` :

| `reason` | Signification | Achèvement |
|---|---|---|
| `active_jobs` | une tâche est encore en cours | automatiquement, dès que le worker la termine |
| `storage` | stockage objet ou Redis injoignable ; rien n’a été supprimé | « Réessayer la suppression » ou `make finish-erasures` |
| `last_admin` | il ne resterait ensuite plus aucun administrateur actif | réessayer après avoir créé un autre administrateur |
| `busy` | un autre processus est en train de terminer la même suppression | réessayer |

Une tâche qui figure comme « En cours » depuis plus longtemps que la limite de temps stricte d’une
tâche (`MAX_AUDIO_SECONDS` + 40 min) plus une heure n’a plus de worker (par exemple après un
plantage) et ne bloque plus la suppression. Le service de maintenance termine les suppressions en
attente à chaque exécution ; `make finish-erasures` (`python -m app.manage finish-erasures`) le fait
immédiatement pour toutes celles où c’est possible ; `list-users` les signale avec
`deletion-pending`. Les suppressions ne dépendent pas du mode de conservation (pas même avec `off` ou
`dry_run`).

Limites : Le compte auprès du fournisseur d’identité est conservé ; si la personne se reconnecte via
SSO, un nouveau compte vide est créé. Vous bloquez l’accès auprès du fournisseur d’identité ou ici
avec « Désactiver ». Une URL de téléversement émise avant la suppression reste valable jusqu’à son
expiration (`UPLOAD_URL_TTL`, par défaut 1 h) ; un téléversement par navigateur encore en cours à ce
moment-là stocke son fichier sous `uploads/<id>/`. Le service de maintenance le supprime en tant
qu’objet orphelin dès qu’il a plus de 24 h (lors de la première exécution qui suit, dans tous les
modes). Les copies dans les sauvegardes subsistent jusqu’à la rotation des sauvegardes ; après une
restauration, `make erasure-replay` supprime de nouveau le compte (voir « Sauvegardes », « Journal
des effacements »).

Lors de la suppression d’une tâche individuelle, l’API supprime d’abord ses fichiers, puis
l’entrée ; si le stockage objet est injoignable, elle répond `503` et la tâche est conservée.

La migration `0004` ajoute `users.deletion_requested_by` (qui a initié la suppression) ;
`alembic downgrade 0003` supprime de nouveau la colonne.

### Supprimer son propre compte (page du compte)

La page du compte propose « Supprimer le compte » : définitivement, sans délai d’attente et sans
possibilité d’annulation (le compte est verrouillé immédiatement ; la suppression se déroule comme
ci-dessus dès qu’aucune tâche n’est plus en cours). La boîte de dialogue conseille d’exporter
d’abord les données et, pour les comptes SSO, signale que le compte auprès du fournisseur d’identité
est conservé. Pour confirmer, la personne saisit son adresse e-mail et se reconnecte :

- **Comptes locaux :** mot de passe, plus un code si la 2FA est active. Les tentatives échouées
  comptent pour le verrouillage du compte, comme lors de la connexion.
- **Comptes SSO :** une connexion auprès du fournisseur d’identité datant de 15 minutes au plus
  (revendication `auth_time` dans le jeton d’identité). Sinon, la page envoie la personne vers
  l’IdP via « Se reconnecter avec … », avec `prompt=login` et `max_age=0`, puis la ramène à la boîte
  de dialogue. Keycloak prend en charge les deux et renvoie `auth_time`. Un IdP externe qui ignore
  `prompt=login` ou ne renvoie pas `auth_time` empêche la suppression par l’utilisateur (la page
  signale « n’a pas été confirmée ») ; dans ce cas, un administrateur supprime le compte.

Le dernier administrateur actif ne peut pas supprimer son propre compte (`409`) ; nommez d’abord un
autre administrateur. Réponse `200` (`status: deleted`) ou, tant qu’une tâche est encore en cours,
`202` (`status: pending`, comme ci-dessus) ; dans les deux cas, toutes les sessions du compte
prennent fin, et la page bascule vers la connexion ou vers la déconnexion auprès de l’IdP.
`user_deletion_requested`/`user_deleted` sont journalisés avec `by: self`.

## Droit d'accès et export des données

« Exporter mes données » sur la page du compte télécharge une archive ZIP contenant tout ce que
Skriptor enregistre sur le compte (art. 15 et 20 RGPD (en allemand : DSGVO)) :

| Fichier | Contenu |
|---|---|
| `account.json` | données du compte : e-mail, rôle, mode de connexion, identifiant SSO, horodatages (création, dernière connexion/activité), 2FA activée/désactivée, notifications, état de verrouillage et de suppression |
| `jobs.json` | toutes les tâches avec nom de fichier, statut, paramètres, langue, message d’erreur, horodatages, dates de suppression et liste des fichiers de transcription |
| `transcripts/<Auftrag>/result.<Format>` | les fichiers de transcription encore enregistrés |
| `audit_events.json` | entrées d’audit déclenchées par le compte lui-même, avec adresse IP et agent utilisateur, dans la mesure où elles sont encore enregistrées |
| `account_events.json` | actions des administrateurs sur le compte (événement, horodatage, détails), sans identité de l’administrateur ni données réseau |
| `README.txt` | description en allemand et en anglais, fichiers de transcription manquants |

Non inclus : les enregistrements sources, le hachage du mot de passe et le secret 2FA, ainsi que
l’adresse IP et l’agent utilisateur pour les connexions échouées et les verrouillages
(`network_data_withheld: true`). Ces données peuvent provenir de tiers ayant saisi l’adresse e-mail
du compte ; l’exploitant décide au cas par cas si et comment elles sont communiquées dans une
réponse à une demande d’accès (directement dans `audit_events`). Un fichier de transcription absent
du stockage objet ou illisible est répertorié dans `jobs.json` sous `unavailable` et dans
`README.txt`.

Pour les administrateurs, chaque ligne de la gestion des utilisateurs comporte « Exporter les
données » (`POST /api/admin/users/{id}/export`). C’est la voie prévue pour les demandes d’accès
adressées à l’exploitant et pour les comptes qui ne peuvent pas se connecter eux-mêmes (désactivés,
en cours de suppression).

Détails techniques : `POST` (session + CSRF) émet un lien à usage unique valable 60 s, que le
navigateur charge immédiatement ; un lien provenant d’une page tierce ne déclenche donc pas d’export.
Limite : 5 exports par heure et par compte, 30 par heure et par administrateur. L’archive est créée
pendant son envoi, sans fichier temporaire sur le volume `apicache`. Chaque export est journalisé
sous `data_exported` (nombre de tâches et de fichiers de transcription ; pour un export effectué par
un administrateur, avec `target`).

## Minimisation des données : journaux, journal d'audit, télémétrie

**Journaux.** Les journaux des conteneurs ne font l’objet que d’une rotation selon leur taille ;
aucune durée de conservation ne s’y applique. C’est pourquoi l’API et le worker n’y écrivent aucune
donnée à caractère personnel dont ils n’ont pas besoin :

- Pas de journal d’accès d’uvicorn (`--no-access-log` dans l’image ; l’application désactive en
  outre le logger `uvicorn.access` au cas où quelqu’un démarrerait l’API autrement). Il contenait
  l’IP du client et l’URL complète, chaîne de requête comprise (clés d’objet, `code`/`state` OIDC,
  jeton d’export). À la place, l’API écrit une ligne `http_request` par requête avec la méthode, le
  modèle de route (p. ex. `/api/jobs/{job_id}`, sans identifiants ni chaîne de requête), le statut et
  la durée ; aucune pour les requêtes de contrôle de santé et de métriques.
- La ligne de journal `audit` ne contient ni adresse IP ni agent utilisateur (ceux-ci figurent
  uniquement dans l’entrée d’audit, jusqu’à ce que la durée applicable aux adresses IP les supprime)
  et ne contient les adresses e-mail que sous forme de référence (`email_ref`).
- Caddy écrit une ligne par requête sans chaîne de requête ni en-têtes, l’IP du client uniquement
  sous forme de préfixe réseau (section « Journaux »).
- `bootstrap_admin_created` mentionne l’identifiant du compte au lieu de l’adresse,
  `notification_sent` ne mentionne plus le destinataire.
- Les lignes de journal plus anciennes subsistent jusqu’à ce que Docker les élimine par rotation
  (`docker compose logs` les affiche toujours).

**Journal d’audit.**

- Les adresses e-mail n’apparaissent dans les entrées d’audit que sous forme de référence pseudonyme
  `email_ref` (HMAC de l’adresse normalisée avec une clé dérivée de `app_secret_key`), y compris les
  adresses sans compte que quelqu’un a saisies lors de la connexion. Pour une enquête :
  `make audit-ref EMAIL=…` (ou `docker compose exec api python -m app.manage audit-ref --email …
  [--list]`) calcule la référence et liste les entrées correspondantes. Si `app_secret_key` change,
  les références plus anciennes ne correspondent plus. Il en va de même pour le verrouillage de
  connexion dans Redis : sa clé est `lockout:<referenz>`, et non plus l’adresse.
- L’IP du client est enregistrée en entier et supprimée après `audit_network_days` (conservation).
  Avec `AUDIT_TRUNCATE_IP=true`, l’API n’enregistre d’emblée que le réseau (IPv4 /24, IPv6 /48) ; il
  n’est alors plus possible de distinguer les attaques provenant d’adresses individuelles.
- L’API ne reprend le `X-Request-ID` d’un client comme `correlation_id` que si l’en-tête a été
  envoyé exactement une fois et ressemble à un identifiant (de 8 à 64 caractères parmi
  `A-Za-z0-9._:-`, par exemple un UUID ou un `traceparent` W3C) ; sinon, la requête reçoit un UUID
  aléatoire. Toutes les entrées d’audit d’une requête portent le même identifiant.
- Font en outre l’objet d’un audit : la création de comptes (`user_created` avec `via` : `bootstrap`,
  `cli`, `oidc`), la promotion, la réactivation et le mot de passe via `create-admin`
  (`role_changed`, `user_disabled`, `password_changed`, chacun avec `via: cli`) et le téléchargement
  du fichier de transcription d’un autre utilisateur par un administrateur
  (`foreign_artifact_accessed` avec la tâche, le propriétaire et le format).

Les **comptes SSO** n’enregistrent plus de nom d’affichage provenant de l’IdP (l’interface ne l’a
jamais affiché) ; seuls l’émetteur, le sujet, l’adresse e-mail vérifiée et le rôle sont repris. Le
scope `profile` dans `OIDC_SCOPES` (par défaut `openid profile email`) est donc superflu ; il reste
la valeur par défaut parce que certains clients IdP sont configurés en fonction de lui. Vous pouvez,
si vous le souhaitez, définir `OIDC_SCOPES=openid email` ; Keycloak inclut généralement quand même
`profile` en tant que client scope par défaut, mais l’application n’exploite pas les informations
qui en proviennent.

**Télémétrie des workers.** Les deux workers (`worker`, `worker-gpu`) définissent les variables
suivantes ; la dernière ligne ne concerne pas la télémétrie, mais tient le code du Hub à l’écart du
worker :

| Variable | Effet |
|---|---|
| `PYANNOTE_METRICS_ENABLED=false` | sinon, pyannote.audio 4.0.7 envoie des métriques d’utilisation à `otel.pyannote.ai` (chargement du modèle et du pipeline ; pour la reconnaissance des locuteurs, la durée de l’enregistrement et le nombre de locuteurs) |
| `OTEL_SDK_DISABLED=true` | le SDK OpenTelemetry (une dépendance de pyannote) ne crée que des tracers vides et n’exporte donc rien |
| `HF_HUB_DISABLE_TELEMETRY=1`, `DO_NOT_TRACK=1` | aucun rapport d’utilisation de huggingface_hub ; les téléchargements de modèles continuent de fonctionner |
| `USE_HUB_KERNELS=NO` | sinon, transformers (à partir de la 5.25) peut récupérer des noyaux compilés depuis des dépôts du Hugging Face Hub (`kernels-community/*`) et les exécuter dans le worker, sans vérification d’empreinte ; ainsi, les modèles s’exécutent comme avant la 5.25 avec le code torch propre à transformers |

Le code du worker définit les mêmes valeurs par défaut au cas où un worker démarrerait sans
Compose ; une valeur définie explicitement est prioritaire. Vérifié sur le code source de
pyannote.audio 4.0.7, d’opentelemetry-sdk 1.45.3 et de transformers 5.25.1 (les versions
utilisées).
Les téléchargements de modèles depuis le Hugging Face Hub restent des connexions sortantes.

**Fichiers temporaires.** Les copies d’enregistrements laissées par un processus arrêté brutalement
(OOM kill, limite de temps stricte, arrêt du conteneur) sont supprimées par :

- l’API au démarrage, dans `UPLOAD_TMPDIR` (volume `apicache`), si elles datent de plus de 6 h ;
- le worker au démarrage d’un processus worker, dans `TMPDIR` (`/models/tmp`), si elles sont plus
  anciennes que la limite de temps stricte de la tâche plus 1 h.

Uniquement les fichiers `tmp*` situés directement dans le répertoire, jamais les sous-répertoires
(caches des bibliothèques de ML).

## Sauvegardes

Le profil `backup` démarre le service `pg-backup` (image `skriptor/backup`, construite à partir de
`backup/`). Au démarrage, puis toutes les `BACKUP_INTERVAL_SECONDS` secondes (par défaut 86400, c.-à-d. quotidiennement), il
écrit un **jeu** dans `./backups/`. Tous les fichiers d’un jeu portent le même horodatage (UTC) :

| Fichier | Contenu |
|---|---|
| `whisperx-<ts>.dump.age` | Base de données de l’application (`pg_dump -Fc`) |
| `keycloak-<ts>.dump.age` | Base de données du Keycloak intégré, uniquement avec `BACKUP_KEYCLOAK_DB=true` |
| `minio-transcripts-<ts>.tar.zst.age` | Bucket `transcripts` (les fichiers de transcription), tar + zstd |

À côté se trouve `erasure-journal.jsonl`, la copie du journal des effacements (voir « Journal des effacements »).

**Conservation :** pour chaque type de fichier, les `BACKUP_KEEP` fichiers les plus récents sont conservés (par défaut 14), ainsi que tous les fichiers
des `BACKUP_KEEP` jeux **complets** les plus récents. Si une partie échoue lors de nombreuses exécutions (p. ex. MinIO
injoignable), la rotation des autres parties n’évince donc pas le dernier jeu complet ; pendant ce temps,
`./backups` peut atteindre jusqu’au double de sa taille. Une valeur de `BACKUP_KEEP` ou de `BACKUP_INTERVAL_SECONDS` qui n’est pas
un nombre entier supérieur ou égal à 1 (y compris les valeurs avec un zéro initial, comme `00` ou `014`) fait
s’arrêter le service avec un message d’erreur au lieu de supprimer des sauvegardes.

**Non sauvegardés :** le bucket `uploads` (enregistrements sources, nécessaires uniquement jusqu’à la fin de la tâche),
Redis (sessions, limites de débit, file d’attente), le cache des modèles, les certificats de Caddy et le
volume `erasurejournal` (seule sa copie est sauvegardée, voir ci-dessus). Conservez `secrets/` et `.env` séparément et en lieu sûr : sans le
`secrets/app_secret_key` **d’origine**, les secrets TOTP d’une restauration sont illisibles
(voir [Secrets](#secrets)).

**Chiffrement :** chaque fichier d’un jeu est chiffré dès son écriture, avec
[age](https://age-encryption.org), pour les clés publiques indiquées dans `BACKUP_AGE_RECIPIENTS` (clés post-quantiques
`age1pq1…`, telles que `age-keygen` les crée depuis age 1.4, ou clés X25519 classiques ;
ChaCha20-Poly1305) ; aucune donnée en clair n’arrive jamais dans `./backups/` (exception : la copie du journal des
effacements, qui ne contient que des UUID et des horodatages). Le serveur n’a besoin que de la clé publique. **Ne stockez pas la
clé privée sur le serveur** : quiconque la détient peut lire toutes les sauvegardes ; sans elle, plus aucune ne peut être
restaurée. Plusieurs destinataires sont possibles (p. ex. un administrateur et une copie dans le coffre-fort, séparés par des
espaces). L’age de l’image (1.4) émet un avertissement dans le journal pour chaque fichier qu’il
chiffre pour une clé classique, et les versions ultérieures refuseront de telles clés, si bien que
le service ne démarrerait plus : passez à une clé post-quantique (sa clé publique remplace
l’ancienne dans `BACKUP_AGE_RECIPIENTS`) et conservez l’ancienne clé privée jusqu’à ce que la
rotation ait supprimé le dernier jeu chiffré pour elle.
Sans `BACKUP_AGE_RECIPIENTS` valide, le service ne démarre pas (boucle de redémarrage avec un
message dans le journal) ; il ne sauvegarde jamais sans chiffrement. Il lit le bucket avec l’utilisateur de service MinIO
de l’application, et non avec les identifiants root. Pour l’archive du bucket, il copie d’abord les objets en clair
dans un répertoire de travail **à l’intérieur du conteneur** (`/tmp/bucket.*`, avec la configuration du client MinIO,
y compris les clés de l’utilisateur de service) et le supprime après cette partie ainsi qu’en cas d’interruption.
`/tmp` est un tmpfs : la copie n’existe qu’en mémoire et disparaît au plus tard à l’arrêt du
conteneur. Prévoyez une mémoire vive équivalente à la taille du bucket.

```bash
# 1. Générer une paire de clés sur un poste d’administration (paquet "age") :
age-keygen -pq -o skriptor-backup-key.txt  # age 1.3 ou plus, affiche "Public key: age1pq1…"
#    Sans age en local, passer par l’image ; récupérer ensuite le fichier depuis le serveur et l’y supprimer :
#    docker compose build pg-backup && docker compose run --rm --no-deps -T pg-backup age-keygen > skriptor-backup-key.txt
# 2. Dans .env : ajouter "backup" à COMPOSE_PROFILES, BACKUP_AGE_RECIPIENTS=age1…, avec le Keycloak
#    intégré également BACKUP_KEYCLOAK_DB=true. Puis construire et démarrer uniquement ce service :
docker compose build pg-backup && docker compose up -d pg-backup
docker compose ps pg-backup                        # "(healthy)" après la première exécution
docker compose logs pg-backup | grep -E 'backup ok|BACKUP FAILED'
docker compose exec pg-backup skriptor-backup once # écrire immédiatement un jeu, p. ex. avant des mises à jour
```

- **Les erreurs sont visibles :** `BACKUP FAILED: <Teil>` dans le journal. Après une exécution en échec, ou si aucune exécution
  complète n’a eu lieu pendant 2 intervalles + 1 h, le conteneur passe à `unhealthy` lors du contrôle de santé suivant
  (toutes les 5 min). Pendant la première heure après le démarrage, Docker affiche `starting` à la place ; une première
  exécution en échec n’y apparaît donc qu’ensuite, mais immédiatement dans le journal. Ce n’est qu’un signal : un
  système de supervision doit l’interroger (p. ex. `docker ps --filter health=unhealthy`). Chaque fichier est créé
  sous la forme `.part` et n’est renommé qu’en cas de succès ; une partie en échec ne laisse donc aucun fichier considéré comme une
  sauvegarde.
- **Arrêt pendant une exécution** (`docker compose stop`, mises à jour) : l’étape en cours (un dump ou
  la copie du bucket) va jusqu’à son terme, le reste de l’exécution est ignoré et le répertoire de travail est
  supprimé. Si l’étape dure plus de 1 min (`stop_grace_period`), Docker tue le service ; le
  répertoire de travail disparaît alors avec le tmpfs, et le démarrage suivant nettoie les fichiers `.part`
  dans `./backups`.
- **Même hôte :** `./backups` se trouve à côté des données. Seule une copie hors site protège contre une panne de
  disque, la perte de l’hôte ou un rançongiciel. Comme les jeux sont chiffrés, `./backups` peut être copié tel quel vers un
  NAS ou un stockage S3, p. ex. via cron et `rsync`/`rclone`. C’est alors la durée de conservation propre à ce stockage
  qui s’applique (voir ci-dessous, `ERASURE_JOURNAL_DAYS`).
- **Les versions plus anciennes** écrivaient des fichiers `whisperx-<ts>.dump` non chiffrés. Ceux-ci ne font plus l’objet d’une rotation, et le
  service émet un avertissement à chaque exécution. Supprimez-les après le premier jeu chiffré (`sudo rm backups/*.dump`).

**Données supprimées dans les sauvegardes.** Un jeu contient tout ce qui se trouvait, au moment de sa création, dans la base de données de l’application et dans le
bucket `transcripts` (avec `BACKUP_KEYCLOAK_DB=true`, également les comptes Keycloak),
y compris les comptes, tâches, fichiers de transcription et entrées d’audit supprimés par la suite, jusqu’à ce qu’il
sorte de la rotation : en règle générale après `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS` (par défaut 14 jours). Si une partie
échoue lors de plusieurs exécutions, les jeux complets plus anciens restent d’autant plus longtemps (« Conservation ») ; dans ce
cas, corrigez la panne. L’application lit les deux valeurs (elles sont définies dans `backend_env` ainsi que dans le
service `pg-backup`) et affiche la fenêtre de sauvegarde dans l’interface d’administration sous « Conservation et suppression » → « Sauvegardes » ; si elle est
plus longue que la conservation du journal d’audit (`audit_days`), la carte affiche un avertissement. Abaissez alors `BACKUP_KEEP` ou indiquez la
durée plus longue dans les informations sur la protection des données ([PRIVACY.md](PRIVACY.md)).

### Journal des effacements

Pour qu’une restauration ne fasse pas revenir durablement des comptes et des tâches supprimés, le **journal des
effacements** enregistre chaque suppression sous forme d’UUID (ni adresse e-mail, ni nom de fichier ;
`app/privacy/journal.py`) :

- dans la table `erasure_journal`, dans la même transaction que la suppression : la phase 2 d’une suppression
  de compte (qui couvre les tâches du compte), la suppression d’une tâche par un utilisateur ou un administrateur, et
  les suppressions d’entrées de tâches à l’expiration de leur durée de conservation. Il ne fait pas partie du journal d’audit ; la durée de conservation
  du journal d’audit ne le supprime donc pas ;
- dans le fichier `erasure-journal.jsonl`, en dehors de la base de données : à chaque interrogation (toutes les 30 s), le service de maintenance ajoute
  les nouvelles entrées au fichier situé dans le volume `erasurejournal`
  (`/var/lib/skriptor/journal`, `ERASURE_JOURNAL_DIR`). Si le profil `backup` est actif,
  `pg-backup` le copie après chaque dump de la base de données de l’application, et toutes les 5 minutes entre les exécutions, vers
  `./backups/erasure-journal.jsonl`, c.-à-d. à côté des jeux (non chiffré, uniquement des UUID ; lisible par
  tous afin que `make erasure-replay FILE=…` puisse le lire sans droits root).

Une entrée est conservée tant qu’un jeu antérieur à la suppression se trouve **en règle générale** encore dans `./backups` :
la fenêtre de sauvegarde plus 7 jours (par défaut 21 jours), dans la table comme dans le fichier. Le journal ne
couvre pas les jeux plus anciens : les suppressions effectuées peu après un tel jeu sont déjà oubliées, si bien qu’après
sa restauration ces comptes et ces tâches reviendraient sans que `erasure-replay` les supprime à nouveau.
De tels jeux apparaissent lorsqu’une partie échoue lors de nombreuses exécutions (les jeux complets les plus récents restent alors plus longtemps, voir
« Conservation » ; à partir d’environ 7 jours de panne, ils sont plus anciens que le journal), ainsi qu’avec les copies
hors site. Dans ce cas, augmentez suffisamment tôt `ERASURE_JOURNAL_DAYS` (en jours, `0` = automatique) en conséquence :
la valeur n’agit que sur les entrées qui existent encore. `restore-probe` émet un avertissement pour un jeu
plus ancien que le journal.
La migration `0007` crée la table et importe les suppressions que le journal d’audit consigne encore
(`user_deleted`, `job_deleted`, à condition que le compte ou la tâche n’existe plus).

### Test de restauration

`restore-probe` déchiffre un jeu et le restaure dans une instance PostgreSQL jetable **à l’intérieur du
conteneur** ; la pile en cours d’exécution reste intacte. La clé privée est transmise par stdin et ne reste dans
le conteneur (dans le tmpfs) que le temps du test.

```bash
make restore-probe KEY=/path/to/skriptor-backup-key.txt                   # jeu complet le plus récent
make restore-probe KEY=/path/to/skriptor-backup-key.txt TS=20260101-030000 # jeu donné
# sans make (l’instance PostgreSQL jetable s’exécute en tant qu’utilisateur postgres ; pour cela, le conteneur
# ponctuel a besoin de trois capabilities que le service lui-même n’a pas) :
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

Le test vérifie : le déchiffrement et l’intégrité (age, zstd), la restauration complète de chaque base de données en
**une seule** transaction (interruption à la première erreur), la révision Alembic et le nombre de lignes, les realms
Keycloak, ainsi que les fichiers de transcription enregistrés dans la base de données de l’application qui manquent dans l’archive. Des fichiers
manquants sont normaux lorsque la règle de cycle de vie du bucket les a déjà supprimés alors que les lignes existent encore,
ainsi que pour les tâches supprimées pendant l’exécution (la copie du bucket ignore ces objets) ; si ce
nombre augmente brusquement, cherchez-en la cause. Toute erreur se termine par `RESTORE PROBE FAILED: …` et le code de sortie 1.
Sans `TS`, le test prend le jeu **complet** le plus récent et indique les jeux plus récents qu’il a ignorés.
Recommandation : après la mise en place, puis régulièrement (p. ex. chaque trimestre), avec la clé conservée en lieu sûr ;
cela prouve aussi que cette clé correspond toujours. Sur un autre hôte : copiez-y `backup/` et `./backups`,
puis exécutez `docker build -t skriptor/backup:probe backup/` et
`docker run --rm -i -v "$PWD/backups:/backups:ro" skriptor/backup:probe restore-probe < key.txt`.

### Restauration

Autres cas (dumps non chiffrés, dumps Keycloak sans `BACKUP_KEYCLOAK_DB`, perte totale) :
[RUNBOOKS.md](RUNBOOKS.md#restauration).

Uniquement pendant une fenêtre de maintenance, et seulement après un test de restauration réussi du jeu. Si le test
signale `WARNING: set … is … days old`, le jeu est plus ancien que le journal des effacements (« Journal des
effacements ») : les comptes et les tâches supprimés dans les premiers jours qui l’ont suivi reviendraient, et
`erasure-replay` ne les supprimerait pas à nouveau. Utilisez alors un jeu plus récent. Prenez la base de données de l’application,
la base de données Keycloak et le bucket dans **le même jeu** : les comptes SSO sont liés à l’émetteur (issuer) et au
`sub` de Keycloak. Restaurez uniquement dans la même version de Skriptor ou dans une version plus récente (`migrate` met le schéma à niveau ;
il n’existe pas de rétrogradation). Les commandes lisent la base de données, le rôle et le bucket dans l’environnement
des conteneurs (`POSTGRES_DB`, `POSTGRES_USER`, `MINIO_BUCKET_TRANSCRIPTS`).

**Après une perte de `pgdata`** (volume recréé, Postgres réinitialisé, `POSTGRES_DB` erroné) : laissez
le service `maintenance` arrêté (`docker compose stop maintenance`) jusqu’à ce que le bon jeu ait été
restauré. Ses exécutions retiennent certes les objets orphelins tant que la base de données ne contient aucun compte ou aucune tâche
(voir « Service de maintenance et exécutions de suppression »), mais le bucket `uploads` et tous les objets créés après
le jeu ne figurent dans aucune sauvegarde : tout ce qu’il y supprime est définitivement perdu.

1. **Au préalable**, tant que la base de données est encore lisible, sauvegarder le journal et l’état actuel :
   `make erasure-export` (écrit `backups/erasure-export-<Zeit>.jsonl` ; ou
   `docker compose exec -T api python -m app.manage erasure-journal export > datei.jsonl`) et
   `docker compose exec pg-backup skriptor-backup once` (pour le retour arrière). Si la base de données est déjà
   perdue, le fichier du journal dans le volume et sa copie dans `./backups` suffisent.
2. Arrêter les services qui écrivent ou suppriment des données :
   `docker compose stop caddy api maintenance worker worker-gpu keycloak pg-backup`.
3. Recréer la base de données de l’application, y restaurer le dump en une seule transaction et la mettre à niveau :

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

   Avec un rôle de base de données restreint (`POSTGRES_APP_USER`), passer en plus `--no-privileges` à `pg_restore` ;
   `migrate` accorde ensuite de nouveau les droits du rôle (« Rôle de base de données restreint »). La base de données est
   recréée parce que `pg_restore --clean` ne supprime que ce qui figure dans le dump : si le dump date
   d’avant une mise à jour, les tables des migrations plus récentes subsisteraient, et `migrate` s’interromprait (l’API
   et le service de maintenance ne démarrent alors pas). `migrate` met à niveau un dump plus ancien : un
   dump antérieur à la mise à jour vers cette version revient avec le marqueur « aperçu en attente » (`0003` ; rien
   n’est supprimé selon les durées tant qu’un administrateur n’a pas activé la conservation), et `0007` importe dans le journal les suppressions
   consignées dans son journal d’audit. Si la restauration échoue après `dropdb`, répéter l’étape
   avec le jeu écrit à l’étape 1.
4. Base de données Keycloak (Keycloak intégré uniquement), de la même manière :

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; export PGHOST=keycloak-db PGUSER=keycloak PGPASSWORD="$(cat /run/secrets/kc_db_password)"
     dropdb --force keycloak; createdb -T template0 keycloak
     age -d -i /tmp/key /backups/keycloak-$TS.dump.age | pg_restore -d keycloak --exit-on-error --single-transaction
   ' < "$KEY"
   ```

5. Restaurer les fichiers de transcription (ajoute et écrase, ne supprime rien dans le bucket) :

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; mkdir /tmp/r; B=$MINIO_BUCKET_TRANSCRIPTS
     age -d -i /tmp/key /backups/minio-$B-$TS.tar.zst.age | zstd -dc | tar --no-same-owner -C /tmp/r -xf -
     printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" |
       mcli --config-dir /tmp/.mcli alias set local http://minio:9000 --api S3v4 >/dev/null
     mcli --config-dir /tmp/.mcli mirror --overwrite --quiet "/tmp/r/$B" "local/$B"
   ' < "$KEY"
   ```

6. Les tâches non terminées au moment de la sauvegarde ne figurent plus dans aucune file d’attente ; les marquer comme ayant échoué :

   ```bash
   docker compose exec -T postgres sh -c \
     'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "$1"' sh "UPDATE jobs
     SET status = 'failed', stage = 'failed', finished_at = now(), updated_at = now(),
         error = 'Durch eine Datenwiederherstellung abgebrochen. Bitte erneut starten.'
     WHERE status IN ('pending', 'queued', 'running')"
   ```

7. Vérifier la conservation sans démarrer le service : la base de données restaurée apporte ses propres paramètres
   (comme le mode aperçu ou d’autres durées).
   `docker compose run --rm --no-deps maintenance python -m app.manage retention preview` affiche le
   mode et les décomptes.
8. Rejouer les suppressions, d’abord en comptant seulement, puis en les exécutant :

   ```bash
   make erasure-replay DRY_RUN=1
   make erasure-replay FILE=backups/erasure-export-<Zeit>.jsonl   # export de l’étape 1, s’il existe
   ```

   Sans `FILE`, la commande lit le fichier du journal du service de maintenance ; avec `FILE`, elle lit en plus l’export
   (de même pour une copie provenant de `./backups`). Elle ajoute à la table les entrées manquantes et supprime
   chaque compte et chaque tâche du journal qui existe de nouveau : les comptes via la suppression normale
   en deux phases (`deletion_requested_by: restore`, audit `user_deletion_requested` et
   `user_deleted` avec `by: restore`), les tâches avec leurs objets, ce qui inclut les fichiers de transcription
   restaurés à l’étape 5. Elle enregistre `erasure_replayed` avec les décomptes. Code de sortie 1 si quelque chose est resté
   en suspens : un compte avec une tâche en cours (le service de maintenance achève sa suppression) ou le dernier administrateur
   actif (créer d’abord un autre administrateur, puis relancer la commande).
9. **Seulement à ce stade**, démarrer tous les services : `docker compose up -d`. La première exécution du service de maintenance
   suit immédiatement. Elle supprime les objets MinIO de toutes les tâches créées **après le jeu** : la
   base de données ne les connaît plus, personne ne peut les récupérer, et même un jeu plus récent restauré ultérieurement
   ne les ramènerait pas. S’ils représentent plus de 20 % des objets d’un bucket (et au moins 20), le service
   les retient et signale « held back » dans l’historique des exécutions ; vérifier alors que le bon jeu a
   été restauré, et seulement ensuite exécuter `make retention-run FORCE_ORPHANS=1`.

Vérifiez ensuite : la connexion locale avec TOTP (prouve que `app_secret_key` correspond), la connexion SSO d’un
compte existant, le chargement de la liste des tâches et d’une transcription. Le service de maintenance supprime les fichiers de transcription
restaurés selon les durées de leurs tâches ; pour eux, la règle de cycle de vie du bucket (solution de repli) recommence
à compter à partir de leur restauration.

Le rejeu ne s’exécute jamais de lui-même : si vous restaurez un jeu précisément pour annuler une suppression
accidentelle, retirez ce compte ou cette tâche du journal avant l’étape 8 (service de maintenance toujours
arrêté, car il écrit dans le même fichier) : `make erasure-forget ID=<UUID>` (ou
`docker compose run --rm --no-deps maintenance python -m app.manage erasure-journal forget --id …`)
supprime l’entrée de la table et du fichier ; dans un export ou dans la copie située dans `./backups`, supprimez la
ligne à la main (la copie appartient à root : utilisez `sudo`, ou une copie distincte qui vous appartient et que vous
passez ensuite en tant que `FILE`). Après la restauration, la base de données fournit elle-même l’UUID, par exemple
`docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "SELECT id FROM users WHERE email = '…'"`.
Si, au démarrage (puis quotidiennement), le service de maintenance trouve
des comptes ou des tâches que le journal indique comme supprimés, il écrit l’avertissement
`erasure_journal_replay_needed` avec leur nombre dans le journal du service (`docker compose logs maintenance`).

`erasure-replay` et `erasure-forget` s’exécutent dans un conteneur ponctuel du service `maintenance`
(`docker compose run --rm --no-deps`), car seul ce service a le fichier du journal monté ; le
service lui-même et ses exécutions restent arrêtés pendant ce temps. Sans le fichier, seules comptent les entrées de la base de données et
celles passées avec `--file`. Si le fichier du journal manque (volume recréé), le service
y réécrit toutes les entrées de la table lors de l’interrogation suivante (`erasure_journal_file_recreated` dans
le journal du service).

## Notifications par e-mail (facultatives)

Dès que `SMTP_HOST` **et** `SMTP_FROM` sont définis, le worker envoie un e-mail au propriétaire de la tâche lorsqu’une
transcription ayant duré plus de `NOTIFY_MIN_SECONDS` (par défaut 120 s) est terminée. Clés
`.env` concernées :

```
SMTP_HOST=              # vide = notifications désactivées
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=          # vide = secrets/smtp_password (secret Docker) ; sinon protéger .env (chmod 600)
SMTP_FROM=skriptor@example.com
SMTP_STARTTLS=true
SMTP_SSL=false
NOTIFY_MIN_SECONDS=120
NOTIFY_INCLUDE_FILENAME=false   # true = nom de fichier de l’enregistrement dans l’objet et le texte
```

L’envoi se fait au mieux (best effort) : en cas d’échec, celui-ci est journalisé (uniquement l’identifiant de la tâche et le type d’erreur, jamais
l’adresse du destinataire), et la tâche n’en est pas affectée.

Conçu pour être économe en données (l’e-mail quitte la sphère de contrôle de l’application ; les relais et
les boîtes aux lettres le conservent) :

- Contenu : le statut et un lien vers la tâche. Le nom de fichier de l’enregistrement uniquement avec
  `NOTIFY_INCLUDE_FILENAME=true` ; jamais le texte de la transcription.
- Destinataires : uniquement les comptes ayant une adresse confirmée (`email_verified` ; pour les comptes SSO, seulement tant
  que l’IdP a signalé l’adresse enregistrée comme vérifiée lors de la dernière connexion ; les comptes SSO sans
  adresse confirmée ont une adresse factice `…@sso.local` et ne reçoivent rien) et qui n’ont pas
  désactivé les e-mails. Les comptes désactivés et les comptes en cours de suppression n’en reçoivent aucun.
- Désactivation : chaque personne peut désactiver les e-mails sur la page du compte (« Notifications »)
  (`PATCH /api/account/preferences`, `notify_on_completion`). L’interrupteur n’apparaît que si SMTP est
  configuré.

**TLS :** `SMTP_STARTTLS=true` (soumission, généralement port 587) ou `SMTP_SSL=true` (TLS implicite,
généralement port 465 ; prioritaire sur `SMTP_STARTTLS`). Dans les deux cas, le worker et l’API
(e-mails d’approbation en mode pilote) vérifient le certificat du relais par rapport aux autorités de certification système de l’image
(paquet `ca-certificates`) et le nom d’hôte par rapport à `SMTP_HOST` ; TLS 1.2 et versions ultérieures sont autorisés.
`SMTP_HOST` doit donc figurer exactement sous cette forme dans le certificat (Subject Alternative
Name) ; une adresse IP ou un alias interne qui n’y figure pas échoue. Les certificats autosignés
et les certificats émis par une autorité de certification privée sont refusés. Si le serveur ne propose pas STARTTLS malgré
`SMTP_STARTTLS=true`, l’envoi est interrompu au lieu de se poursuivre sans chiffrement. L’authentification
(`SMTP_USER`/`SMTP_PASSWORD`) et l’e-mail ne passent que par la connexion vérifiée. Les connexions refusées
apparaissent sous la forme `notification_failed` dans le journal du worker ou `approval_notification_failed` dans
celui de l’API, avec le type d’erreur (`SSLCertVerificationError` pour une autorité de certification inconnue ou un nom d’hôte erroné,
`SMTPNotSupportedError` lorsque STARTTLS n’est pas proposé). Avec `SMTP_STARTTLS=false` et
`SMTP_SSL=false`, tout transite en clair sur le réseau, y compris les identifiants ; n’utilisez cette configuration
que pour un relais situé dans le même réseau de confiance.

## Observabilité

Le profil `observability` démarre Prometheus, qui collecte en interne les métriques de l’API sur `/api/metrics`
(bloqué en périphérie, donc non public) et évalue les règles d’alerte de `observability/alerts.yml`.
Chaque collecte (scrape) lit Postgres et le broker Celery dans Redis ; si l’un des deux est indisponible, la collecte échoue.

| Métrique | Signification |
|---|---|
| `whisperx_users_total` | Nombre de comptes |
| `whisperx_jobs_total{status}` | Tâches par statut ; chaque statut apparaît, même à 0 |
| `whisperx_job_oldest_age_seconds{state="waiting"}` | Âge de la plus ancienne tâche en attente (`pending`/`queued`) depuis sa création ; 0 = aucune |
| `whisperx_job_oldest_age_seconds{state="running"}` | Durée d’exécution de la plus ancienne tâche en cours depuis son démarrage ; 0 = aucune |
| `whisperx_job_time_limit_seconds` | limite de temps stricte par tâche (`MAX_AUDIO_SECONDS` + 2400 s) |
| `whisperx_celery_queue_length` | Messages dans la file d’attente `transcription` du broker |
| `whisperx_celery_unacked_messages` | Messages qu’un worker détient mais n’a pas encore acquittés (tâches en cours ou tout juste récupérées) |
| `whisperx_jobs_stuck` | tâches en cours dont le worker ne détient plus le lease (bail), voir « Tâches bloquées ». Après le plantage d’un processus enfant, la valeur peut augmenter pendant quelques secondes, jusqu’à ce que la nouvelle livraison reprenne la tâche |
| `whisperx_http_request_duration_seconds{method,route,status}` | Histogramme de la durée des requêtes jusqu’à l’envoi complet de la réponse |

Dans l’histogramme, `route` est le modèle de route (p. ex. `/api/jobs/{job_id}`, jamais un identifiant de tâche), ou
`unmatched` si aucune route ne correspond ; `status` est la classe (`2xx` … `5xx`). Il compte dans le processus
de l’API et repart de 0 après un redémarrage de l’API. Exemple, 95e centile par route :
`histogram_quantile(0.95, sum by (le, route) (rate(whisperx_http_request_duration_seconds_bucket[5m])))`.

**Alertes.** La pile ne comprend pas d’Alertmanager. Prometheus affiche lui-même les alertes déclenchées :

```bash
docker compose exec prometheus wget -qO- http://localhost:9090/api/v1/alerts
```

Pour recevoir des notifications, mettez en place un Alertmanager et déclarez-le dans le bloc `alerting` commenté de
`observability/prometheus.yml`. Les règles disposent de tests unitaires (`observability/alerts.test.yml`,
`promtool test rules`) ; la CI vérifie la configuration et les règles avec l’image Prometheus épinglée.

| Alerte | Déclencheur | Que faire |
|---|---|---|
| `SkriptorApiDown` (critical) | La collecte échoue pendant 5 min | `docker compose ps api`, `make logs S=api` ; `/api/readyz` indique si Postgres ou Redis est indisponible |
| `SkriptorApiErrors` | en 10 min, au moins 5 requêtes et plus de 5 % des requêtes avec un code 5xx | `make logs S=api` ; `whisperx_http_request_duration_seconds_count{status="5xx"}` indique la route concernée |
| `SkriptorQueueStuck` | pendant 15 min, des tâches attendent mais aucune n’est en cours | Vérifier le worker : `docker compose ps`, `make logs S=worker` (ou `S=worker-gpu`). S’il fonctionne sans erreur, voir `SkriptorBrokerMessageLost` |
| `SkriptorBrokerMessageLost` | pendant 15 min, plus de tâches en attente que de messages du broker capables de les démarrer | Messages perdus, p. ex. après une restauration de Redis ou un plantage entre la création et la mise en file d’attente. Aucun worker ne démarrera plus ces tâches, mais elles occupent le quota `MAX_ACTIVE_JOBS_PER_USER`. Le propriétaire les annule et les crée de nouveau ; sinon, le service de maintenance les passe à « Échec » (`pending` après 1 h, `queued` après 7 jours) |
| `SkriptorJobStuck` | pendant 5 min, des tâches en cours sans worker (`whisperx_jobs_stuck`) | Worker tué ou tâche interrompue à la limite de temps stricte. `docker compose exec api python -m app.manage stuck-jobs` les liste, `--fail` les passe à « Échec » (voir « Tâches bloquées ») ; le propriétaire les redémarre ensuite |
| `SkriptorJobNotCompleting` | la plus ancienne tâche en cours dépasse la limite de temps stricte + 10 min | Le processus du worker a été tué ou le message a été perdu ; la tâche ne se terminera plus. `app.manage stuck-jobs --fail` la passe immédiatement à « Échec » (voir « Tâches bloquées ») ; sinon, le service de maintenance le fait après la limite de temps stricte plus 1 h ; le propriétaire la redémarre ensuite |

Lister les tâches non terminées (lecture seule ; utilisateur et base de données par défaut `whisperx`) :

```bash
docker compose exec -T postgres psql -U whisperx -d whisperx -c \
  "SELECT id, user_id, status, created_at, started_at FROM jobs
   WHERE status IN ('pending', 'queued', 'running') ORDER BY created_at"
```

## Journaux

Tous les services écrivent sur stdout/stderr ; Docker effectue une rotation selon la taille (`json-file`, 5 × 10 MB par service) ;
`make logs S=<dienst>` les affiche.

- **api, worker et maintenance** : avec `ENVIRONMENT=prod`, une ligne JSON par événement (`timestamp`,
  `level`, `event` ; les lignes provenant de bibliothèques comme uvicorn, SQLAlchemy ou Celery comportent en plus
  `logger`), en `dev`, des lignes clé-valeur lisibles. `LOG_LEVEL` s’applique à tous ; l’option
  `--loglevel` de la commande du worker n’a plus d’effet. Les deux lignes de démarrage d’uvicorn avant le lancement de
  l’application et la bannière de démarrage de Celery restent en texte brut. Le journal d’accès d’uvicorn est désactivé ; l’API
  écrit une ligne `http_request` par requête (« Minimisation des données : journaux, journal d’audit, télémétrie »).
  httpx ne journalise que les avertissements ; sinon, chaque URL sortante figurerait dans le journal (y compris le préfixe
  HIBP d’un hachage de mot de passe).
- **Caddy** : des lignes JSON pour chaque requête (`http.log.access`) et pour les erreurs survenues lors de son traitement
  (`http.log.error`, p. ex. `502`). Les chaînes de requête (query strings) sont réduites à `?REDACTED` (elles contiennent le
  `code`/`state` OIDC, des signatures S3 présignées et des clés de téléversement), les en-têtes de requête et de réponse sont
  omis (jeton CSRF, `Location` avec le code OIDC), et les adresses IP des clients n’apparaissent dans le journal que sous forme de
  préfixe réseau : `/24` (IPv4) ou `/48` (IPv6), configurable via
  `CADDY_LOG_IPV4_PREFIX`/`CADDY_LOG_IPV6_PREFIX` (`32`/`128` = adresse complète). L’adresse IP complète, pour
  l’analyse des connexions, figure dans le journal d’audit (jusqu’à l’expiration de la durée de conservation des adresses IP ; avec `AUDIT_TRUNCATE_IP`, seulement
  le réseau). Un proxy externe (mode sous-chemin) journalise selon sa propre configuration ; configurez-y la même
  troncature.

```bash
# Caddy : requêtes de la dernière heure qui n’ont pas reçu de réponse 2xx/3xx
docker compose logs --no-log-prefix --since 1h caddy | grep '"logger":"http.log.access"' | grep -v '"status":[23]'
```

## Mise à l'échelle

- **Limité par le GPU** : un processus worker par GPU (`--concurrency=1`, le modèle reste chargé en mémoire). Pour plus de
  débit, davantage de GPU + un worker chacun (`CUDA_VISIBLE_DEVICES`, son propre nom `-n`, éventuellement sa propre file d’attente).
  Un lease par tâche (`lease:<job_id>` dans Redis) garantit qu’une tâche relivrée ne démarre pas une
  seconde fois tant qu’un autre worker la traite encore.
- L’**API** est sans état (sessions dans Redis) → extensible horizontalement derrière Caddy.

## Limites de ressources

Configurables via `.env` (limites cgroup). Elles prennent effet lors de `docker compose up -d` ; les
conteneurs concernés sont alors recréés.

| Variable | Valeur par défaut | Service | Remarque |
|---|---|---|---|
| `API_MEM_LIMIT` | `512M` | api | |
| `API_PIDS_LIMIT` | `256` | api | compte les processus **et** les threads ; `-1` = illimité |
| `WORKER_MEM_LIMIT` | `8G` | worker (CPU) | les modèles restent résidents par taille/langue d’alignement |
| `WORKER_PIDS_LIMIT` | `1024` | worker, worker-gpu | les pools de threads Torch/OpenMP croissent avec le nombre de cœurs |
| `WORKER_GPU_MEM_LIMIT` | `0` (désactivé) | worker-gpu | à activer explicitement, voir ci-dessous |
| `MAINTENANCE_MEM_LIMIT` | `256M` | maintenance | PID fixés à 64 |

Les services permanents de l’infrastructure ont des limites de PID fixes et aucune limite mémoire (section
« Durcissement des conteneurs »).

Si un worker atteint sa limite mémoire, l’OOM killer du noyau met en général fin au processus enfant
Celery. Grâce à `acks_late`/`reject_on_worker_lost`, la tâche est relivrée (elle démarre au bout de deux minutes
au plus, une fois le lease du processus planté expiré) ; après trois interruptions, elle est considérée
comme ayant échoué : « Job wiederholt abgebrochen » (« tâche interrompue à plusieurs reprises »). Choisissez donc des limites
généreuses.

**Mémoire unifiée (DGX Spark / GB10) :** le GPU partage la DRAM du système. D’après des mesures publiées sur
le forum des développeurs NVIDIA, les allocations GPU (`cudaMalloc`) ne sont **pas** comptabilisées dans la limite
cgroup. `WORKER_GPU_MEM_LIMIT` ne limite donc que la part CPU (Python, tampons audio, chargement
des modèles) et ne protège **pas** l’hôte contre l’épuisement de la mémoire GPU. C’est pourquoi cette limite est désactivée par
défaut. Avant de la définir, effectuez des mesures sur le matériel cible pendant qu’aucune tâche n’est en cours :

```bash
docker compose up -d --force-recreate worker-gpu   # cgroup neuf => memory.peak depuis le démarrage
C=$(docker compose ps -q worker-gpu)
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max   # max / 1024
# Lancer une tâche de référence (p. ex. un MP3 de 30 min avec diarisation) et enregistrer en parallèle :
while sleep 2; do docker stats --no-stream --format '{{.MemUsage}} {{.PIDs}}' "$C"; \
  nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader; done | tee /tmp/wx-mem.log
# après la tâche :
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events
```

`memory.peak` (en octets) est le pic côté CPU. Il inclut le cache de pages récupérable et tend donc
à être trop élevé. Recommandation : définir `WORKER_GPU_MEM_LIMIT` ≥ 2 × `memory.peak`, puis répéter la
même tâche ainsi qu’une tâche courte dans une deuxième langue. Résultat attendu : la même durée d’exécution, `oom_kill 0` dans
`memory.events` et `docker inspect -f '{{.State.OOMKilled}}' "$C"` = `false`.
Réinitialisation avec `WORKER_GPU_MEM_LIMIT=0`.

## Durcissement des conteneurs

Tous les services s’exécutent avec `no-new-privileges` et `cap_drop: ALL` (ancre `x-hardened` dans
`docker-compose.yml`). Les images qui démarrent en tant que root ne récupèrent que les capabilities dont leur point d’entrée
a besoin. `backend/tests/test_compose_hardening.py` fige cette matrice.

| Service | Processus | `cap_add` | Rootfs | tmpfs | Limite de PID |
|---|---|---|---|---|---|
| caddy | root | `NET_BIND_SERVICE` | lecture seule | `/tmp` | 512 |
| api | uid 10001 | – | lecture seule | `/tmp` | `API_PIDS_LIMIT` |
| migrate | uid 10001 | – | lecture seule | `/tmp` | – (tâche ponctuelle) |
| maintenance | uid 10001 | – | lecture seule | `/tmp` | 64 |
| worker | uid 10001 | – | lecture seule | `/tmp` | `WORKER_PIDS_LIMIT` |
| worker-gpu | uid 10001 | – | lecture seule, désactivable | `/tmp` | `WORKER_PIDS_LIMIT` |
| frontend | root | – | lecture seule | – | – (tâche ponctuelle) |
| postgres, keycloak-db | root → `postgres` | `CHOWN DAC_OVERRIDE FOWNER SETGID SETUID` | lecture seule | `/var/run/postgresql` | 512 |
| redis | root → `redis` (uid 999) | `CHOWN DAC_OVERRIDE SETGID SETUID` | lecture seule | – | 128 |
| minio | root | – | lecture seule | `/tmp` | 1024 |
| minio-init | root | – | lecture seule | `/tmp` | – (tâche ponctuelle) |
| keycloak | uid 1000 | – | accessible en écriture | – | 1024 |
| prometheus | `nobody` | – | lecture seule | – | 512 |
| pg-backup | root | `DAC_OVERRIDE` | lecture seule | `/tmp`, `/var/tmp` | 128 |

- **Capabilities :** celles de Postgres et de Redis ne sont nécessaires qu’au point d’entrée, tant qu’il s’exécute en tant que
  root. Il vérifie à qui appartient le répertoire de données, ou se l’approprie (`find … -exec chown` ; à partir du deuxième
  démarrage, celui-ci est en `0700`, d’où `DAC_OVERRIDE`), puis change d’utilisateur (`gosu` ou `setpriv`). Les
  serveurs eux-mêmes s’exécutent sans capabilities. `/usr/bin/caddy` porte la capability de fichier
  `cap_net_bind_service` ; sans elle, même le démarrage échoue (`operation not permitted`).
  `pg-backup` conserve `DAC_OVERRIDE` afin que `./backups` reste accessible en écriture même si le répertoire appartient
  à l’exploitant plutôt qu’à root, et afin de pouvoir lire le journal des effacements (uid 10001, `0640`).
  `make restore-probe` accorde en plus `CHOWN`, `SETUID` et `SETGID` uniquement au conteneur ponctuel
  du test (l’instance PostgreSQL jetable s’exécute en tant qu’utilisateur `postgres` ; « Sauvegardes »).
- **Droits sur les fichiers :** sans `DAC_OVERRIDE`, root ne lit que ce qui lui appartient ou ce qui est
  lisible par tous. Les fichiers secrets doivent donc être en `0644`, comme documenté (section « Secrets »), et
  `redis/redis.conf` doit être lisible par tous, car Redis le lit en tant qu’uid 999 (sinon Redis
  s’interrompt avec `can't open config file … Permission denied` ; `chmod 644 redis/redis.conf`, la
  valeur par défaut pour `git clone` avec l’umask `022`). Avec des identifiants vides ou illisibles, MinIO ne
  démarre pas, au lieu de se rabattre sur les identifiants par défaut bien connus.
- **Limites :** les limites de PID comptent les processus et les threads. Les valeurs fixes sont très au-dessus du niveau mesuré
  au repos (Keycloak ≈ 55, MinIO ≈ 15, Caddy ≈ 13, Postgres ≈ 7 plus un processus par
  connexion) ; modifiez-les via `docker-compose.override.yml`. Seuls api, maintenance et les workers
  ont des limites mémoire : l’arrêt de Postgres, Redis, MinIO ou Keycloak par l’OOM killer pèserait plus lourd
  que la protection apportée.
- **Keycloak** conserve un rootfs accessible en écriture : en mode production (`start --optimized`), il ne
  reconstruit plus le serveur à chaque démarrage, mais le fonctionnement avec un rootfs en lecture seule n’a pas encore été testé
  (il écrit sous `/opt/keycloak/data`).

**Mise à jour d’une installation existante :** vérifiez d’abord `stat -c '%a %n' secrets/* redis/redis.conf`
(`644` partout). `docker compose up -d` recrée les services modifiés, et sur un hôte GPU également le
worker (drainez-le d’abord, section « Mises à jour et redémarrages sans perte de tâches »). Redis s’exécute ensuite
en tant qu’uid 999 ; lors de son premier démarrage, son point d’entrée s’approprie, une seule fois, les fichiers de `/data` qui
appartenaient jusque-là à root. Retour arrière : restaurez le `docker-compose.yml` précédent et exécutez
`docker compose up -d` ; Redis s’exécute alors de nouveau en tant que root avec les capabilities par défaut et continue de lire
ses fichiers.

**Worker GPU en lecture seule :** seuls `/models` (HOME, TMPDIR, les caches HF, Torch et XDG,
`CUDA_CACHE_PATH` ; Triton et Matplotlib placent par défaut leurs caches sous HOME) et `/tmp` sont
accessibles en écriture. La CI ne peut pas le vérifier (pas de GPU). Avant la première mise à jour sur l’hôte GPU, testez donc
dans un projet Compose distinct qui ne touche ni aux conteneurs en cours d’exécution ni à leurs volumes :

```bash
nvidia-ctk --version    # 1.20.0 peut échouer à démarrer des conteneurs en lecture seule avec CDI (corrigé dans 1.20.1)
docker compose -p skriptor-ro -f docker-compose.yml run --rm --no-deps worker-gpu python -c \
  "import torch, ctranslate2, whisperx, pyannote.audio; print(torch.cuda.is_available(), ctranslate2.get_cuda_device_count())"
docker compose -p skriptor-ro -f docker-compose.yml down -v
```

Résultat attendu : `True 1` et aucun message `read-only file system`. Si le worker ne démarre pas en lecture seule,
définissez `WORKER_GPU_READ_ONLY=false` dans `.env` et exécutez `docker compose up -d worker-gpu` ; le reste
du durcissement reste actif.

Vérification après la mise à jour :

```bash
docker compose ps                     # tout est running/healthy, pas de boucle de redémarrage
docker compose top redis postgres     # redis-server et postgres ne s’exécutent pas en tant que root
docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' $(docker compose ps -q worker-gpu)   # hôte GPU : true
docker compose logs --since 10m | grep -i -E 'operation not permitted|permission denied|read-only file system'
```

## Mises à jour et redémarrages sans perte de tâches (Drain)

`docker compose up -d` (avec une image ou une configuration modifiée), `stop`, `restart` et
`down` envoient `SIGTERM` aux conteneurs concernés et attendent au plus leur `stop_grace_period`.
Ensuite vient `SIGKILL` (valeur par défaut de Docker : 10 s).

| Service | Délai d’attente | Comportement à la réception de `SIGTERM` |
|---|---|---|
| `worker`, `worker-gpu` | `WORKER_STOP_GRACE_PERIOD` (par défaut `30m`, format du type `90s`, `1h`) | Celery effectue un arrêt à chaud (warm shutdown) : il n’accepte plus de nouvelle tâche, termine celle en cours et s’arrête. Sans tâche en cours, le worker s’arrête immédiatement. Pendant qu’il attend, `up -d` ne démarre aucun des conteneurs recréés, pas même l’API : **indisponibilité jusqu’à la fin de la tâche, au plus pendant le délai d’attente (30 minutes par défaut)** (voir ci-dessous). |
| `api` | 75 s | uvicorn cesse d’accepter de nouvelles connexions. Les requêtes en cours (en particulier les téléversements en mode proxy) peuvent se poursuivre pendant encore 60 s (`UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`). Ensuite, uvicorn les interrompt, et avant de s’arrêter, l’API supprime le fichier de téléversement à moitié écrit (jusqu’à 10 s). De l’arrêt jusqu’au démarrage de la nouvelle API, Caddy répond avec `502`. |
| `maintenance` | 60 s | Une exécution de suppression en cours se termine après l’entrée courante et s’inscrit dans le journal des exécutions ; l’exécution suivante, après le démarrage, reprend la suite. |

**Indisponibilité lors des mises à jour sans drainage :** `docker compose up -d` arrête d’abord tous les conteneurs qu’il
recrée et ne démarre les nouveaux qu’une fois le dernier ancien arrêté. `api` et le worker sont
construits à partir des mêmes sources du backend ; une mise à jour du backend (`make up`, `docker compose up -d --build`)
recrée donc les deux. Si une tâche est en cours à ce moment-là, l’API reste indisponible jusqu’à la fin de la tâche, au plus pendant
`WORKER_STOP_GRACE_PERIOD`, et Caddy répond avec `502` pendant tout ce temps. Tout autre service recréé par
le même appel (comme Caddy avec une nouvelle image, ou des services dont les limites de ressources ont changé)
reste indisponible tout aussi longtemps.

Si le conteneur du worker est arrêté par `SIGKILL` (tâche plus longue que le délai d’attente, `docker kill`, plantage de
l’hôte), sa tâche reste à l’état « En cours » jusqu’à ce que Redis la relivre après le `visibility_timeout` (limite
de temps stricte plus 1 h, soit par défaut environ 7 h 40 min à compter de la livraison) et qu’elle recommence depuis le début, ou jusqu’à ce que le
service de maintenance la termine comme bloquée (voir « Tâches bloquées »). Chacune de ces interruptions consomme l’une des trois
tentatives de livraison ; après la troisième, la tâche échoue avec « Job wiederholt abgebrochen » (« tâche interrompue
à plusieurs reprises »). Après une mise à jour
sans drainage, vérifiez donc `docker compose exec api python -m app.manage stuck-jobs`.

Par conséquent, **drainez le worker avant chaque mise à jour qui le recrée** (étapes 1 et 2 avant
`up -d`). Pendant ce temps, l’API reste joignable et les nouvelles tâches attendent dans la file d’attente. Le worker vide
s’arrête alors immédiatement, et l’API n’est indisponible que pendant le basculement des conteneurs. Drainez également :

- avant de redémarrer l’hôte : à l’arrêt, Docker arrête tous les conteneurs en même temps et ignore
  `depends_on`. Postgres, Redis et MinIO s’arrêtent donc alors que la tâche est encore en cours, et la tâche
  échoue malgré le délai d’attente. De plus, systemd met fin au service Docker après son propre délai d’arrêt
  (souvent 90 s).
- lors de la première mise à jour depuis la version 0.2.0 ou antérieure : un conteneur existant conserve le délai d’attente avec lequel il a été
  créé, soit 10 s pour ces versions.

```bash
W=worker-gpu                                   # profil CPU : W=worker
# Fonction plutôt que variable, pour que cela fonctionne de la même façon dans bash et zsh (macOS) :
cel() { docker compose exec "$W" celery -A app.transcription.celery_app.celery_app "$@"; }
# 1. Cesser d’accepter de nouvelles tâches (s’applique à tous les workers du broker). Les nouvelles tâches restent dans la file d’attente :
cel control cancel_consumer transcription
# 2. Répéter jusqu’à ce qu’aucune tâche ne soit en cours (sortie "- empty -"). L’API reste joignable pendant ce temps :
cel inspect active
# 3. Mettre à jour ou redémarrer comme d’habitude ; un worker recréé lit de nouveau la file d’attente au démarrage :
docker compose up -d --build
# 4. Vérifier que le worker lit de nouveau la file d’attente "transcription" :
cel inspect active_queues
#    Si elle manque (le worker n’a pas été recréé à l’étape 3), l’ajouter de nouveau :
cel control add_consumer transcription
```

Ne mettez pas à jour l’API au préalable avec `docker compose up -d --build api` pour éviter l’indisponibilité :
via la dépendance `migrate`, de nouvelles migrations s’exécuteraient alors que l’ancien worker est encore en train de calculer.

En mode proxy (`STORAGE_PROXY_MODE=true`), les téléversements passent par l’API. Un téléversement en cours retarde
l’arrêt de l’ancienne API de 60 s au plus, puis il est interrompu. Avant l’étape 3,
`docker compose exec api find /var/cache/wx -type f -ls` indique si un téléversement est en cours (sortie vide : aucun).
Même un fichier qui ne change plus peut appartenir à un téléversement en cours : l’API est en train de le transférer vers
MinIO, ou le client marque un temps d’arrêt. Les restes de processus API tués auparavant (`SIGKILL`,
plantage) se reconnaissent à un horodatage loin dans le passé. L’API les supprime à son prochain
démarrage dès qu’ils ont plus de 6 h (« Fichiers temporaires » sous « Minimisation des données : journaux,
journal d’audit, télémétrie ») ; avant cela, ils peuvent être supprimés avec
`docker compose exec api rm /var/cache/wx/<datei>` (ils contiennent de l’audio téléversé).

Pour interrompre volontairement et immédiatement, par exemple en développement : `docker compose down -t 5` ou
`stop -t 5`, ou `WORKER_STOP_GRACE_PERIOD=30s` dans `.env`. Plus de temps pour les téléversements via l’API : dans un
`docker-compose.override.yml`, augmentez ensemble `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` (en secondes) et
`stop_grace_period` pour le service `api`, avec un `stop_grace_period` supérieur d’au moins 15 s.

## Santé / exploitation

```bash
curl -k https://<app>/api/healthz    # Liveness
curl -k https://<app>/api/readyz     # Readiness (Postgres + Redis + MinIO)
docker compose ps                    # état de santé des conteneurs
make logs S=worker                   # journaux du worker (événements de la chaîne de traitement)
```

`/api/readyz` répond avec `503` (`"status": "degraded"`) dès que l’un des services est
indisponible, et n’indique dans `checks`, pour chaque service, que `ok` ou le type d’erreur. Pour MinIO, l’API vérifie
la joignabilité, les identifiants et les deux buckets avec une requête `HEAD` signée par bucket (`BucketMissing` :
`minio-init` ne les a pas créés ; l’utilisateur de service de l’application n’a pas le droit de créer des buckets, exécutez donc
`docker compose run --rm minio-init`). L’établissement de la connexion et la réponse disposent chacun de 2 s, sans nouvelle tentative ;
au plus deux de ces contrôles s’exécutent simultanément.

Contrôles de santé des conteneurs (`docker compose ps`, `docker inspect`) :

| Service | Contrôle |
|---|---|
| `api` | `/api/healthz` (liveness, sans dépendances) |
| `caddy` | Site `:8099` uniquement sur l’interface de bouclage (loopback) du conteneur ; non publié, inaccessible depuis les autres conteneurs. Si vous montez votre propre fichier via `CADDYFILE`, incluez-y ce bloc, sinon `caddy` reste `unhealthy` |
| `minio` | `/minio/health/live` |
| `worker`, `worker-gpu` | Âge de `/tmp/worker-heartbeat` : le worker renouvelle le fichier toutes les 15 s tant qu’il est connecté au broker et que sa boucle principale tourne (y compris pendant une tâche exécutée dans le processus enfant). Plus ancien que 90 s ⇒ `unhealthy`, p. ex. pendant une panne de Redis ; de nouveau `healthy` après la reconnexion. Si un worker termine encore sa tâche pendant son arrêt (arrêt à chaud, « Drain »), il ne renouvelle plus le fichier et peut passer à `unhealthy`, sans conséquence |
| `maintenance` | `python -m app.maintenance --healthcheck` : âge d’un fichier heartbeat dans `/tmp` que le service renouvelle à chaque interrogation et pendant une exécution (« Service de maintenance et exécutions de suppression ») |
| `postgres`, `keycloak-db` | `pg_isready` |
| `redis` | `PING` |
| `keycloak` | `/health/ready` |

Les contrôles de santé ne font qu’afficher l’état : Docker ne redémarre **pas** un conteneur `unhealthy` ;
la supervision doit interroger l’état. Seuls `caddy` (pour `api`) et les services qui dépendent de Postgres,
de Redis et de la base de données Keycloak attendent `service_healthy` ; `minio-init` attend toujours avec sa propre boucle.

**Tâches bloquées :** le message de broker d’une tâche reste non acquitté jusqu’à la fin de la tâche (`acks_late`).
Redis ne le relivre qu’après le `visibility_timeout`, qui dépasse d’une heure la limite de temps stricte
(`MAX_AUDIO_SECONDS` + 40 min), soit environ 7 h 40 min avec la valeur par défaut. Ainsi, une tâche encore
en cours n’entre jamais une seconde fois dans la file d’attente. Mais si un worker est tué (`SIGKILL`, coupure de courant)
ou si une tâche dépasse la limite de temps stricte (Celery acquitte alors le message et met fin au processus),
la tâche reste à l’état « En cours » jusqu’à ce que le broker la relivre ou que le service de maintenance y mette fin après
la limite de temps stricte plus 1 h (voir « Service de maintenance et exécutions de suppression »). D’ici là, elle est décomptée
du quota de l’utilisateur et ne peut pas être annulée. Skriptor détecte plus rapidement ces tâches grâce à l’absence de
lease : le worker le renouvelle toutes les 30 s, de sorte qu’au plus tard 2 min après la défaillance du worker, la
tâche est considérée comme bloquée.

```bash
docker compose exec api python -m app.manage stuck-jobs          # lister ; code de sortie 1 s’il y en a
docker compose exec api python -m app.manage stuck-jobs --fail   # marquer comme ayant échoué
```

`--fail` passe immédiatement le statut à « Échec », avec une remarque indiquant que le worker n’était plus
joignable ; l’utilisateur redémarre ensuite la tâche. Si le broker livre malgré tout l’ancien message plus tard,
le worker l’ignore. Sans Prometheus, l’appel sans `--fail` convient aussi comme contrôle
cron. Mettez à jour l’API et le worker en une seule étape : un worker sans lease (version plus ancienne)
ferait apparaître chaque tâche en cours comme bloquée ; dans ce cas, n’utilisez pas `--fail`.
Avant de redémarrer ou de reconstruire le worker, attendez la fin des tâches en cours : « Mises à jour et redémarrages
sans perte de tâches (Drain) » ou [Drainer le worker](RUNBOOKS.md#drainer-le-worker).

Les migrations s’exécutent automatiquement au démarrage (service `migrate`). Manuellement : `make migrate`.
Avant un retour arrière vers une version plus ancienne, rétrogradez la base de données vers la révision de cette version avec la
**nouvelle** image, et ne démarrez l’ancienne image qu’ensuite, p. ex. pour revenir à 0.3.0 :
`docker compose run --rm migrate alembic downgrade 0007` (la révision `0008` supprime les liens
définis dans l’administration ; 0.3.0 renvoie vers ce qu’indiquent `PRIVACY_URL` et `IMPRINT_URL`),
pour revenir à 0.2.0 : `docker compose run --rm migrate alembic downgrade 0001`. Ce faisant, la révision `0002`
rechiffre les secrets TOTP avec l’ancienne clé ; sans cette étape, le `migrate` de l’ancienne image
ne démarre pas (révision inconnue). La procédure complète se trouve sous « Mises à jour et retour arrière ».

**Authentificateur perdu** (compte local avec 2FA) : `make reset-totp EMAIL=…` (ou
`docker compose exec api python -m app.manage reset-totp --email …`) désactive la 2FA du compte
et écrit l’entrée d’audit `totp_disabled` (`via: cli`). L’utilisateur se connecte ensuite uniquement avec son mot de passe
et configure de nouveau la 2FA dans son compte. Si le compte est verrouillé après des tentatives échouées, exécutez
également `make unlock EMAIL=…`. Les sessions existantes restent valides ; en cas de soupçon d’abus, désactivez le
compte dans l’interface d’administration (cela met fin à toutes les sessions), puis réactivez-le.
