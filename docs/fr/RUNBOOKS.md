[English](../RUNBOOKS.md) · [Deutsch](../de/RUNBOOKS.md) · **Français**

# Procédures d'exploitation

Procédures de maintenance et de traitement des incidents sur une pile en service : [Drainer le worker](#drainer-le-worker),
[Rotation des secrets](#rotation-des-secrets), [Restauration](#restauration), ainsi que les
[Limites d’exploitation](#limites-dexploitation). L’installation et la configuration sont décrites dans
[OPERATIONS.md](OPERATIONS.md), le modèle de sécurité dans [SECURITY.md](SECURITY.md).

## Remarques préliminaires

- Exécutez toutes les commandes dans le répertoire qui contient `docker-compose.yml`, `.env` et
  `secrets/`. Elles utilisent les valeurs par défaut : projet Compose `skriptor` (les volumes
  s’appellent `skriptor_<name>`) et, avec le Keycloak intégré, realm et client `skriptor`.
- Le nom et le rôle de la base de données de l’application (`POSTGRES_DB`, `POSTGRES_USER`) sont
  configurables : `whisperx` par défaut, `skriptor` dans `.env.subpath.example`. Les commandes
  `psql` et `pg_restore` lisent ces deux valeurs via `sh -c` dans l’environnement du conteneur
  `postgres` et fonctionnent donc sans modification dans les deux variantes. Les valeurs actuelles
  s’affichent avec `docker compose exec postgres printenv POSTGRES_USER POSTGRES_DB`.
- Dans le profil `gpu`, le worker s’appelle `worker-gpu` ; dans le profil `cpu`, `worker`. Les
  commandes le désignent par `"$W"` et s’interrompent tant que la variable n’est pas définie ;
  définissez-la une fois par shell :

  ```bash
  W=worker-gpu    # profil cpu : W=worker
  ```

- Les étapes enchaînées avec `&&` ne s’exécutent que si la précédente a réussi. Si une chaîne
  s’interrompt, lisez le message et corrigez la cause avant de continuer.
- Les chemins comme `/api/readyz` sont relatifs à `APP_PUBLIC_URL` ; en mode sous-chemin, ils
  portent donc le préfixe : `https://<host>/skriptor/api/readyz` (préfixe issu de `BASE_PATH`).
- Ne nommez que des services de profils actifs : Compose démarre aussi un service nommé
  explicitement lorsque son profil est désactivé (par exemple `pg-backup` sans le profil `backup`).
- Utilisez `docker compose exec -T` dès que l’entrée ou la sortie est redirigée (`<`, `>`, `|`).

## Drainer le worker

Avant tout arrêt du worker : redémarrage ou reconstruction, mise à jour, rotation d’un secret avec
redémarrage du worker, `docker compose down`, mise à jour de Docker, redémarrage de l’hôte.

À la réception de `SIGTERM`, Celery termine encore la tâche en cours (arrêt à chaud, ou warm shutdown). Compose
l’attend au maximum pendant `WORKER_STOP_GRACE_PERIOD` (30 min par défaut), puis met fin au worker de force ;
d’ici là, `docker compose up -d` ne démarre pas non plus les autres conteneurs recréés, l’API reste
donc indisponible (OPERATIONS.md, « Mises à jour et redémarrages sans perte de tâches (Drain) »).
Un redémarrage de l’hôte ou une mise à jour de Docker n’attend pas aussi longtemps. Une tâche
interrompue de force conserve alors le statut « En cours » jusqu’à ce que le broker la relivre après
le `visibility_timeout` (limite de temps stricte plus 1 h, environ 7 h 40 min par défaut) et
qu’elle reprenne depuis le début, ou jusqu’à ce qu’elle soit terminée comme bloquée
(OPERATIONS.md, « Tâches bloquées ») ; après trois interruptions, elle est considérée comme ayant
échoué : « Job wiederholt abgebrochen » (« tâche interrompue à plusieurs reprises »).

```bash
# 1. Ne plus démarrer de nouvelles tâches (les nouvelles tâches attendent dans la file d’attente) :
docker compose exec api celery -A app.transcription.celery_app.celery_app control cancel_consumer transcription
# 2. Attendre qu’aucune tâche ne soit plus en cours (sortie « - empty - ») ; répéter la commande pour vérifier :
docker compose exec api celery -A app.transcription.celery_app.celery_app inspect active
# 3. Maintenance, p. ex. recréer le worker ; un worker nouvellement démarré accepte de nouveau des tâches :
docker compose up -d --force-recreate "${W:?set W, see Preliminary notes}"
```

Sans redémarrage (maintenance annulée), le worker se remet à accepter des tâches avec la commande suivante :

```bash
docker compose exec api celery -A app.transcription.celery_app.celery_app control add_consumer transcription
```

- Les commandes s’exécutent dans le conteneur `api` : son application Celery fonctionne sans la
  pile ML et atteint le worker via Redis.
- Les téléversements et la création de tâches restent possibles ; les nouvelles tâches affichent
  « En file d’attente » et s’exécutent l’une après l’autre une fois la maintenance terminée. La file
  d’attente survit aussi à un redémarrage de Redis ou de l’hôte (AOF dans `redisdata`).
- L’étape 2 dure au plus jusqu’à la limite de temps stricte de la tâche en cours (40 min au-delà de
  `MAX_AUDIO_SECONDS`, 6 h 40 min par défaut), le plus souvent quelques minutes seulement (GPU :
  ~12× plus vite que le temps réel, [GPU.md](GPU.md)).
- Contre-vérification dans la base de données : si elle signale des tâches au statut `running`
  alors que `inspect active` est vide, elles proviennent d’une interruption forcée antérieure.
  `stuck-jobs` liste celles dont le worker ne détient plus le lease (bail) ; `--fail` les passe au
  statut « Échec » :

  ```bash
  docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
    -c "SELECT id, started_at FROM jobs WHERE status = 'running';"
  docker compose exec api python -m app.manage stuck-jobs
  ```

- Avant d’arrêter toute la pile, choisissez en outre une période creuse : en mode proxy, les
  téléversements transitent par l’API et seraient sinon interrompus.

## Rotation des secrets

Chaque service ne lit ses secrets qu’au démarrage, et Compose ne remarque pas de lui-même les
fichiers modifiés sous `secrets/`. Procédure de base :

1. Si la rotation redémarre le worker : commencez par [drainer le worker](#drainer-le-worker).
2. Mettez l’ancien fichier de côté et générez-en un nouveau. `make secrets` ne crée que les
   fichiers manquants, dans le même format et avec les mêmes droits qu’au premier démarrage.
   Parmi les mots de passe de l’administrateur Keycloak, de l’administrateur initial et des
   utilisateurs de démonstration, il n’affiche dans le terminal que ceux qu’il vient de créer,
   donc tout au plus celui que vous renouvelez (ne l’exécutez pas pendant un partage d’écran) ;
   pour les autres, il indique seulement leur fichier.

   ```bash
   S=redis_password    # nom du fichier secret
   mv "secrets/$S" "secrets/$S.old" && make secrets
   ```

3. Lorsque le tableau l’exige, modifiez la contrepartie (rôle de base de données, client dans
   l’IdP).
4. Recréez les services indiqués dans le tableau : `docker compose up -d --force-recreate …`.
5. Vérifiez (`docker compose ps`, `/api/readyz`, connexion, une tâche courte), puis supprimez
   `secrets/$S.old`. Jusque-là, vous pouvez revenir en arrière par le même chemin : redonner au
   fichier son ancien nom, rétablir la contrepartie, recréer les services.

`migrate` lit également les secrets de l’application, mais ne s’exécute que lors du `up` et n’a
pas besoin d’être recréé séparément.

| Secret | Recréer | Remarques |
|---|---|---|
| `postgres_password` | `api maintenance "$W"` (profil `backup` : + `pg-backup`) | Modifiez d’abord le rôle dans la base de données, voir ci-dessous. Avec `POSTGRES_APP_USER`, seuls `migrate` et `pg-backup` utilisent ce mot de passe ; recréer les autres ne pose aucun problème. |
| `postgres_app_password` | `api maintenance "$W"` | Fichier distinct uniquement avec `POSTGRES_APP_USER` (sinon, c’est `postgres_password`). Avant le redémarrage, exécutez `docker compose run --rm migrate` : il définit le nouveau mot de passe du rôle (OPERATIONS.md, « Rôle de base de données restreint »). |
| `redis_password` | `redis api maintenance "$W"` | Les sessions et la file d’attente sont conservées (AOF). |
| `minio_access_key`, `minio_secret_key` | `minio minio-init` | Identifiants root ; seuls `minio` et `minio-init` les utilisent. Toujours les deux. Les objets, les règles de cycle de vie et l’utilisateur de service sont conservés ; MinIO reprend les identifiants depuis l’environnement à chaque démarrage. |
| `minio_app_access_key`, `minio_app_secret_key` | d’abord `docker compose run --rm minio-init`, puis `api maintenance "$W"` (profil `backup` : + `pg-backup`) | Utilisateur de service de l’application ; procédure, nouvelle clé d’accès et compromission : OPERATIONS.md, « Secrets ». Les URL présignées déjà émises (mode multi-hôte) deviennent invalides. |
| `kc_db_password` | `keycloak` (profil `backup` : + `pg-backup`) | Modifiez d’abord le rôle dans `keycloak-db`, voir ci-dessous. |
| `oidc_client_secret` | `api` | Régénérez-le d’abord sur le client dans l’IdP, voir ci-dessous. |
| `app_secret_key` | `api maintenance "$W"` | Uniquement en cas de compromission, voir ci-dessous. Le worker en a besoin pour les suppressions de compte (`email_ref`). |
| `hf_token` | `"$W"` | Ou `HF_TOKEN` dans `.env`, voir ci-dessous. |
| `smtp_password` | `api "$W"` | Ou `SMTP_PASSWORD` dans `.env`, voir ci-dessous. |
| `keycloak_admin_password` | — | N’a d’effet qu’au premier démarrage de Keycloak (administrateur du realm `master`) ; ensuite, modifiez le mot de passe dans la console d’administration. |
| `bootstrap_admin_password` | — | N’a d’effet que tant qu’il n’existe encore aucun utilisateur ; les utilisateurs modifient leur mot de passe dans l’application. |
| `keycloak_demo_password` | — | N’a d’effet qu’à la première importation du realm ; modifiez les mots de passe des utilisateurs de démonstration dans Keycloak. Ne videz pas le fichier : s’il est vide (ou si `oidc_client_secret` l’est), `keycloak` ne démarre pas. |

### Mots de passe des bases de données

`POSTGRES_PASSWORD_FILE` n’a d’effet que lors de l’initialisation d’un répertoire de données vide ;
sur un volume existant, vous modifiez le rôle. Drainez d’abord le worker. Dans le conteneur, `psql`
se connecte localement sans mot de passe ; le nouveau mot de passe est transmis par l’entrée
standard, et non sur la ligne de commande. La chaîne ne définit qu’un mot de passe non vide (un mot
de passe vide supprime celui du rôle dans Postgres) et ne recrée les services que si `psql` l’a
défini :

```bash
: "${W:?set W, see Preliminary notes}" \
  && mv secrets/postgres_password secrets/postgres_password.old && make secrets \
  && [ -s secrets/postgres_password ] \
  && printf "ALTER ROLE CURRENT_USER PASSWORD '%s';\n" "$(cat secrets/postgres_password)" \
  | docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1' \
  && docker compose up -d --force-recreate api maintenance "$W"    # profil backup : également pg-backup
```

Entre `ALTER ROLE` et le redémarrage, les nouvelles connexions avec l’ancien mot de passe échouent
(celles déjà ouvertes restent valides) ; la chaîne maintient cet intervalle bref. Il en va de
même pour la base de données du Keycloak intégré ; pendant le redémarrage de Keycloak (environ une
minute), aucune connexion SSO n’est possible :

```bash
mv secrets/kc_db_password secrets/kc_db_password.old && make secrets \
  && [ -s secrets/kc_db_password ] \
  && printf "ALTER ROLE keycloak PASSWORD '%s';\n" "$(cat secrets/kc_db_password)" \
  | docker compose exec -T keycloak-db psql -U keycloak -d keycloak -v ON_ERROR_STOP=1 \
  && docker compose up -d --force-recreate keycloak    # profil backup : également pg-backup
```

### Secret client OIDC

Entre la régénération dans l’IdP et le redémarrage de l’API, les connexions SSO échouent, et les
sessions SSO ouvertes prennent fin au prochain rafraîchissement du jeton (les utilisateurs se
reconnectent). Les comptes locaux ne sont pas concernés. Exécutez donc les étapes immédiatement
l’une après l’autre.

**Keycloak externe ou autre IdP :** générez un nouveau secret sur le client `OIDC_CLIENT_ID`
(Keycloak : console d’administration → *Clients* → client → *Credentials* → *Regenerate*) et
saisissez-le de façon qu’il n’apparaisse pas dans l’historique du shell :

```bash
read -rs S    # coller le nouveau secret, Entrée
[ -n "$S" ] && mv secrets/oidc_client_secret secrets/oidc_client_secret.old \
  && printf '%s' "$S" > secrets/oidc_client_secret && chmod 644 secrets/oidc_client_secret \
  && docker compose up -d --force-recreate api
unset S
```

**Keycloak intégré :** le bloc demande le mot de passe de l’administrateur Keycloak ; le nouveau
secret parvient à l’hôte par un fichier dans le conteneur, et non par l’écran. Si l’administrateur
initial a été renommé ou remplacé par un administrateur permanent, passez le nom de celui-ci à
`--user` au lieu de `"$KC_BOOTSTRAP_ADMIN_USERNAME"`.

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

Si une étape échoue (par exemple la connexion de `kcadm`), `secrets/oidc_client_secret` reste
inchangé. Si l’échec ne survient qu’après `create …/client-secret`, le nouveau secret est déjà en
vigueur dans Keycloak : relevez-le dans la console d’administration et saisissez-le comme pour le
Keycloak externe.

### Jeton HF et mot de passe SMTP

Tous deux se trouvent soit dans `.env` (`HF_TOKEN`, `SMTP_PASSWORD` ; une valeur non vide à cet
endroit est prioritaire), soit respectivement dans `secrets/hf_token` ou `secrets/smtp_password`
(laissez-les alors vides dans `.env` ; OPERATIONS.md, « Secrets »). Saisissez la nouvelle valeur au
même endroit (Hugging Face : un jeton avec droit de lecture et accès aux modèles pyannote), drainez
le worker et recréez les services qui l’utilisent : le jeton n’est utilisé que par le worker, le
mot de passe SMTP par le worker et l’API.

```bash
docker compose up -d --force-recreate api "${W:?set W, see Preliminary notes}"
```

Testez une tâche courte avec reconnaissance des locuteurs, ou vérifiez l’envoi des e-mails dans le
journal du worker ; ensuite seulement, révoquez l’ancien jeton ou désactivez l’ancien mot de passe.

### app_secret_key (uniquement en cas d'urgence)

À partir de `app_secret_key`, l’application dérive les clés des jetons CSRF, des secrets 2FA
stockés et des références pseudonymes aux adresses e-mail (`email_ref`) dans le journal d’audit et
dans les verrouillages de compte ; les identifiants de session et les hachages de mots de passe
n’en dépendent pas. Une nouvelle clé invalide donc les jetons CSRF de toutes les sessions ouvertes
(les requêtes d’écriture et la déconnexion échouent avec `403`) et rend illisibles les secrets 2FA
stockés (la connexion de ces comptes se termine par une erreur serveur). Pour une adresse donnée,
`make audit-ref` ne trouve alors plus que les entrées créées depuis la rotation, et les
verrouillages en cours sont levés. Le rechiffrement n’est pas prévu, et après une compromission,
les secrets 2FA sont de toute façon considérés comme exposés. Par conséquent : terminez d’abord les
investigations en cours avec `make audit-ref`, [drainez](#drainer-le-worker) le worker, désactivez
la 2FA pour tous les comptes, mettez fin à toutes les sessions, puis remplacez la clé.

```bash
# Après le drainage ; aucune connexion, exécution de suppression ni tâche pendant le changement :
docker compose stop api maintenance "${W:?set W, see Preliminary notes}"
# Noter les comptes avec 2FA ; ils reconfigurent ensuite la 2FA :
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
  -c "SELECT email FROM users WHERE totp_enabled;"
# Désactiver la 2FA, mettre fin à toutes les sessions (FLUSHDB et KEYS sont désactivés dans redis/redis.conf),
# remplacer la clé, démarrer api, le service de maintenance et le worker avec la nouvelle clé :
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

Supprimez ensuite `secrets/app_secret_key.old` ; tous les utilisateurs se reconnectent.
Contrairement à `make reset-totp`, la réinitialisation SQL n’écrit aucune entrée d’audit :
consignez donc la rotation dans le registre d’exploitation. Le worker a besoin de la clé pour les
suppressions de compte (`email_ref`) : lorsque la dernière tâche d’un compte en cours de
suppression se termine, le worker achève la suppression et retrouve les entrées d’audit et le
verrouillage de ce compte grâce à l’`email_ref`. Avec l’ancienne clé, il ne trouverait pas ceux
créés sous la nouvelle ; c’est pourquoi il redémarre ici avec api et le service de maintenance (il
accepte ensuite de nouveau des tâches). Un dump antérieur à la rotation contient des secrets 2FA
chiffrés avec l’ancienne clé ; après l’avoir restauré, exécutez le même `UPDATE users …`.

## Restauration

### Emplacement des données

| Volume / chemin | Contenu | Conséquence d’une perte | Sauvegardé par |
|---|---|---|---|
| `pgdata` | Base de données de l’application : comptes, hachages de mots de passe, secrets 2FA (chiffrés), tâches, journal d’audit, paramètres d’exécution, journal des effacements | tous les comptes et toutes les données des tâches | profil `backup` |
| `miniodata` | médias téléversés (bucket `uploads`) et transcriptions (`transcripts`) | résultats et téléversements pas encore traités | transcriptions : profil `backup` ; téléversements : non sauvegardés (nécessaires seulement jusqu’à la fin de la tâche) |
| `kcdata` | uniquement avec le profil `keycloak` : realms, comptes SSO, secret client | comptes et paramètres SSO | profil `backup` avec `BACKUP_KEYCLOAK_DB=true`, sinon un dump, voir ci-dessous |
| `erasurejournal` | journal des effacements du service de maintenance (UUID des comptes et des tâches supprimés) | à elle seule, aucune (le service réécrit le fichier à partir de la table) ; avec `pgdata` : les suppressions intervenues depuis le dump ne peuvent plus être rejouées qu’à partir d’une copie | copie `backups/erasure-journal.jsonl` (profil `backup`) |
| `redisdata` | sessions, file d’attente, compteurs de verrouillage et de limitation de débit (AOF) | les utilisateurs se reconnectent ; les tâches non terminées restent bloquées (voir ci-dessous) | inutile |
| `modelcache` | modèles Whisper, d’alignement et pyannote, cache JIT CUDA | nouveau téléchargement lors de la première tâche (plusieurs GB) | inutile |
| `caddy_data` | CA interne et certificats, ou compte ACME | nouvelle CA interne (quiconque lui faisait confiance doit faire confiance à la nouvelle) ; ACME émet de nouveaux certificats | facultatif |
| `caddy_config`, `spa_dist`, `apicache` | données d’exécution de Caddy, SPA construite, stockage temporaire des téléversements en mode proxy | aucune, ils sont régénérés | inutile |
| `./secrets/`, `.env` | identifiants, configuration | Sans la `app_secret_key` correspondante, les secrets 2FA d’un dump sont illisibles. | conserver séparément des sauvegardes, sous forme chiffrée |
| `./backups/` | jeux du profil `backup` (chiffrés avec age), copie du journal des effacements | — | copier sur un autre hôte ; conserver la clé privée age séparément de ceux-ci |
| `./backups-pre-update/`, `./backups-keycloak/` | dumps non chiffrés : respectivement bases de données de l’application et de Keycloak avant une mise à jour, et base de données Keycloak | — | ne conserver que brièvement ; s’ils quittent l’hôte, les chiffrer vous-même |

### Base de données de l'application

La restauration des jeux chiffrés du profil `backup` (`backups/whisperx-<timestamp>.dump.age` avec
la base de données Keycloak et les transcriptions) est décrite dans [OPERATIONS.md](OPERATIONS.md),
« Sauvegardes » → « Restauration », avec un test de restauration et le rejeu des suppressions. La
chaîne ci-dessous s’applique aux dumps **non chiffrés** au format `pg_dump -F c` : le dump de
l’application antérieur à une mise à jour (`backups-pre-update/<timestamp>-app.dump`), vos propres
dumps et les fichiers `backups/whisperx-*.dump` des anciennes versions. Ils peuvent être restaurés
avec la même version ou une version plus récente : `migrate` met à niveau un schéma plus ancien. Un
dump d’une version plus récente ne convient pas à des images plus anciennes (`migrate` ne connaît
pas sa révision). Les tâches en cours sont perdues lors de la restauration ; si vous en avez le
temps, [drainez](#drainer-le-worker) d’abord le worker. Avant toute chose, tant que la base de
données est encore lisible, exportez le journal des effacements. La chaîne arrête ensuite api, le
service de maintenance et le worker, vérifie le dump, et seulement alors recrée la base de
données, la met à niveau vers le schéma actuel et marque les tâches non terminées comme ayant
échoué :

```bash
ls -1t backups-pre-update/*-app.dump backups/*.dump 2>/dev/null | head -n 3    # dumps les plus récents
DUMP=backups-pre-update/20261203-020000-app.dump        # indiquer le dump choisi
EXPORT=backups/erasure-export-$(date +%Y%m%d-%H%M%S).jsonl
make erasure-export FILE="$EXPORT"    # sauvegarder le journal des effacements ; échoue si la base de données est perdue
# Profil backup : arrêter aussi pg-backup dans la ligne suivante (sinon il écrirait un jeu incomplet).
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

La dernière instruction marque comme ayant échoué les tâches non terminées dans le dump : il
n’existe plus d’entrée correspondante pour elles dans la file d’attente. Ensuite, toujours sans le
service de maintenance, vérifiez la conservation de la base de données restaurée et rejouez les
suppressions intervenues depuis le dump (compter d’abord, puis exécuter ; OPERATIONS.md,
« Sauvegardes » → « Restauration », étapes 7 et 8), mettez fin à toutes les sessions et démarrez
la pile :

```bash
docker compose run --rm --no-deps maintenance python -m app.manage retention preview
make erasure-replay DRY_RUN=1
make erasure-replay FILE="$EXPORT"    # si l’export était vide (base de données perdue) : sans FILE
docker compose exec -T redis sh -c 'export REDISCLI_AUTH="$(cat /run/secrets/redis_password)"
  for p in "sess:*" "usess:*"; do
    redis-cli -n 0 --scan --pattern "$p" | xargs -r -n 500 redis-cli -n 0 unlink >/dev/null
  done'
docker compose up -d
docker compose exec api python -m app.manage list-users
```

- La base de données est recréée au lieu d’être écrasée avec `pg_restore --clean` : il ne reste
  ainsi aucune table d’une version plus récente sur laquelle `migrate` échouerait ensuite, et
  `WITH (FORCE)` ferme les connexions oubliées. Avec un rôle de base de données restreint
  (`POSTGRES_APP_USER`) et un dump provenant d’un autre cluster, passez aussi `--no-privileges` à
  `pg_restore` ; `migrate` attribue de nouveau les droits du rôle (OPERATIONS.md, « Rôle de base de
  données restreint »).
- Si Postgres ne démarre plus à cause d’un volume endommagé : `docker compose rm -sf postgres` et
  `docker volume rm skriptor_pgdata` (supprime définitivement les données), puis
  `docker compose up -d postgres` crée une base de données vide ; procédez ensuite comme ci-dessus.
- Tout ce qui est postérieur au dump est perdu : nouveaux comptes et nouvelles tâches, changements
  de mot de passe et de rôle, configurations 2FA, désactivations, approbations en mode pilote et
  durées de conservation modifiées. Refaites les modifications touchant à la sécurité
  (comptes désactivés, mots de passe modifiés, droits d’administrateur retirés, demandes
  d’approbation refusées) immédiatement après le démarrage.
- Les comptes et les tâches supprimés après le dump réapparaissent avec lui ; le rejeu des
  suppressions ci-dessus les supprime de nouveau. Si vous restaurez le dump pour annuler une
  suppression accidentelle, retirez d’abord le compte ou la tâche du journal
  (`make erasure-forget`, OPERATIONS.md, « Sauvegardes » → « Restauration »).
- Les sessions dans Redis survivent à la restauration. Sans le bloc Redis ci-dessus, les sessions
  ouvertes retrouveraient immédiatement les droits issus du dump, par exemple un rôle
  d’administrateur retiré entre-temps. Ensuite, pour les comptes SSO, l’IdP vérifie la nouvelle
  connexion ; pour les comptes locaux, la seule parade consiste à refaire les modifications touchant à
  la sécurité juste après le démarrage (voir « Tout ce qui est postérieur au dump est
  perdu » ci-dessus).
- Les transcriptions des tâches créées après le dump restent dans MinIO, mais sans entrée dans la
  base de données ; le service de maintenance les supprime en tant qu’objets orphelins (s’il y en a
  un nombre inhabituellement élevé, seulement après confirmation, OPERATIONS.md, « Sauvegardes » →
  « Restauration », étape 9). À l’inverse, les téléchargements de tâches du dump dont les fichiers
  ont été supprimés entre-temps renvoient `410 Gone`.
- Les secrets 2FA du dump nécessitent la `app_secret_key` en vigueur au moment du dump.

### Base de données Keycloak

Uniquement avec le profil `keycloak`. Avec le profil `backup` et `BACKUP_KEYCLOAK_DB=true`, elle
est contenue, chiffrée, dans chaque jeu (restauration : OPERATIONS.md, « Sauvegardes » →
« Restauration », étape 4). Sinon, effectuez un dump, p. ex. quotidiennement via le cron de l’hôte
(exécutez-le dans le répertoire du projet ; dans la crontab, écrivez `%` sous la forme `\%`), et
supprimez vous-même les anciens dumps. Les dumps vont dans un répertoire dédié : `./backups/` ne
devrait contenir que des jeux chiffrés, et sous Linux, Docker le crée pour `pg-backup` avec le
propriétaire `root`.

```bash
mkdir -p -m 700 backups-keycloak
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > "backups-keycloak/keycloak-$(date +%F).dump"
```

Restaurez avec la même version de Keycloak ou une version plus récente (une version plus ancienne
échoue sur le schéma migré, voir OPERATIONS.md, « Épinglage des images ») :

```bash
KCDUMP=backups-keycloak/keycloak-2026-12-03.dump        # indiquer le dump choisi
docker compose stop keycloak \
  && docker compose exec -T keycloak-db pg_restore --list < "$KCDUMP" > /dev/null \
  && docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
       -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak' \
  && docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < "$KCDUMP" \
  && docker compose up -d keycloak
```

Le secret client est alors celui du dump et doit correspondre à `secrets/oidc_client_secret`.

### Perte totale

1. Extrayez la même version (checkout) et restaurez `.env` et `secrets/` depuis la sauvegarde
   séparée, **avant** `make secrets` ou `make up` : les deux régénèrent les secrets manquants, et
   une nouvelle `app_secret_key` ne correspond pas au dump. Récupérez `./backups` depuis la copie
   hors site.
2. Construisez les images, ou chargez une image GPU sauvegardée (voir
   [Limites d’exploitation](#limites-dexploitation)).
3. Démarrez uniquement les bases de données et MinIO ; `minio-init` crée au passage les buckets et
   l’utilisateur de service :

   ```bash
   docker compose up -d postgres minio-init    # profil keycloak : également keycloak-db
   ```

4. Restaurez : un jeu du profil `backup` en suivant OPERATIONS.md, « Sauvegardes » →
   « Restauration », étapes 3 à 6 (base de données de l’application, base de données Keycloak,
   transcriptions, tâches ouvertes), sinon des dumps non chiffrés avec les chaînes ci-dessus ; dans
   chaque cas, sautez le bloc qui suit (mettre fin aux sessions, démarrer la pile) : Redis est vide,
   et la pile ne démarre qu’à l’étape 6. Sans le profil `backup`, les transcriptions ne peuvent être
   récupérées qu’à partir de votre propre sauvegarde MinIO, et cela doit se faire avant l’étape 6 ;
   sinon, les téléchargements des tâches restaurées ne fonctionnent pas.
5. Rejouez les suppressions : le volume `erasurejournal` a été perdu avec l’hôte, utilisez donc la
   copie issue de la sauvegarde ; comptez d’abord, puis exécutez :
   `make erasure-replay FILE=backups/erasure-journal.jsonl DRY_RUN=1`, puis sans `DRY_RUN`.
6. `docker compose up -d`, puis vérifiez : `docker compose ps`, `/api/readyz`, connexion locale et
   via SSO, une tâche courte.

Exercez-vous régulièrement à la restauration sur un système de test (pour les jeux, également
`make restore-probe`) : c’est seulement ainsi que vous pouvez être sûr que sauvegardes, clés,
secrets et procédure concordent.

## Limites d'exploitation

Skriptor est une **pile à nœud unique** : chaque service s’exécute en une seule instance, sans
réplication ni basculement automatique ; une maintenance de l’hôte équivaut à une panne. Après un
plantage ou un redémarrage de l’hôte, les conteneurs démarrent d’eux-mêmes
(`restart: unless-stopped`).

### Pannes

| Composant en panne | Conséquence |
|---|---|
| Hôte ou Docker | tout ; une tâche en cours est interrompue comme décrit dans [Drainer le worker](#drainer-le-worker) |
| `caddy` ou le proxy externe | l’accès depuis l’extérieur ; le worker continue de traiter les tâches en cours et en attente |
| `api` | l’interface web et l’API ; le worker continue d’écouler les tâches en cours et en attente |
| `maintenance` | les exécutions de suppression, l’achèvement des suppressions de compte en attente, la clôture des tâches bloquées et les règles de cycle de vie sont suspendus ; après le redémarrage, le service les rattrape |
| `postgres` | la connexion et tous les appels à l’API, `/api/readyz` renvoie `503` ; les tâches en cours peuvent échouer |
| `redis` | la connexion et tous les appels authentifiés, `/api/readyz` renvoie `503`. Après le redémarrage, les sessions et la file d’attente sont rétablies (AOF, perte d’environ 1 s au plus) |
| `minio` | le téléversement, le téléchargement et le traitement (les tâches échouent), `/api/readyz` renvoie `503` |
| Worker | uniquement le traitement : les tâches attendent dans la file d’attente, puis s’exécutent l’une après l’autre |
| `keycloak` ou IdP externe | la connexion SSO ; les sessions SSO ouvertes reçoivent des erreurs serveur à partir du prochain rafraîchissement du jeton (valeur par défaut de Keycloak : 5 min) jusqu’au retour de l’IdP ; les comptes locaux ne sont pas concernés |
| `pg-backup` | les nouveaux jeux ; le conteneur passe à l’état `unhealthy` au prochain contrôle de santé, le journal affiche `BACKUP FAILED` |

### Objectifs de reprise

Valeurs indicatives ; l’exploitant fixe les objectifs et les vérifie par un test de restauration.

- **RPO de la base de données de l’application et des transcriptions :** au plus
  `BACKUP_INTERVAL_SECONDS` (24 h par défaut), uniquement avec le profil `backup` et seulement si
  les jeux survivent à la perte de l’hôte (copiez-les régulièrement ailleurs, conservez la clé
  privée age séparément). Les `BACKUP_KEEP` jeux les plus récents sont conservés.
- **RPO de la base de données Keycloak :** identique avec `BACKUP_KEYCLOAK_DB=true`, sinon
  l’intervalle de vos propres dumps (voir [Restauration](#restauration)).
- Les **enregistrements sources** (bucket `uploads`) ne sont pas sauvegardés : pour les tâches qui
  n’étaient pas encore terminées au moment de la perte, les utilisateurs téléversent de nouveau les
  fichiers.
- **Redis** n’est pas sauvegardé : une perte entraîne celle des sessions et de la file d’attente ;
  marquez alors les tâches non terminées comme ayant échoué, comme après une restauration.
- **RTO :** manuel, généralement plusieurs heures : hôte avec Docker (pour le worker GPU, y compris
  le pilote NVIDIA et le Container Toolkit), images, restauration, téléchargement des modèles lors
  de la première tâche. C’est la reconstruction de l’image GPU qui prend le plus de temps
  (CTranslate2 est compilé à partir des sources) ; une image sauvegardée l’évite :

  ```bash
  docker image ls skriptor/worker-gpu                                 # relever le tag (IMAGE_TAG)
  TAG=0.3.0
  docker image save "skriptor/worker-gpu:$TAG" | gzip > "worker-gpu-$TAG.tar.gz"
  gunzip -c "worker-gpu-$TAG.tar.gz" | docker image load             # sur le nouvel hôte
  ```

  Sur le nouvel hôte, ne construisez ensuite que les autres images construites localement
  (`docker compose build api frontend`, selon les profils également `keycloak` ou `pg-backup`) et
  démarrez avec `docker compose up -d --no-build` : un `up` sans `--no-build` reconstruit aussi
  l’image GPU chargée (`pull_policy: build`, OPERATIONS.md, « Épinglage des images »).

### Débit et capacité

- **Un worker, une tâche à la fois** (`--concurrency=1`) : les tâches s’exécutent strictement l’une
  après l’autre, et le temps d’attente augmente avec la file d’attente. Sur le GPU (GB10), ~12× plus
  vite que le temps réel ([GPU.md](GPU.md)) ; sur le CPU, plusieurs fois plus lentement. Un débit plus
  élevé n’est possible qu’avec des GPU et des workers supplémentaires (OPERATIONS.md, « Mise à l’échelle »).
- **Par fichier :** `MAX_UPLOAD_BYTES` (5 GiB par défaut) et `MAX_AUDIO_SECONDS` (6 h par défaut).
  Une tâche subit une interruption souple 30 min au-delà de `MAX_AUDIO_SECONDS` après son démarrage,
  et une interruption stricte 40 min au-delà.
- **Par utilisateur** (hors administrateurs) : `MAX_ACTIVE_JOBS_PER_USER`, `UPLOAD_RATE_PER_HOUR`,
  `JOB_RATE_PER_HOUR`, `USER_MAX_BATCH_SIZE`. L’espace de stockage par utilisateur et les
  téléversements simultanés ne sont pas limités.
- **Espace disque :** MinIO conserve les téléversements et les transcriptions jusqu’à leur
  expiration, `apicache` chaque téléversement en mode proxy en cours dans son intégralité,
  `modelcache` les modèles (plusieurs GB), `./backups/` les jeux (`BACKUP_KEEP` par type, jusqu’à
  deux fois plus en cas de pannes partielles persistantes). À chaque exécution, `pg-backup` copie le
  bucket `transcripts` dans sa mémoire vive (tmpfs). Un disque plein fait échouer les téléversements
  et les sauvegardes ; il n’existe aucun avertissement concernant l’espace disque.
- **Surveillance :** tous les services permanents sauf Prometheus disposent de contrôles de santé,
  et `/api/readyz` vérifie Postgres, Redis et MinIO. Toutefois, Docker ne redémarre pas un conteneur
  `unhealthy`, et il n’y a pas d’Alertmanager : les règles d’alerte du profil `observability` ne
  sont affichées que par Prometheus lui-même (OPERATIONS.md, « Observabilité »). Vérifiez
  régulièrement :

  ```bash
  docker compose ps                                                   # STATUS: (healthy)
  curl -k "https://<app>/api/readyz"              # mode sous-chemin : https://<host>/skriptor/api/readyz
  docker compose logs --since 24h pg-backup | grep 'BACKUP FAILED'    # profil backup
  docker compose exec api python -m app.manage stuck-jobs             # tâches bloquées
  df -h /var/lib/docker                                               # répertoire de données de Docker
  ```

### Volontairement non prévu

- **Haute disponibilité** (voir ci-dessus).
- **Codes de récupération pour la 2FA :** en cas de perte d’un authentificateur, un administrateur
  disposant d’un accès shell désactive la 2FA, `make reset-totp EMAIL=…` (OPERATIONS.md,
  « Santé / exploitation »).
- **Recyclage des processus dans le worker :** le processus enfant Celery persiste afin que le
  modèle reste chargé. Si la mémoire du worker augmente au fil des semaines (`docker stats`),
  redémarrez-le pendant une période creuse, après l’avoir [drainé](#drainer-le-worker).
- **Images préconstruites :** aucune image n’est publiée ; toutes, y compris l’image GPU, sont
  construites avec `docker compose build` sur votre propre hôte.
- Les **textes d’erreur de l’API** n’existent qu’en allemand ; l’interface web en anglais les
  affiche sans traduction.
