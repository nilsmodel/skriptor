[English](../SECURITY.md) · [Deutsch](../de/SECURITY.md) · **Français**

# Concept de sécurité

Concept de sécurité de **Skriptor** (état de l’art, 2026). Cette vue d’ensemble rattache les mesures
de sécurité à leur implémentation ; les limites sont énumérées sous « Limitations connues ».

## Authentification et sessions (modèle BFF)

- **Sessions serveur opaques** dans Redis ; comme preuve de session, le navigateur ne détient qu’un
  identifiant de session aléatoire (256 bits) dans `__Host-sid` (`HttpOnly`, `Secure`,
  `SameSite=Lax`, `Path=/`, sans `Domain`), plus le cookie CSRF et, pendant la connexion SSO, un
  cookie d’état. En mode sous-chemin (`BASE_PATH`), `__Host-` n’est pas possible : on y utilise
  `wx_sid`, `wx_csrf`, `wx_oidc_state` avec `Path=<BASE_PATH>`. Expiration pour inactivité 8 h
  (glissante), expiration absolue 24 h. Les jetons d’accès et d’actualisation OIDC sont conservés
  **exclusivement côté serveur** ; le jeton d’ID n’atteint le navigateur qu’à la déconnexion (sous
  forme de `id_token_hint` dans l’URL de déconnexion de l’IdP). → `app/security/sessions.py`,
  `app/config.py`
- **Argon2id** (m=64 MiB, t=3, p=1) via `pwdlib`, rehachage transparent à la connexion (seulement
  après toutes les vérifications, afin qu’un refus ultérieur ne coûte pas un second calcul de
  hachage). Dans les requêtes (connexion, changement de mot de passe, désactivation de la 2FA),
  Argon2 s’exécute dans des threads de travail, au plus 2 à la fois : pendant ce temps, la boucle
  d’événements sert d’autres requêtes, et le hachage utilise au plus 128 MiB, bien en dessous de la
  limite mémoire de l’API (`API_MEM_LIMIT`). → `app/security/passwords.py`
- **OIDC Keycloak** : flux Authorization Code + **PKCE (S256)**, client confidentiel ; `state` (à
  usage unique, 10 min, lié au navigateur par un cookie HttpOnly), `nonce`, `return_to` uniquement
  sous forme de chemin relatif. Validation du jeton d’ID (signature JWKS, RS256 uniquement,
  `iss`/`aud`/`exp`/`iat`/`nonce`). Séparation front-channel/back-channel (navigateur → émetteur
  public, backend → URL interne). Actualisation des jetons côté serveur peu avant l’expiration du
  jeton d’accès ; si elle échoue (session Keycloak terminée, utilisateur verrouillé), la session de
  l’application prend fin. Déconnexion initiée par le RP (RP-initiated logout). Un compte désactivé
  dans l’application est refusé dès le callback : pas de session, pas de reprise du rôle ni de
  l’e-mail, audit `login_failure`, retour à la page de connexion avec un message
  (`/login?error=disabled`). → `app/auth/oidc.py`, `app/auth/oidc_routes.py`,
  `app/auth/provisioning.py`, `app/auth/deps.py`
- **Protection contre la prise de contrôle de comptes** : identité OIDC via `(iss, sub)` (unique
  dans la base de données), **jamais par l’e-mail seul** ; pas de liaison automatique : si l’e-mail
  d’un nouveau compte SSO entre en collision avec un compte existant, la connexion est refusée.
  Adresses e-mail uniquement avec `email_verified` (sinon l’adresse factice `<sub>@sso.local`). Le
  champ `email_verified` décrit l’adresse enregistrée : il n’est positionné que tant que cette
  adresse est celle que l’IdP signale actuellement comme vérifiée. L’adresse factice n’est jamais
  considérée comme vérifiée, pas plus qu’une ancienne adresse qui subsiste parce que la nouvelle
  adresse vérifiée appartient déjà à un autre compte (ligne de journal `oidc_email_not_synced`). Les
  comptes SSO ne peuvent pas se connecter avec un mot de passe ; `create-admin` les refuse. →
  `app/auth/provisioning.py`, `app/auth/routes.py`, `app/manage.py`
- **Rotation des sessions** : un nouvel identifiant de session à chaque connexion ; si le navigateur
  envoie en même temps une session plus ancienne, l’application l’écarte côté serveur (connexions
  locales et SSO). **Invalidation de toutes les sessions** lors d’un changement de mot de passe,
  d’un changement de rôle ou d’une désactivation par un administrateur, et lorsqu’un utilisateur est
  supprimé. → `sessions.py`, `app/auth/routes.py`, `admin/routes.py`, `app/privacy/erasure.py`
- **Administrateur initial** sans mot de passe codé en dur ; changement de mot de passe imposé à la
  première connexion ; l’amorçage se désactive dès qu’un utilisateur existe. →
  `app/auth/bootstrap.py`
- **2FA TOTP** (facultative) pour les comptes locaux (comptes SSO : 2FA dans l’IdP). Activation
  (confirmation de la configuration) et désactivation uniquement avec mot de passe + code valide.
  Chaque code n’est valable qu’une seule fois, qu’il ait été utilisé à la connexion, pour
  l’activation, pour la désactivation ou pour la suppression du compte (dernier pas de temps
  consommé par utilisateur dans Redis, vérifié et positionné de manière atomique). Les tentatives
  échouées lors de la connexion, de l’activation, de la désactivation et de la suppression du compte
  comptent pour le verrouillage du compte. Secret chiffré au repos (Fernet) avec une sous-clé HKDF
  dédiée, dérivée de `app_secret_key`, distincte de la clé CSRF. Les secrets enregistrés avant la
  séparation des clés (clé dérivée de `app_secret_key` par SHA-256) restent lisibles ; la migration
  `0002` les rechiffre, sa rétrogradation les reconvertit. Authentificateur perdu :
  `python -m app.manage reset-totp --email …` (ou `make reset-totp …`) désactive la 2FA du compte
  local, avec une entrée d’audit. → `app/security/totp.py`, `app/security/keys.py`,
  `app/auth/routes.py`, `app/manage.py`

## Autorisation

- **Refus par défaut, moindre privilège.** Chaque route protégée déclare sa garde d’accès
  (`active_user`, `require_admin` ; `active_user` bloque aussi tant qu’un changement de mot de passe
  est en attente). L’application lit le rôle (`user`/`admin`) et le statut dans l’enregistrement de
  l’utilisateur à chaque requête, jamais dans les données de la requête. → `app/auth/deps.py`
- **Rôles SSO** : à chaque connexion OIDC, l’application reprend le rôle du jeton d’accès
  (signature, `iss`, `exp` vérifiés) ; pour `OIDC_ADMIN_ROLES`, seuls comptent les rôles de realm et
  les rôles du client propre à l’application. L’API d’administration refuse les changements de rôle
  des comptes SSO avec `409` ; la désactivation reste possible. → `app/auth/oidc.py`,
  `app/auth/provisioning.py`, `app/admin/routes.py`
- **Rôle obligatoire pour le SSO** (facultatif, `OIDC_REQUIRED_ROLES`) : sans l’un de ces rôles (ou
  un rôle d’administrateur ; pris en compte comme pour `OIDC_ADMIN_ROLES`), le callback refuse la
  connexion (`/login?error=role`) avant qu’un compte soit créé ou synchronisé et avant qu’une
  session existe. La vérification est répétée à chaque renouvellement du jeton d’accès ; si le rôle
  manque alors, la session prend fin. → `app/auth/oidc.py`, `app/auth/oidc_routes.py`
- **Mode pilote** (facultatif, commutable à l’exécution) : les nouveaux comptes SSO sans rôle
  d’administrateur démarrent avec le statut `pending`. Pour eux, la garde `approved_user` (qui fait
  partie de `active_user` et donc de `require_admin`) répond à chaque appel effectué avec une
  session par `403 pending_approval` ; seuls `/auth/me`, `/auth/csrf` et `/auth/logout` ne
  l’utilisent pas, et un test maintient cette liste fermée (`tests/test_pilot_mode.py`). Approbation
  et refus (= désactivation, les sessions prennent fin) uniquement par les administrateurs ou la
  CLI, chacun avec une entrée d’audit dans la même transaction ; un compte en cours de suppression
  ne peut pas être réadmis de cette manière. → `app/auth/approval.py`, `app/auth/deps.py`,
  `app/admin/routes.py`, `app/manage.py`
- **Isolation entre utilisateurs** : chaque requête portant sur les tâches est filtrée par `user_id`
  (tâches d’autres utilisateurs : `404`). Les administrateurs peuvent lire, télécharger, annuler et
  supprimer n’importe quelle tâche ; l’API ne liste toutes les tâches qu’avec `scope=all`. Tâches
  uniquement à partir de clés d’objet conformes au schéma de `POST /uploads` sous l’identifiant de
  l’utilisateur lui-même ; téléchargements uniquement après une vérification de propriété. La
  séparation repose uniquement sur l’application (pas de sécurité au niveau des lignes de Postgres).
  → `app/jobs/repository.py`, `app/jobs/routes.py`
- **Règles de protection des administrateurs** : le dernier administrateur actif (les
  administrateurs SSO comptent aussi) ne peut être ni rétrogradé, ni désactivé, ni supprimé, pas
  même via la page du compte ; dans la gestion des utilisateurs, la suppression de son propre compte
  est bloquée (vous supprimez votre propre compte sur la page du compte). Accès de secours :
  `python -m app.manage create-admin` (en fonctionnement en SSO uniquement, définissez d’abord
  `LOCAL_LOGIN_ENABLED=true`). → `app/admin/routes.py`, `app/manage.py`
- **Fonctionnement en SSO uniquement** (facultatif, `LOCAL_LOGIN_ENABLED=false`) : l’API refuse
  `POST /auth/login` avec `403` sans vérifier le mot de passe, met fin aux sessions ouvertes par mot
  de passe à la requête suivante, et `GET /auth/config` signale `local_login_enabled: false`, de
  sorte que la page de connexion ne propose que le SSO. Sans `OIDC_ENABLED=true`, la connexion
  locale reste active (pour que personne ne se retrouve exclu). L’administrateur initial et
  `create-admin` créent toujours des comptes locaux ; ceux-ci ne peuvent se connecter qu’une fois la
  connexion locale réactivée. → `app/config.py`, `app/auth/routes.py`, `app/auth/deps.py`

## CSRF / CORS / en-têtes

- **Jeton CSRF double-submit signé** (`__Host-csrftoken`, en sous-chemin `wx_csrf` ; HMAC-SHA256
  avec une sous-clé HKDF dédiée, dérivée de `app_secret_key`, sur l’identifiant de session et un
  secret propre à chaque session ; en-tête `X-CSRF-Token`, comparaison en temps constant) + liste
  d’origines autorisées (origine tirée de `APP_PUBLIC_URL` ; sans en-tête `Origin`, c’est le jeton
  qui décide) sur toutes les requêtes en écriture d’une session. La seule exception est
  `POST /auth/login` (pas encore de session). La session enregistre la version de clé de son jeton :
  les sessions issues d’une version antérieure à la séparation des clés conservent leur jeton
  jusqu’à leur expiration (au plus 24 h) ; les nouvelles sessions n’acceptent que des jetons signés
  avec la sous-clé. → `app/security/csrf.py`, `app/security/keys.py`, `deps.require_csrf`
- **CORS** restreint exactement à l’origine de l’application, `allow_credentials=True` (jamais `*` +
  identifiants).
- **En-têtes de sécurité** au niveau du frontal (Caddy) : HSTS (par défaut `max-age=31536000`,
  uniquement pour cet hôte ; `includeSubDomains`/`preload` seulement via `HSTS_VALUE`), CSP
  (`default-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`, …),
  `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` ; `Server` et
  `Via` supprimés. En mode multi-hôte, uniquement pour le site de l’application, pas pour le site
  Keycloak ni pour le site S3. L’application définit en plus `X-Content-Type-Options`,
  `X-Frame-Options`, `Referrer-Policy` et, sur les réponses de `/api/`, `Cache-Control: no-store`. →
  `caddy/Caddyfile`, `caddy/Caddyfile.subpath`, `app/security/headers.py`
- **Liens de l’exploitant** (informations sur la protection des données et mentions légales ; page
  de connexion, page d’attente, pied de page) : définis par les administrateurs dans
  l’administration, initialement à partir de `PRIVACY_URL` et `IMPRINT_URL`. Uniquement des URL
  `http(s)` absolues avec un hôte, ou des chemins sur cet hôte (`/…`, pas `//…`), sans caractères
  d’espacement, caractères de contrôle ni barres obliques inverses, 2048 caractères au maximum.
  L’API d’administration le vérifie lors de l’enregistrement d’un lien (`422` pour `javascript:`,
  `data:` … ; la colonne ne contient pas plus de 2048 caractères), et avec une telle valeur dans le
  `.env`, la configuration échoue au démarrage. Chaque modification est journalisée
  (`legal_links_changed`, ancien et nouveau lien) ; `LEGAL_LINKS_LOCKED=true` refuse les
  modifications (`409`) et fournit les valeurs du `.env`. `/api/branding` fournit les liens
  enregistrés sans connexion (ils sont de toute façon publics) et se rabat sur les valeurs du
  `.env` lorsque la base de données n’est pas lisible. La SPA vérifie de nouveau la même forme avant
  le rendu et ouvre les liens avec `rel="noopener noreferrer"`. → `app/config.py`,
  `app/admin/settings_routes.py`, `app/runtime_settings.py`, `frontend/src/components/LegalLinks.tsx`

## Force brute / politique de mots de passe

- **Limitation de débit par IP** sur la connexion (par défaut 10/min, 100/h ; seules les tentatives
  échouées comptent — le budget consommé par une tentative dont le mot de passe s’avère correct est
  restitué, afin que des utilisateurs derrière un même NAT/proxy ne se verrouillent pas
  mutuellement) + **verrouillage par compte** (10 tentatives échouées, y compris les codes 2FA
  erronés, verrouillent l’adresse e-mail jusqu’à 15 min après la première, également pour les
  adresses inconnues ; compteur Redis sous la référence pseudonyme de l’adresse
  (`lockout:<email_ref>`, HMAC), et non sous l’adresse elle-même, INCR+EXPIRE NX de manière atomique
  via MULTI/EXEC, nécessite Redis ≥ 7.0) ; une limite par IP s’applique aussi au lancement de la
  connexion OIDC (`OIDC_LOGIN_RATE_PER_MINUTE`, par défaut 60, 0 = désactivée). Les mêmes limites
  s’appliquent aux vérifications de mot de passe et de code au sein d’une session (changement de mot
  de passe, activation/désactivation de la 2FA) : elles consomment le budget par IP (restitution dès
  que le mot de passe ou le code s’avère correct), chaque tentative échouée compte pour le
  verrouillage du compte, et un compte verrouillé reçoit `429`. Un succès au sein de la session ne
  remet pas le compteur à zéro (seule une connexion complète le fait). Pour déverrouiller :
  `python -m app.manage unlock --email … | --ip … | --all` (ou `make unlock …`). Messages d’erreur
  génériques + égalisation des temps de réponse contre l’énumération des utilisateurs ; un compte
  désactivé répond même à un mot de passe correct comme à un mot de passe erroné (le motif
  n’apparaît que dans le journal d’audit). → `app/security/ratelimit.py`, `app/auth/routes.py`,
  `app/manage.py`
- Politique : 12–128 caractères, pas de règles de composition ni de rotation (NIST 800-63B) ;
  **contrôle HIBP par k-anonymat** facultatif (`HIBP_CHECK_ENABLED`) ; vérification à chaque
  changement de mot de passe (les mots de passe initiaux issus de l’amorçage ou de `create-admin`
  doivent être changés à la première connexion). → `app/security/passwords.py`, `hibp.py`

## Téléversements / données

- **Téléversements** : en mode multi-hôte, via un PUT présigné directement vers MinIO (l’API ne met
  pas en mémoire tampon les corps volumineux). En mode proxy de stockage (`STORAGE_PROXY_MODE=true`,
  obligatoire en mode sous-chemin), l’API compte les octets par rapport à `MAX_UPLOAD_BYTES` (sinon
  `413`), enregistre le corps sur le volume disque `apicache` et le téléverse vers MinIO ;
  `PUT /api/uploads/blob` uniquement pour les clés que `POST /uploads` a délivrées à cet
  utilisateur, et une seule fois (ensuite `403`). Plafonds de taille stricts au niveau du frontal
  (Caddy) **et** revérification HEAD côté serveur avant la mise en file d’attente, plus un plafond
  d’octets lors du téléchargement par le worker ; vérification stricte du format et de la propriété
  de la clé d’objet ; un téléversement appartient à exactement une tâche (un second `POST /jobs`
  avec la même clé : `409`). Les URL de téléversement sont valables 1 h. → `app/jobs/routes.py`,
  `app/jobs/repository.py`, `app/storage/minio_client.py`
- **Enregistrement source supprimé en fin de traitement** : si la conservation est active (mode
  `on`) et que « Supprimer une fois la tâche terminée » est activé, le worker supprime
  l’enregistrement dès que la tâche prend fin (terminée, en échec, annulée) ; l’exécution de
  suppression rattrape les échecs. Les copies qu’un processus tué brutalement a laissées dans les
  répertoires temporaires de l’API et du worker sont supprimées au démarrage suivant. →
  `app/transcription/tasks.py`, `app/privacy/retention.py`, `app/tempfiles.py`
- Les textes d’erreur des tâches dans l’interface sont des messages fixes en allemand ; les détails
  des exceptions n’apparaissent que dans le journal du worker. → `app/transcription/tasks.py`
- Les erreurs de validation (`422`) ne donnent que `type`, `loc` et `msg` pour chaque erreur ;
  `input` (la valeur soumise, ou tout le corps JSON si un champ manque) et `ctx` de la réponse par
  défaut de FastAPI sont omis. Les points de code d’indirection (surrogates) isolés dans les
  chaînes JSON (`"\ud800"`) donnent `422` au lieu de HTTP 500. → `app/errors.py`
- **Validation côté serveur** via `ffprobe` (présence d’une piste audio, durée plafonnée) — on ne se
  fie jamais à l’extension ni au type MIME. En outre, le décodage est limité (`ffmpeg -t`, `-fs`,
  délai d’expiration), car les métadonnées peuvent manquer ou mentir ; les fichiers dont la durée ne
  peut pas être déterminée (p. ex. WebM issus d’enregistrements dans le navigateur) ne sont
  plafonnés qu’à ce stade. → `app/transcription/validate.py`, `pipeline.py`
- Téléchargements uniquement après une vérification de propriété (GET présigné 15 min ; en mode
  proxy, l’API transmet le contenu en flux). Les GET présignés portent `Cache-Control: no-store`
  afin que les fichiers de transcription supprimés ne restent pas dans le cache du navigateur. Si la
  conservation a supprimé les résultats ou si l’objet manque dans le stockage, le téléchargement et
  la diffusion en flux répondent par `410 Gone`.
- La **conservation** est mise en œuvre par le service `maintenance` (exécutions toutes les heures
  par défaut, verrou informatif Postgres, objets avant les enregistrements de base de données,
  jamais de données de tâches non terminées) : suppressions selon la durée uniquement en mode `on`,
  après une mise à jour seulement après activation par un administrateur, même avec
  `RETENTION_LOCKED=true`. Dans tous les modes, ce service met fin aux tâches bloquées, mène à terme
  les suppressions de compte en attente et supprime les objets dont plus aucune tâche n’a besoin (de
  plus de 24 h). L’application gère les règles de cycle de vie des buckets comme filet de sécurité
  (téléversements au moins aussi longtemps qu’une tâche peut rester non terminée ; fichiers de
  transcription : durée + 7 jours), aucune en dehors de `on`. Le journal des exécutions et
  l’événement d’audit `retention_run` ne contiennent que des décomptes. Avant que la conservation ne
  soit activée ou qu’une durée ne soit raccourcie, l’interface d’administration montre ce que la
  prochaine exécution supprimerait ; l’aperçu et « Exécuter maintenant » (`retention_run_requested`)
  ne suppriment eux-mêmes rien. L’aperçu ne nomme les comptes concernés par l’inactivité que dans la
  réponse à l’administrateur, jamais dans le journal. → `app/privacy/retention.py`,
  `app/maintenance.py`, `app/admin/retention_routes.py`, docs/fr/OPERATIONS.md
- **Suppression sans reliquat** : lorsqu’une tâche est supprimée, l’API supprime d’abord ses objets
  (dossier de téléversement et fichiers de transcription ; le fichier source reste tant qu’une autre
  tâche du même utilisateur l’utilise) et seulement ensuite la ligne ; si le stockage est
  injoignable, la tâche reste (`503`). Si un worker téléverse encore des fichiers de transcription
  après la suppression, il les supprime à nouveau. Les fonctions de suppression du stockage
  réessaient en cas d’erreurs transitoires et signalent les erreurs persistantes au lieu de les
  passer sous silence ; elles ne suppriment jamais un bucket ou une zone entière, seulement
  `<bereich>/<id>/…`. → `app/storage/minio_client.py`, `app/privacy/erasure.py`,
  `app/transcription/tasks.py`
- **Journal des effacements contre les restaurations** : chaque suppression d’un compte (phase 2) ou
  d’une tâche (API, durées de conservation) écrit l’UUID dans `erasure_journal` dans la même
  transaction (jamais d’adresse e-mail ni de nom de fichier, jamais en mode « au mieux »). Le
  service de maintenance recopie les nouvelles entrées toutes les 30 s dans un fichier sur un volume
  dédié `erasurejournal` (en dehors de `pgdata`, droits sur le fichier `0640`) ; le service de
  sauvegarde le copie à côté des jeux après chaque dump de la base de données de l’application et
  toutes les 5 min entre les exécutions (volume monté en lecture seule). Après une restauration,
  `erasure-journal replay` supprime chaque compte ou tâche du journal qui existe de nouveau (audit
  `erasure_replayed`) ; cela ne se fait pas automatiquement. Les entrées expirent après la fenêtre
  de sauvegarde plus 7 jours (`ERASURE_JOURNAL_DAYS`). → `app/privacy/journal.py`, OPERATIONS.md
  « Sauvegardes »
- **Suppression d’un compte** (administrateur, `DELETE /api/admin/users/{id}`) en deux phases : la
  phase 1 verrouille le compte (`disabled`, `deletion_requested_at` ; pas de connexion, pas de
  réactivation possible), annule les tâches en attente, positionne l’indicateur d’annulation sur les
  tâches en cours et met fin à toutes les sessions. La phase 2 ne s’exécute qu’une fois qu’aucune
  tâche du compte n’est plus en cours (une tâche qui est « En cours » depuis plus longtemps que la
  limite de temps stricte de la tâche plus 1 h n’a plus de worker et ne bloque rien) : mettre de
  nouveau fin aux sessions, supprimer les deux préfixes d’objets du compte, puis, en une seule
  transaction, pseudonymiser les entrées d’audit (IP, agent utilisateur, identifiant de requête et
  e-mail ou référence d’e-mail supprimés ; également les entrées sans acteur qui portent une
  ancienne adresse du compte), supprimer le compte avec ses tâches et écrire `user_deleted` ; enfin,
  supprimer les compteurs de verrouillage, horaires et TOTP dans Redis. Les deux phases s’exécutent
  indépendamment du mode de conservation. Le dernier administrateur actif ne peut pas être supprimé
  (pas même par deux administrateurs qui se suppriment mutuellement au même moment). →
  `app/privacy/erasure.py`, `app/admin/routes.py`
- **Suppression de son propre compte** (page du compte, `DELETE /api/account`, session + CSRF) :
  définitive et sans délai d’attente, via les deux mêmes phases (`deletion_requested_by: self`).
  Exige l’adresse e-mail comme confirmation et une nouvelle authentification : pour les comptes
  locaux, le mot de passe et, si la 2FA est active, un code (à usage unique), soumis aux limites de
  connexion (budget par IP, verrouillage du compte, `reauth_failure`) ; pour les comptes SSO, une
  connexion auprès de l’IdP datant de 15 minutes au plus. Ce qui compte, c’est le `auth_time` du
  jeton d’ID (le moment où la personne s’est connectée auprès de l’IdP), et non l’âge de la session
  de l’application ; la SPA obtient une nouvelle connexion avec `/api/auth/oidc/login?reauth=1`
  (`prompt=login`, `max_age=0`). Un IdP qui ignore cela et réutilise silencieusement sa session
  fournit l’ancien `auth_time` ; la suppression reste alors refusée (`403`,
  `X-Reason: reauth-required`). Le dernier administrateur actif obtient `409`. Ensuite, toutes les
  sessions prennent fin, les cookies sont supprimés, et les sessions SSO reçoivent l’URL de
  déconnexion de l’IdP. Les comptes désactivés et les comptes en cours de suppression ne peuvent pas
  se connecter ; pour eux, c’est un administrateur qui exporte ou supprime. →
  `app/privacy/account_routes.py`, `app/auth/reauth.py`, `app/auth/oidc.py`
- **Export des données** (art. 15 et 20 ; page du compte, pour les administrateurs par compte dans
  la gestion des utilisateurs) : ZIP contenant les données du compte, les tâches, les fichiers de
  transcription encore stockés et les entrées d’audit que le compte a déclenchées, plus les actions
  des administrateurs sur le compte, sans l’identité de l’administrateur. Jamais inclus : hachage du
  mot de passe, secret TOTP, enregistrements sources, données d’autres comptes. Pour les connexions
  échouées et les verrouillages, l’adresse IP et l’agent utilisateur sont omis
  (`network_data_withheld`), car ils peuvent provenir de tiers qui ont saisi l’adresse e-mail. Deux
  étapes, afin qu’un lien provenant d’ailleurs ne déclenche pas d’export (avec `SameSite=Lax`, le
  cookie de session est transmis lui aussi) : `POST` (session + CSRF) est décompté de la limite
  horaire (5 par compte, 30 par administrateur) et délivre un jeton aléatoire à usage unique valable
  60 s (Redis n’en stocke que le SHA-256) ; `GET` avec ce jeton et la même connexion fournit
  l’archive (`Cache-Control: no-store`). L’archive est construite pendant son envoi (pas de fichier
  temporaire, au plus un fichier de transcription en mémoire ; les fichiers de transcription de plus
  de 256 MiB sont seulement listés). Audit `data_exported` avec les décomptes (administrateur : avec
  `target`). → `app/privacy/export.py`, `app/privacy/account_routes.py`, `app/admin/routes.py`
- **Quotas par utilisateur** (administrateurs exemptés) : nombre maximal de tâches non terminées
  (`MAX_ACTIVE_JOBS_PER_USER`, déjà vérifié lors de `POST /uploads`), fenêtres horaires pour les
  téléversements et les tâches (`UPLOAD_RATE_PER_HOUR`, `JOB_RATE_PER_HOUR`), plafond de
  `batch_size` (`USER_MAX_BATCH_SIZE`). → `app/jobs/routes.py`, `app/security/ratelimit.py`

## Fiabilité des tâches

- `task_acks_late` + `reject_on_worker_lost`, indicateur d’annulation coopératif (Redis), délais
  d’expiration souple et strict, clé d’idempotence, **pas de nouvelle tentative automatique en cas
  d’OOM CUDA**, nettoyage de la VRAM entre les tâches. → `app/transcription/celery_app.py`,
  `tasks.py`
- `visibility_timeout` supérieur à la limite de temps stricte, un lease (bail) par tâche avec
  heartbeat : une tâche relivrée ne démarre pas deux fois tant qu’un worker actif la traite ; les
  tâches en cours sans worker apparaissent au bout de 2 min au plus dans `whisperx_jobs_stuck` et
  `app.manage stuck-jobs` (`--fail` les passe immédiatement au statut « Échec »). →
  `app/transcription/lease.py`
- Les tâches bloquées (jamais mises en file d’attente, message du broker perdu, worker planté) sont
  passées au statut « Échec » par le service de maintenance : `pending` après 1 h, `queued` après
  7 jours, `running` après la limite de temps stricte plus 1 h. Ensuite, elles ne comptent plus dans
  le quota de tâches et ne bloquent plus aucune suppression de compte. → `app/privacy/retention.py`

## Infrastructure

- **Segmentation du réseau** : `data` (`internal: true`, pas d’accès à Internet) héberge Postgres,
  Redis, MinIO, Keycloak, Prometheus et le service de maintenance (`maintenance`, uniquement dans ce
  réseau). `public` est un réseau bridge ordinaire avec accès sortant pour Caddy, l’API et les
  workers (ACME, téléchargement des modèles, IdP, HIBP, SMTP, vérification facultative des mises
  à jour). Seul Caddy publie des ports de l’hôte
  (`CADDY_HTTP_PORT`/`CADDY_HTTPS_PORT`, par défaut 80/443, sur toutes les interfaces sans
  `CADDY_BIND_ADDRESS`) ; derrière un proxy externe, définissez `CADDY_BIND_ADDRESS=127.0.0.1` (les
  ports Docker contournent le pare-feu de l’hôte). Sont également joignables via Caddy le Keycloak
  intégré dans les deux modes (multi-hôte : son propre site, sous-chemin : `/<BASE_SEG>/auth`) et,
  en mode multi-hôte uniquement, l’API S3. Il n’existe pas de liste d’autorisation pour le trafic
  sortant. → `docker-compose.yml`, `caddy/`
- **Télémétrie des bibliothèques de ML désactivée** : pyannote.audio 4.0.7 envoie par défaut des
  métriques d’utilisation à `otel.pyannote.ai` ; les deux workers définissent
  `PYANNOTE_METRICS_ENABLED=false`, `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` et
  `DO_NOT_TRACK=1` (dans Compose et comme valeur par défaut dans le code). →
  `app/transcription/__init__.py`
- **Version réservée aux admins** : `GET /api/admin/system` (`require_admin`) indique la
  version et la révision (`backend/app/REVISION`, écrite par `git archive`) ; ni `/api/branding`
  ni le pied de page ne les mentionnent, et `/api/docs` et `/api/openapi.json`, qui portent la
  version, sont désactivés en prod. L’application elle-même n’indique donc pas aux visiteurs
  anonymes quelle version s’exécute. → `app/admin/system_routes.py`, `app/version.py`
- **Vérification des mises à jour** (facultative, `UPDATE_CHECK=true`, désactivée par défaut) :
  uniquement lorsqu’un admin ouvre l’administration, au plus une fois par jour (une fois par heure
  après un échec, une seule requête à la fois), l’API demande à `api.github.com` les tags de
  `UPDATE_CHECK_REPO` (validé au démarrage sous la forme `owner/name`) : HTTPS, délai de 5 s, pas
  de redirection, ni identifiants ni cookies, un User-Agent générique, la réponse tronquée à
  1 Mio. Seuls les tags de version simples (`v1.2.3`) sont utilisés, et chaque lien affiché est
  construit à partir du dépôt et d’un tel tag, jamais repris de la réponse ; un échec affiche
  « Échec de la vérification » et ne journalise rien de la réponse.
  → `app/admin/update_check.py`, `app/config.py`
- **Frontal (Caddy)** : `admin off` ; limites de taille du corps de 10 MB pour `/api/*`,
  `MAX_UPLOAD_SIZE` pour le site S3 ou `/api/uploads/blob` ; délais d’inactivité du corps de 5 min
  (téléversements de plusieurs GB) ; en mode sous-chemin, en-têtes de requête jusqu’à 64 KiB (hôte
  partagé). `/api/metrics` → `404` ; l’API n’y vérifie pas l’authentification, Prometheus y collecte
  les métriques sur le réseau interne. Journaux (journal d’accès et erreurs des gestionnaires) en
  JSON sans chaînes de requête (`code`/`state` OIDC, signatures présignées, clés de téléversement)
  et sans en-têtes de requête ni de réponse, adresses IP des clients tronquées à `/24` ou `/48` ;
  `scripts/test-caddy-log-redaction.sh` le vérifie dans la CI. Sur le site S3 (multi-hôte),
  `/minio/*` (API d’administration, de santé et de métriques de MinIO) → `403`, y compris dans les
  graphies en majuscules, encodées en pourcentage et avec segments à points ; de même `403` pour les
  téléversements avec trailer non signé (`X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER`,
  en en-tête ou dans la chaîne de requête) et pour S3 Select (`?select`, `?select-type`), et Caddy
  retire des requêtes les en-têtes propres à MinIO `X-Minio-*` avant de les transmettre
  (contre-mesures face à des avis de sécurité MinIO non résolus, voir « Limitations connues ») ;
  `scripts/test-s3-minio-block.sh` le vérifie dans la CI.
- **Stockage objet avec moindre privilège** : api, migrate, maintenance et les workers utilisent un
  utilisateur de service MinIO lié aux buckets (politique `skriptor-app` : lire, écrire et supprimer
  des objets dans `uploads`/`transcripts`, lire, définir et supprimer leur cycle de vie ; pas d’API
  d’administration, pas d’autres buckets, pas de création ni de suppression de buckets, pas de
  politiques de bucket). Seuls `minio` et `minio-init` montent les identifiants root ; les URL
  présignées portent l’identifiant de clé d’accès de l’utilisateur de service. `minio-init` se
  contente de créer les buckets, l’utilisateur de service et la politique (pas de règles de cycle de
  vie), s’interrompt à la moindre erreur (api, maintenance et les workers ne démarrent alors pas),
  ne réactive pas un utilisateur de service que l’exploitant a désactivé et refuse un utilisateur
  qui dispose de plus que `skriptor-app` (politiques supplémentaires, groupes). `mc` reçoit les
  identifiants root et les clés de l’application via stdin, et non sur la ligne de commande. →
  `docker-compose.yml` (`minio-init`), `backend/tests/test_minio_service_user.py`
- **Keycloak intégré** (profil `keycloak`) : console/API d’administration et realm master → `403`,
  sauf pour `KC_ADMIN_ALLOW` (par défaut `private_ranges`), chemins contenant `;` → `400` (sinon
  contournement via des paramètres de chemin) ; `scripts/test-kc-admin-block.sh` le vérifie dans la
  CI. Comme les limites de connexion par IP, le blocage a besoin de la véritable adresse IP du
  client au niveau de Caddy. Si les clients apparaissent avec une adresse de passerelle privée
  (proxy externe sans `TRUSTED_PROXIES` correspondant, proxy userland de Docker, p. ex. avec IPv6 ou
  sous Docker Desktop), la valeur par défaut `private_ranges` les laisse tous passer ; définissez
  alors `KC_ADMIN_ALLOW` sur les réseaux d’administration précis. Le realm n’autorise pas
  l’auto-inscription et active la protection contre la force brute (verrouillage temporaire après 10
  tentatives échouées, de 1 à 15 min) ; pour `master` et les realms déjà importés, via `kcadm.sh`
  (OPERATIONS.md, « Durcir le Keycloak intégré »). Par mappage de portée (scope mapping), le client
  `skriptor` ne reçoit dans le jeton d’accès que les rôles de realm `skriptor-admin` et
  `skriptor-user` (*Full Scope Allowed* désactivé, obsolète à partir de Keycloak 26.8) ; la même
  section décrit la conversion des realms déjà importés.
- **TLS SMTP** (notifications facultatives : e-mails de fin de traitement envoyés par le worker,
  e-mails d’approbation envoyés par l’API) : STARTTLS et TLS implicite avec
  `ssl.create_default_context()`, c.-à-d. la chaîne de certificats vérifiée par rapport aux
  autorités de certification système de l’image, le nom d’hôte par rapport à `SMTP_HOST`, TLS 1.2 ou
  supérieur. Le comportement par défaut de smtplib ne vérifie ni l’un ni l’autre. Si le serveur ne
  propose pas STARTTLS, l’envoi est interrompu ; les identifiants ne transitent que par la connexion
  vérifiée. → `app/notifications.py`, OPERATIONS.md (« Notifications par e-mail »)
- **Durcissement des conteneurs** : pour tous les services `no-new-privileges`, `cap_drop: ALL` et
  rotation des journaux ; les images qui démarrent en tant que root ne récupèrent que les capacités
  de leur point d’entrée (Caddy `NET_BIND_SERVICE`, Postgres/base de données Keycloak/Redis pour le
  répertoire de données et le changement d’utilisateur, `pg-backup` `DAC_OVERRIDE` ; matrice :
  OPERATIONS.md, « Durcissement des conteneurs »). Conteneurs de l’application (api, migrate,
  maintenance, workers) exécutés sans root (uid 10001) ; Redis, Postgres et la base de données
  Keycloak passent à leur utilisateur de service après le démarrage. Système de fichiers racine
  `read_only` pour tous les services sauf Keycloak (désactivable pour le worker GPU via
  `WORKER_GPU_READ_ONLY`), `/tmp` ou le répertoire de socket de Postgres en tmpfs ; api, maintenance
  et les workers `init: true`. Contrôles de santé : Postgres, base de données Keycloak, Redis,
  Keycloak, API (liveness), maintenance (heartbeat), MinIO, worker (fichier heartbeat) et Caddy (son
  propre site `:8099`, uniquement sur l’interface de bouclage du conteneur, l’API d’administration
  reste désactivée ; OPERATIONS.md, « Santé / exploitation »). Limites de ressources pour api,
  maintenance et les workers via `.env` (mémoire GPU sur activation explicite), limites de PID fixes
  pour les autres services permanents (OPERATIONS.md, « Limites de ressources »).
- **Secrets Docker** (`/run/secrets`, `*_FILE`) pour les clés de l’application et tous les
  identifiants de Postgres, Redis, MinIO, OIDC et Keycloak ; rien de sensible dans les images.
  `HF_TOKEN` et `SMTP_PASSWORD` soit sous forme de fichier secret (`secrets/hf_token`,
  `secrets/smtp_password`), soit depuis `.env` (voir les risques résiduels) ; le jeton n’atteint que
  les workers, le mot de passe SMTP les workers et l’API. Redis avec `requirepass` +
  `protected-mode` + commandes destructrices désactivées ; son contrôle de santé transmet le mot de
  passe via `REDISCLI_AUTH` au lieu de `-a`, afin qu’il n’apparaisse pas dans la liste des processus
  de l’hôte ; Postgres scram-sha-256.
- **Droits de base de données** (facultatifs, `POSTGRES_APP_USER`) : api, maintenance et les workers
  se connectent avec un rôle qui ne dispose que de droits sur les lignes
  (`SELECT`/`INSERT`/`UPDATE`/`DELETE` ; pas de DDL, pas de `TRUNCATE`, pas de superutilisateur,
  p. ex. pas de `COPY … TO PROGRAM`) et ne reçoivent pas le mot de passe du propriétaire ; seuls
  `migrate` et `pg-backup` utilisent le propriétaire. `migrate` réapplique le rôle et ses droits
  après chaque mise à niveau. Sans la variable, le compte propriétaire partagé reste utilisé
  (OPERATIONS.md, « Rôle de base de données restreint »). → `app/db_roles.py`, `alembic/env.py`,
  `docker-compose.yml`
- **Fail-fast en production** : avec `ENVIRONMENT=prod`, api, migrate, les workers et `app.manage`
  refusent de démarrer avec une `app_secret_key` de moins de 32 caractères, des mots de passe ou des
  clés MinIO vides ou factices, `COOKIE_SECURE=false` ou (avec `OIDC_ENABLED=true`) le secret client
  de développement autrefois livré et publiquement connu ; le message ne nomme que des noms de
  champs. `/api/docs` et `/api/openapi.json` sont alors désactivés. → `app/config.py`, `app/main.py`
- **Journal d’audit** (transaction propre, également sous forme de ligne de journal) pour la
  connexion locale (succès, échec avec motif, verrouillage), la déconnexion, le changement de mot de
  passe, l’activation/désactivation de la 2FA et la suppression de compte (y compris les mots de
  passe et codes erronés à cette occasion : `reauth_failure` ; la 2FA aussi via la CLI `reset-totp`,
  dans ce cas sans ligne de journal), la connexion et le provisionnement SSO, la création de comptes
  (`user_created` : amorçage, `create-admin`, SSO), les changements de rôle/statut par les
  administrateurs (également via `create-admin`, `via: cli`), les exports de données
  (`data_exported`), les téléchargements par des administrateurs de fichiers de transcription
  d’autres utilisateurs (`foreign_artifact_accessed`) et les événements des tâches. Avec l’adresse
  IP du client (en option, uniquement le réseau, `AUDIT_TRUNCATE_IP`), l’agent utilisateur et
  l’identifiant de requête (le `X-Request-ID` contrôlable par le client uniquement s’il arrive
  exactement une fois et a la forme d’un identifiant : 8–64 caractères parmi `A-Za-z0-9._:-` ; sinon
  un UUID aléatoire ; toutes les entrées d’une requête portent le même) ; les adresses e-mail
  uniquement sous forme de référence pseudonyme `email_ref` (HMAC-SHA256 avec une clé HKDF dédiée
  dérivée de `app_secret_key` ; `app.manage audit-ref --email …` retrouve les entrées), jamais de
  mots de passe/identifiants de session/CSRF/TOTP. La ligne de journal ne contient ni l’adresse IP
  ni l’agent utilisateur. La migration `0006` a converti les anciennes entrées contenant des
  adresses en clair. Lacunes : « Limitations connues ». → `app/audit.py`,
  `app/security/pseudonym.py`
- **Journaux sans données à caractère personnel** : pas de journal d’accès uvicorn (IP du client,
  URL complète avec la chaîne de requête) ; à la place, une ligne par requête avec le modèle de
  route, le statut et la durée. Les notifications ne journalisent aucun destinataire. →
  `app/request_log.py`, `app/logging_config.py`

## Chaîne d'approvisionnement

- **Images** : images tierces et images de base sous la forme `name:tag@sha256:…` (digest de l’index
  multi-architecture) dans Compose et dans les lignes `FROM`, de même que le frontend BuildKit
  (`# syntax=` dans `backend/Dockerfile`) ; la CI (`scripts/check-image-pins.py`) refuse les images
  tierces sans digest, y compris dans `COPY --from` et `RUN --mount=…,from=…` et sans tag ni chemin
  de registre (`redis`), car seul un nom déclaré par un `FROM … AS` précédent compte comme étape de
  build (elle ne vérifie pas si le tag et le digest correspondent). Mise à jour et retour arrière :
  OPERATIONS.md, « Épinglage des images ». La CI, elle aussi, ne démarre des images tierces que par
  digest (elle prend Caddy et Prometheus dans `docker-compose.yml` ; `ci.yml` épingle le démon
  BuildKit des builds d’images). Seule exception : l’exécution hebdomadaire et l’exécution manuelle
  vérifient en plus les Caddyfiles avec l’image non épinglée `caddy:2-alpine`, comme alerte précoce
  avant la montée de version par Dependabot (Caddyfiles montés en lecture seule, sans secrets) ; les
  pushes et les pull requests n’utilisent que l’image épinglée.
- **Python** : la couche de base (image de l’API, base du worker CPU) provient de
  `backend/requirements.lock` (arbre complet, wheels uniquement, `pip --require-hashes`). La CI
  n’autorise dans le fichier de verrouillage que des versions épinglées, des hachages et des
  commentaires, vérifie les versions épinglées par rapport à `pyproject.toml` et chaque hachage par
  rapport à PyPI, et teste avec exactement ces versions ; le build de l’API échoue si le fichier de
  verrouillage est obsolète (`pip check`). Les images d’exécution de l’API et du worker CPU ne
  contiennent pas pip (l’image GPU conserve le pip de la base NGC). La CI vérifie aussi les hachages
  du fichier de verrouillage GPU (`requirements-gpu.lock`) par rapport à PyPI ; elle ne construit
  pas l’image GPU. Les propres outils Python de la CI sont, eux aussi, installés uniquement avec des
  hachages et uniquement sous forme de wheels : ruff, pytest et testcontainers avec leurs
  dépendances depuis `backend/requirements-dev.lock` (le fichier de verrouillage de base plus les
  outils de développement, sans construire le projet lui-même), pip-audit et les outils SAST depuis
  `ci/requirements-*.txt` (`make lock-ci` : uniquement des versions publiées depuis au moins
  7 jours ; la CI refuse les versions épinglées plus récentes). Le job `locks` vérifie tous ces
  fichiers de verrouillage avant qu’un autre job n’effectue une installation à partir de ceux-ci :
  pip obéit aux lignes d’option telles que `--extra-index-url`, et le code d’un paquet installé
  s’exécute dans le job. La protection de branche doit aussi exiger `locks`, car GitHub signale un
  job ignoré comme réussi. Dependabot compile les fichiers `.txt` de `ci/` avec pip-compile au lieu
  de la résolution universelle d’uv ; exécutez donc `make lock-ci` sur la branche d’une telle PR.
- **Frontend** : l’image et la CI installent, via `npm ci --ignore-scripts`, exactement l’arbre de
  `package-lock.json`, sans les scripts de cycle de vie des dépendances.
- **Image GPU** : base via `NGC_TAG` + `NGC_DIGEST` ; la CI vérifie le tag source de CTranslate2
  pour les valeurs de `.env.example`/`.env.subpath.example` par rapport au commit validé (le build
  lui-même ne le fait pas ; vérification manuelle : docs/fr/GPU.md).
- **Analyses** (lors d’un push sur `main`, sur les pull requests et chaque semaine) : pip-audit sur
  les deux fichiers de verrouillage (`requirements.lock`, `requirements-gpu.lock` ; pour le fichier
  de verrouillage GPU, il ignore exactement les avis de sécurité de Pillow et de transformers
  figurant dans la vue d’ensemble sous « Limitations connues », chacun seulement tant que ce fichier
  épingle la version concernée), `npm audit` sur tout l’arbre du frontend, dépendances de
  développement comprises (`moderate` et au-delà ; il s’exécute même si une étape pip-audit a
  échoué), Trivy sur les images api, worker CPU, frontend, sauvegarde et MinIO ainsi que sur
  l’image PostgreSQL (HIGH/CRITICAL avec correctif ; api, frontend, sauvegarde et MinIO bloquants,
  worker et PostgreSQL à titre informatif seulement), gitleaks sur tout
  l’historique Git (les faux positifs sont listés avec leur empreinte et leur justification dans
  `.gitleaksignore`). La CI télécharge les CLI de Trivy et de gitleaks depuis la release et les
  vérifie par rapport à un SHA-256 épinglé ; Trivy ne prend ni son programme ni sa base de données
  dans le cache Actions, dans lequel du code d’une exécution antérieure aurait pu écrire. Trivy ne
  vérifie pas les modules Go des programmes qu’un paquet Alpine installe (serveur et client MinIO,
  age) : ces contrôles bloquants ne couvrent que les paquets Alpine eux-mêmes. Parmi les images
  tierces de Compose, la CI n’analyse que PostgreSQL, au digest qu’épingle docker-compose.yml ;
  Redis, Caddy, Prometheus et Keycloak ne sont pas analysées. Leurs résultats non résolus sont listés
  sous « Limitations connues ». La CI s’exécute avec
  `contents: read` et des actions épinglées par SHA, chaque job avec une limite de temps ; un
  nouveau push sur une pull request annule son exécution précédente (jamais pour les exécutions sur
  `main`, hebdomadaires ou manuelles). Le workflow Pages (`.github/workflows/pages.yml`),
  qui publie le site du projet, n’accorde lui non plus aucune permission par défaut au
  jeton : son job de build lit le dépôt et les paramètres Pages (`contents: read`,
  `pages: read`), seul son job de déploiement reçoit `pages: write` et `id-token: write`.
  Dependabot propose des mises à jour chaque semaine (au plus
  tôt 7 jours après la publication, mineures/correctifs regroupés par écosystème) ; les versions
  majeures restent un travail manuel. Dans un dépôt public, GitHub désactive silencieusement
  l’exécution hebdomadaire après 60 jours sans activité (statut du workflow `disabled_inactivity`,
  aucune exécution en échec). Sans elle, plus personne ne vérifie les images, le fichier de
  verrouillage GPU et le tag CTranslate2 à la recherche de nouveaux avis de sécurité (les alertes
  Dependabot continuent) : vérifiez chaque mois avec `gh workflow list --all` et réactivez-la avec
  `gh workflow enable ci.yml`.

## Analyse statique (SAST)

Le job CI `sast` vérifie le code source à chaque push sur `main`, à chaque pull request, chaque
semaine et manuellement ; tout résultat non exclu le fait échouer. Bandit, Semgrep et zizmor
proviennent de `ci/requirements-sast.txt` (versions fixes avec hachages, wheels uniquement,
uniquement des versions publiées depuis au moins 7 jours ; `make lock-ci`). En outre, ruff vérifie
`backend/app` et `backend/tests` dans le job `backend` avec les règles `S` (flake8-bandit).

- **Bandit** (Python) : `backend/app`, `backend/alembic`, `backend/tests` et `scripts/`, toutes les
  vérifications, toutes les sévérités et tous les niveaux de confiance
  (`--severity-level all --confidence-level all`). Configuration : `[tool.bandit]` dans
  `backend/pyproject.toml`. Une seconde exécution sans exclusions (`--ignore-nosec`) vérifie avec
  `scripts/check-bandit-suppressions.py` que chaque `# nosec` nomme exactement les résultats de sa
  propre ligne (voir « Exclusions »), et fait aussi échouer le job pour tout fichier que Bandit n’a
  pas pu vérifier : un fichier qui ne peut pas être analysé syntaxiquement avec le Python de la CI
  (3.13) serait sinon ignoré par Bandit sans erreur.
- **Semgrep** (Python, TypeScript/React, Dockerfiles, Compose, GitHub Actions, shell) : les jeux de
  règles du registre `p/python`, `p/fastapi`, `p/react`, `p/typescript`, `p/javascript`,
  `p/dockerfile`, `p/docker-compose`, `p/secrets`, `p/owasp-top-ten`, `p/security-audit` et
  `p/github-actions` sur tous les fichiers versionnés, tests compris (`--error` ; `--metrics=off` :
  aucune donnée d’utilisation envoyée à Semgrep ; `--max-target-bytes=0` : pas de limite de taille
  au-delà de laquelle Semgrep ignorerait un fichier sans message d’erreur). Semgrep ne reconnaît pas
  `backend/Dockerfile.gpu` comme Dockerfile à cause de son extension ; pour ce fichier, la première
  analyse n’exécute que les règles indépendantes du langage, et une seconde analyse vérifie le
  fichier nommément avec `p/dockerfile` (un test l’exige pour chaque Dockerfile que Semgrep ne
  reconnaît pas ; Semgrep ne reconnaît que les noms se terminant par `Dockerfile` ou `dockerfile`).
  `.semgrepignore` n’exclut que le contenu généré et tiers (`node_modules/`, sorties de build,
  environnements virtuels) ; il remplace la liste intégrée de Semgrep, qui aurait ignoré les tests.
  Les jeux de règles du registre ne sont pas versionnés : une règle nouvellement publiée peut faire
  échouer une exécution, y compris l’exécution hebdomadaire, tout comme une nouvelle base de données
  Trivy ; examinez alors le résultat et corrigez-le, ou excluez-le avec une justification. Semgrep
  les télécharge depuis semgrep.dev à chaque exécution (HTTPS, sans épinglage d’intégrité) ; si le
  registre est injoignable ou limite le débit, le job échoue, y compris pour les PR de Dependabot :
  relancez-le alors. Ils ne peuvent pas être copiés dans le dépôt ; leur licence (Semgrep Rules
  License v1.0) n’autorise pas la redistribution. `--error` n’échoue que sur des résultats ; tout ce
  que Semgrep n’a pas pu analyser ou vérifier n’apparaît que sous forme d’avertissement dans le
  rapport. `scripts/check-semgrep-errors.py` lit donc les rapports JSON des deux analyses et fait
  échouer le job pour toute erreur de ce type, à l’exception de la lacune connue : dans
  `backup/restore-probe.sh`, l’analyseur Bash de Semgrep ignore l’arithmétique avec un préfixe de
  base (`$((10#$days))` dans `journal_days`) ; le reste du fichier est vérifié. Le script compare
  chaque plage ignorée que Semgrep signale avec le texte `10#` ; si Semgrep ignore autre chose dans
  ce fichier, le job échoue.
- **zizmor** (GitHub Actions) : `.github/workflows/` et `.github/dependabot.yml`, hors ligne (sans
  jeton et sans les audits en ligne), persona `auditor` (tous les audits) ; chaque résultat, même de
  niveau `informational`, fait échouer le job. Configuration : `.github/zizmor.yml`.

Les **exclusions** sont placées à l’endroit du résultat, avec l’identifiant de la règle et une
justification :

- Bandit : `# nosec B603  # <reason>`, avec le motif après un second `#`, sinon Bandit prend les
  mots du motif pour des identifiants de tests. Un `# nosec` ne s’applique pas seulement à sa propre
  ligne, mais à tout le dictionnaire ou à tout l’appel qui contient la valeur. Bandit écarte les
  identifiants de tests qu’il ne connaît pas, et un `# nosec` sans identifiant restant désactive
  tous les tests pour tout ce qu’il couvre. C’est pourquoi il se trouve sur la ligne de son résultat
  et nomme exactement les identifiants de tests de cette ligne, séparés par des espaces (dans
  `B603,B607`, Bandit ne lit que B607) ; un littéral exclu se trouve dans une instruction courte qui
  lui est propre, et non dans un dictionnaire ou un appel sur plusieurs lignes. Un résultat dans une
  chaîne sur plusieurs lignes est exclu sur la ligne où la chaîne se termine, si la plage de Bandit
  pour ce résultat s’étend jusque-là et qu’aucun autre `# nosec` ne précède cette ligne dans cette
  plage (Bandit n’y lit que le premier). `scripts/check-bandit-suppressions.py` le vérifie dans le
  job `sast` par rapport à l’exécution sans exclusions et signale aussi un `# nosec` superflu. B106
  ne signale que le premier argument ressemblant à un mot de passe par appel, B107 que la première
  valeur par défaut ressemblant à un mot de passe par fonction ; chaque appel et chaque fonction
  reçoit donc au plus un mot de passe sous forme de littéral
  (`backend/tests/test_sast_suppressions.py`).
- Semgrep : `# nosemgrep: <rule-id>` sur la ligne ou sur une ligne séparée juste au-dessus, avec le
  motif dans le commentaire qui précède ; dans les Dockerfiles, toujours sur une ligne séparée, car
  un commentaire après `CMD [...]` transformerait la forme exec en forme shell. Semgrep reconnaît le
  marqueur sans tenir compte de la casse, y compris au sein d’un mot plus long et au milieu d’un
  texte en prose, et ne lit les identifiants de règles que directement après lui ; sans eux, il
  s’applique à toutes les règles. `backend/tests/test_sast_suppressions.py` exige donc exactement la
  forme `# nosemgrep: <rule-id>` dans chaque fichier versionné.
- zizmor : `# zizmor: ignore[<Audit>]`.

Ce n’est autorisé que pour un faux positif vérifié ou pour un risque accepté décrit ici (par exemple
les conteneurs root sous « Limitations connues », « Conteneurs ») : le motif indique pourquoi
l’endroit concerné ne peut pas être exploité (« liste argv fixe, pas de shell », « valeur de
test »), et chaque nouvelle exclusion est vérifiée lors de la revue. Des exceptions par
configuration n’existent que pour des cas systématiques, avec une justification dans le fichier :
`assert` (B101) dans `backend/tests` (`backend/pyproject.toml`) et `anonymous-definition` de zizmor
(`.github/zizmor.yml` : les identifiants des jobs sont les noms des vérifications d’état).

Pour l’exécuter en local : CONTRIBUTING.md, « Static analysis (SAST) ».

**CodeQL** (GitHub Code Scanning) : le dépôt public utilise le default setup de CodeQL de GitHub,
configuré dans les paramètres du dépôt et non dans un workflow : les langages GitHub Actions,
JavaScript/TypeScript et Python avec les requêtes par défaut, à chaque push vers `main`, pour les
pull requests vers `main` issues de branches de ce dépôt (le default setup ignore les pull requests
issues de forks, dont les modifications sont analysées une fois fusionnées) et chaque semaine. Les
résultats se trouvent sous Security → Code scanning ; les jobs de la CI ne téléversent aucun
résultat SARIF propre. Chaque résultat est corrigé, ou écarté dans GitHub avec un motif écrit selon
la même règle qu’une exclusion : seulement un faux positif vérifié ou un risque accepté, et le motif
indique pourquoi l’endroit concerné ne peut pas être exploité. Parmi les premiers résultats, un a
été corrigé : un test cherchait le nom d’hôte `example.com` dans les entrées d’audit
(`py/incomplete-url-substring-sanitization`) et cherche désormais `@example.com` ; un test unitaire
(`backend/tests/test_sast_suppressions.py`) tient les noms d’hôte à l’écart des tests de sous-chaîne
dans le code Python. Trois ont été écartés :

- `py/clear-text-storage-sensitive-data` (won't fix) : avec `--set-password`, le test E2E manuel
  `scripts/e2e_smoke.py` écrit le nouveau mot de passe dans le secret Docker existant
  `secrets/bootstrap_admin_password`, qui le contient en clair par conception.
- `py/clear-text-logging-sensitive-data` (won't fix) : `make create-admin` affiche une seule fois
  un mot de passe généré lors de la même exécution dans le terminal de l’exploitant, et non dans un
  journal, seul moyen pour qu’il lui parvienne, et le compte doit le changer à la première
  connexion.
- `py/weak-sensitive-data-hashing` (false positive) : la vérification HIBP
  (`backend/app/security/hibp.py`) utilise SHA-1, car l’API de plage de Pwned Passwords recherche
  par le hachage SHA-1 ; seuls les 5 premiers caractères hexadécimaux quittent le processus, et les
  mots de passe stockés utilisent Argon2id.

## Limitations connues

- Le **Keycloak intégré** fonctionne en mode production (`start --optimized`, image préconstruite à partir de
  `keycloak/Dockerfile`, `KC_HOSTNAME_STRICT`), mais en tant que nœud unique sans cluster
  (`KC_CACHE=local`). Le realm fourni est un realm de développement
  (callbacks vers `app.localhost`, utilisateurs de démonstration `sso-admin` avec le rôle d’administrateur et `sso-user` ; Keycloak
  renseigne le secret et le mot de passe de démonstration à partir de `secrets/` lors du **premier** import). `scripts/patch-keycloak-realm.py`
  génère votre propre realm (callbacks remplacés, utilisateurs de démonstration supprimés ; `--keep-demo-users` les conserve,
  avec le mot de passe de démonstration comme mot de passe SSO). Les realms importés ne sont jamais mis à jour. Pour
  la production : Keycloak externe (OPERATIONS.md).
- **Ancien secret client de développement** : `keycloak/realm-skriptor.json` livrait auparavant le
  secret client OIDC `dev-whisperx-oidc-secret-please-change` ; il est publiquement connu. S’il se trouve encore dans
  `secrets/oidc_client_secret`, `make secrets` émet un avertissement, et `scripts/patch-keycloak-realm.py` y écrit
  un nouveau secret aléatoire. Un realm déjà importé conserve l’ancien secret jusqu’à ce que celui-ci soit
  modifié sur le client dans Keycloak (console d’administration ou `kcadm.sh`). `ENVIRONMENT=prod` avec
  `OIDC_ENABLED=true` ne démarre pas avec l’ancienne valeur.
- **Rôles et sessions SSO** : l’application ne reprend le rôle qu’à la connexion SSO, pas lors du rafraîchissement ;
  quiconque perd le rôle d’administrateur dans l’IdP reste administrateur jusqu’à la prochaine connexion SSO (session jusqu’à 24 h).
  Mettez donc également fin à ses sessions dans l’IdP. Une déconnexion ou un verrouillage du compte dans l’IdP ne met fin à la session de l’application
  qu’à l’expiration du jeton d’accès (pas de back-channel logout).
- La **2FA TOTP** n’est pas imposée, pas même aux administrateurs (aucune option) ; ni codes de récupération ni
  réinitialisation via l’interface. En cas de perte du facteur, seule une personne disposant d’un accès shell au conteneur api
  peut désactiver la 2FA (`app.manage reset-totp`) ; les sessions existantes du compte restent valides. Pour
  les comptes SSO, c’est la politique MFA de l’IdP qui s’applique (le realm fourni n’en exige aucune).
- **Pas de rotation transparente de `app_secret_key`** : les clés CSRF, TOTP et `email_ref` sont des
  sous-clés HKDF distinctes de la même clé maîtresse. Une nouvelle clé maîtresse rend illisibles les
  secrets 2FA stockés (ces comptes ne peuvent plus se connecter) et invalide les jetons CSRF des
  sessions ouvertes, et les valeurs `email_ref` des anciennes entrées d’audit ne peuvent plus être rattachées à une adresse
  (`audit-ref`) ; aucun rechiffrement n’est prévu. La rotation d’urgence (RUNBOOKS.md,
  « Rotation des secrets ») désactive donc la 2FA de tous les comptes et met fin à toutes les sessions. La
  solution de repli en lecture pour les secrets TOTP antérieurs à la séparation des clés reste dans le code.
- **Isolation entre utilisateurs uniquement dans l’application** : pas de sécurité au niveau des lignes (row-level security) dans Postgres. Sans
  `POSTGRES_APP_USER` (valeur par défaut), l’API, le service de maintenance, le worker et les migrations utilisent un même
  compte de base de données partagé (`POSTGRES_USER`, superutilisateur dans l’image Postgres) ; une exécution de code dans l’api ou dans le worker
  (qui décode les fichiers multimédias d’autres utilisateurs) peut alors aller jusqu’au DDL et à `COPY … TO PROGRAM` dans le
  conteneur Postgres. Même avec le rôle restreint, l’api, le service de maintenance et le worker peuvent lire et modifier toutes
  les données de l’application, y compris les rôles et le journal d’audit (les exécutions de suppression et la pseudonymisation en ont besoin).
- **Mode sous-chemin = origine partagée** : Skriptor partage son origine avec toutes les applications situées derrière le même
  hôte du proxy externe ; `Path=`, la liste des origines autorisées, CORS et `SameSite` ne séparent pas ces applications.
  Le code de script d’une application voisine (ou une XSS dans celle-ci) peut agir au nom des utilisateurs connectés.
  Ne placez sur la même origine que des applications de confiance ; sinon, utilisez le mode multi-hôte.
- **Verrouillage ciblé de compte** : quiconque connaît une adresse e-mail peut verrouiller le compte local pendant
  15 min avec 10 tentatives échouées (déverrouillage : `app.manage unlock --email …`). Le verrouillage s’applique également
  aux changements de mot de passe et à l’activation ou la désactivation de la 2FA dans les sessions en cours ; ces sessions restent toutefois valides.
- **Verrouillage en cas de tentatives parallèles** : l’état de verrouillage est lu avant la vérification du mot de passe ou du code,
  et une tentative échouée n’est comptée qu’ensuite (à la connexion comme lors des vérifications au sein de la session).
  Les tentatives déjà en cours au moment où le seuil est atteint sont encore évaluées ; une personne qui devine
  en parallèle depuis de nombreuses adresses IP peut ainsi obtenir quelques tentatives au-delà du seuil.
- **Lacunes de l’audit** : ne sont pas audités `unlock`, les changements de rôle repris lors de la connexion SSO,
  les connexions SSO refusées, les déclenchements des limites par IP, les téléversements, le téléchargement par les utilisateurs de leurs propres transcriptions, ni
  la consultation par les administrateurs des tâches d’autres utilisateurs dans la liste et les métadonnées (nom de fichier, statut). En revanche, toute récupération
  par un administrateur de la transcription d’un autre utilisateur est journalisée (`foreign_artifact_accessed`) :
  le téléchargement comme l’aperçu sur la page de la tâche, qui charge automatiquement la transcription. Parmi les connexions SSO refusées,
  le callback ne journalise que celle d’un compte désactivé (`login_failure`) ; un tel compte n’obtient
  aucune session. Les `audit_events` sont supprimés après `audit_days`, et l’adresse IP et l’agent utilisateur qu’ils contiennent
  après `audit_network_days`, mais uniquement en mode de conservation `on` (après une mise à jour, seulement une fois qu’un administrateur
  a activé la conservation).
- **Stockage objet** : l’API, migrate, maintenance et le worker partagent un même utilisateur de service MinIO avec
  les mêmes droits (pas de séparation par service ; p. ex. le worker n’aurait pas besoin des droits de cycle de vie) ;
  les URL présignées contiennent son identifiant de clé d’accès, pas le secret. En mode multi-hôte, l’API S3
  est publique et protégée uniquement par la signature. Jusqu’à leur expiration (1 h), les URL de téléversement présignées peuvent
  servir plusieurs fois en écriture (en mode proxy, une seule fois) : un nouveau PUT après la suppression de l’enregistrement source
  le recrée, jusqu’à ce que l’exécution de suppression le retire en tant qu’objet orphelin (après
  24 h) ; les téléversements parallèles via le proxy et l’espace de stockage par utilisateur ne sont pas limités (seulement les
  limites horaires).
- **Conteneurs** : Caddy, MinIO, `minio-init`, le service de sauvegarde
  `pg-backup` (monte le volume `erasurejournal` en lecture seule ; `restore-probe` reçoit en plus `CHOWN`,
  `SETUID` et `SETGID` dans son conteneur ponctuel) et la tâche de copie ponctuelle
  `frontend` (images sans `USER` ; pour MinIO et `minio-init`, `sh -c` remplace le point d’entrée) s’exécutent
  en tant que root dans le conteneur, mais sans aucune capability hormis celles indiquées dans OPERATIONS.md
  (« Durcissement des conteneurs »).
  Hormis Caddy lui-même, seul MinIO parmi eux traite des requêtes provenant d’Internet (l’API
  S3 via Caddy en mode multi-hôte, voir « Stockage objet »), et la version de MinIO, qui n’est plus maintenue, présente
  des avis de sécurité ouverts : l’exploitation d’une vulnérabilité du serveur s’exécuterait en tant que root, sans capabilities, avec un
  système de fichiers racine en lecture seule et uniquement sur le réseau interne `data`. Un utilisateur fixe pour MinIO reste à mettre en place ; il
  nécessite une migration des propriétaires des fichiers dans le volume `miniodata` et un retour arrière pour cette migration.
  L’api, migrate, maintenance et le worker (`USER app`, uid 10001), Redis (le
  point d’entrée passe à l’uid 999), Postgres et la base de données Keycloak (le point d’entrée passe à l’utilisateur
  `postgres`), Keycloak (uid 1000) et Prometheus (`nobody`) s’exécutent sans root. Keycloak n’a pas de système de fichiers racine `read_only`
  (pas encore testé en lecture seule en mode production). La CI ne peut pas tester le fonctionnement en lecture seule du worker GPU
  (solution de repli `WORKER_GPU_READ_ONLY=false`) ; son image contient la chaîne d’outils de compilation
  (torch.compile/Triton), et la CI ne peut ni la construire ni la scanner. Postgres, Redis, MinIO et
  Keycloak n’ont pas de limite mémoire. Prometheus n’a pas de contrôle de santé ; un
  conteneur `unhealthy` n’est pas redémarré automatiquement. Comme `/api/healthz`, `/api/readyz` est
  accessible sans connexion et ne renvoie, pour chaque service, que `ok` ou le type d’erreur.
- **Mémoire GPU avec mémoire unifiée** : selon certains rapports, les allocations GPU ne sont pas comptabilisées dans la
  limite du cgroup ; dans ce cas, seuls `MAX_AUDIO_SECONDS`, `WHISPERX_BATCH_SIZE` (valeur par défaut du worker),
  `USER_MAX_BATCH_SIZE`, les quotas et une tâche par worker limitent les besoins en mémoire.
- **Un seul hôte, pas de haute disponibilité** : Postgres, Redis et MinIO s’exécutent chacun en une seule instance, sans
  réplication. Les sauvegardes (profil `backup`) copient la base de données de l’application, le bucket `transcripts` et,
  en option, la base de données Keycloak, chiffrés avec age, dans `./backups/` sur **le même hôte** ; l’exploitant
  met lui-même en place une copie hors site. Ne sont pas sauvegardés le bucket `uploads`,
  Redis et `secrets/` (sans `app_secret_key`, les secrets TOTP d’une restauration sont illisibles). Le
  service de sauvegarde lit le bucket avec l’utilisateur de service MinIO de l’application (dont les droits incluent aussi l’écriture
  et la suppression dans les deux buckets) ; quiconque détient la clé privée age peut lire toutes les sauvegardes.
  Pendant une exécution, la copie du bucket se trouve en clair dans le conteneur, sur un
  tmpfs (mémoire vive), et après une interruption brutale elle y reste jusqu’à l’arrêt du conteneur.
  Les données supprimées restent généralement dans les jeux jusqu’à `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS`
  (14 jours par défaut ; l’interface d’administration affiche la fenêtre et avertit si elle dure plus longtemps que le
  journal d’audit), plus longtemps si des parties d’un jeu échouent de manière répétée (les
  `BACKUP_KEEP` jeux complets les plus récents sont conservés). Si le volume `erasurejournal` est perdu en même temps
  que `pgdata`, la copie non chiffrée du journal des effacements dans `./backups` (uniquement
  avec le profil `backup`) contient toutes les suppressions sauf celles des 5 dernières minutes (pendant une
  exécution de sauvegarde, jusqu’au dump de la base de données de l’application effectué par cette exécution).
- **Chiffrement au repos** : uniquement le secret TOTP (Fernet) et les jeux du profil
  `backup` (age). Postgres, MinIO, Redis et les journaux sont stockés en clair sur l’hôte ;
  le chiffrement du disque relève de la responsabilité de l’exploitant ([PRIVACY.md](PRIVACY.md),
  section 6).
- **Chaîne d’approvisionnement** : sont installés sans vérification d’empreinte, avec des versions transitives résolues lors de la construction : torch (`TORCH_SPEC`) et
  la pile `[worker]` dans le worker CPU (résolue par rapport à ce torch, whisperx sans dépendances ;
  un `pip check` lors de la construction vérifie seulement que l’ensemble est cohérent), dans l’image GPU les
  dépendances de base de `pyproject.toml` (la couche ML, en revanche, est installée avec vérification des empreintes et sans
  résolution à partir de `backend/requirements-gpu.lock` ; sa version actuelle, avec urllib3 2.8.1, a
  été vérifiée sur le matériel cible le 2026-12-21, alignement et diarisation compris, voir GPU.md), et
  partout le backend de construction setuptools.
  Dependabot et les alertes GitHub ne lisent pas les deux fichiers de verrouillage ; les épinglages transitifs n’évoluent qu’avec
  `make lock UV_ARGS=--upgrade` (calendrier : CONTRIBUTING.md). pip-audit vérifie les deux fichiers de verrouillage, mais ni
  les paquets que le worker CPU résout lors de la construction, ni les autres paquets de l’image NGC.
  Les paquets apt, les données NLTK et les poids des modèles (depuis le HF Hub lors de la première utilisation) ne sont épinglés ni par version
  ni par somme de contrôle ; `backend/Dockerfile`, `frontend/Dockerfile`, `backup/Dockerfile` et
  `minio/Dockerfile` appliquent les mises à jour de sécurité Debian ou Alpine lors de la construction (`apt-get upgrade`,
  `apk upgrade`), `backup/Dockerfile` installe en outre `age` et le client MinIO, et
  `minio/Dockerfile` le serveur et le client MinIO depuis Alpine ; ces couches dépendent donc de l’état des
  sources de paquets et ne sont pas reproductibles au bit près. La CI les reconstruit à chaque exécution
  (`OS_UPGRADE_CACHE_BUST`) ; en local, elles restent dans le cache de construction jusqu’à ce qu’une nouvelle valeur dans `.env` ou
  `--no-cache` les renouvelle ([OPERATIONS.md](OPERATIONS.md), « Mises à jour de sécurité lors de la reconstruction ») ; l’image
  de base GPU, le frontend BuildKit (`# syntax=` dans `backend/Dockerfile` ; Dependabot ne lit pas
  cette ligne), torch et la pile ML sont mis à jour à la main.
- **MinIO sans projet amont** : le projet est archivé, et ses images `minio/minio` et `minio/mc`
  ne peuvent plus être téléchargées (Docker Hub : « repository does not exist ») ; les correctifs postérieurs à octobre 2025
  n’existent que dans le successeur commercial. Skriptor construit donc `skriptor/minio`
  (`minio/Dockerfile`) à partir des paquets Alpine 3.25 `minio` (RELEASE.2025-10-15T17-29-55Z, la dernière
  version communautaire ; corrige GHSA-jjjj-jwhf-8rgr, CVE-2025-62506, élevée : élévation de privilèges via les
  politiques de session) et `minio-client` (`mcli`, lié sous le nom `mc`), non modifiés et compilés avec Go 1.27.3.
  Nous avons choisi cette voie parce qu’elle ne modifie presque pas la version du code de MinIO et qu’elle suit le modèle
  de `backup/` ; le passage à un serveur S3 maintenu (ou à un fork maintenu)
  reste à faire, et il fermerait aussi les vulnérabilités sans correctif. Restent ouverts pour cette version :
  GHSA-xh8f-g2qw-gcm7 (moyenne, traversée de répertoires dans l’API REST de stockage interne, corrigée seulement dans
  une révision des sources d’avril 2026 qu’aucune version communautaire ne contient) et, sans correctif,
  GHSA-9c4q-hq6p-c237 et GHSA-hv4r-mvr4-25vw (élevée, écriture d’objets sans signature valide
  via des téléversements avec trailer non signé), GHSA-3rh2-v3gr-35p9 (élevée, métadonnées SSE via les en-têtes de réplication)
  et GHSA-h749-fxx7-pwpg (élevée, DoS mémoire via S3 Select). En mode multi-hôte, l’API S3 est
  publique via Caddy (PUT présigné) ; chaque URL présignée contient l’identifiant de clé d’accès de
  l’utilisateur de service, si bien que tout utilisateur connecté le connaît. Dans ce mode, Caddy rejette donc ce qui déclenche ces
  vulnérabilités et que Skriptor n’envoie jamais (les contournements indiqués dans les avis eux-mêmes) : les téléversements avec
  `X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER` (GHSA-9c4q-hq6p-c237,
  GHSA-hv4r-mvr4-25vw), S3 Select (`?select`, `?select-type` ; GHSA-h749-fxx7-pwpg), et il supprime
  tous les en-têtes `X-Minio-*`, y compris les en-têtes de réplication (GHSA-3rh2-v3gr-35p9).
  GHSA-xh8f-g2qw-gcm7 concerne l’API REST de stockage interne sous `/minio/` (`403` à cet endroit) et
  nécessite en outre le JWT root. Depuis le réseau interne (api, worker, `minio-init`, sauvegarde), les vulnérabilités restent
  accessibles ; en mode sous-chemin (`STORAGE_PROXY_MODE=true`), seul ce réseau atteint MinIO. Les
  avis critiques GHSA-5cx5-wh4m-82fh (OIDC) et GHSA-jv87-32hw-hh99 (LDAP) ne concernent pas Skriptor ;
  MinIO fonctionne ici sans OIDC ni LDAP. Les modules Go avec lesquels Alpine construit MinIO (dans leur état au moment de cette
  version) présentent des avis de sécurité connus que Trivy ne signale pas, parce que c’est un paquet Alpine qui installe les programmes :
  dans le serveur, environ 20 modules (le nombre dépend du scanner), dont golang.org/x/crypto 0.37.0, golang.org/x/net 0.39.0,
  google.golang.org/grpc 1.72.0, go-jose v4.1.0 et le SDK OpenTelemetry 1.35.0 ; dans le client (`mcli`,
  également présent dans l’image de sauvegarde), 8 modules, dont x/crypto 0.40.0, x/net 0.42.0 et grpc 1.71.0 (parmi lesquels
  l’avis critique GHSA-p77j-4mvh-x3m3, qui concerne les serveurs gRPC ; `mcli` n’est qu’un client) ; s’y ajoutent
  les avis de sécurité de la bibliothèque standard de Go 1.27.3 : GO-2026-6859 (corrigé dans Go 1.27.4) ainsi que
  GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051 et GO-2026-7052 (corrigés dans Go 1.27.5).
  Alpine 3.25 dispose de Go 1.27.4 depuis le 2026-11-13 et de Go 1.27.5 depuis le 2026-12-09, mais n’a pas
  recompilé les deux paquets depuis Go 1.27.3 (à la date du 2026-12-19). Ces avis ne seront corrigés que par
  une nouvelle construction Alpine (définir alors une nouvelle valeur de `OS_UPGRADE_CACHE_BUST`) ou par le passage à un autre
  serveur S3.
- **Paquets de l’image de base NGC (worker GPU)** : l’image NGC embarque des outils que le worker
  n’importe jamais et qu’aucun processus du conteneur ne lance (le conteneur ne lance que Celery) : Jupyter
  (jupyter-server, jupyterlab, notebook, nbconvert, mistune, tornado, bleach, soupsieve), black,
  pytest, werkzeug (TensorBoard), onnx, uv, pip, setuptools, wheel, fonttools, pygments et
  flash-attn. Des avis de sécurité sont connus pour leurs versions, certains sans correctif (mistune
  GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn
  GHSA-7g5w-pq96-8c5w). `requirements-gpu.lock` remplace les paquets que le worker charge (urllib3,
  certifi, anyio, filelock, fsspec, requests, protobuf, Pillow et msgpack, que kombu importe au
  démarrage bien que Celery n’accepte ici que du JSON) ; monter la version des autres paquets ou les supprimer modifie
  la couche NGC et relève de la prochaine vérification sur le DGX Spark. Son urllib3 est en 2.8.1,
  comme dans l’API et le worker CPU, ce qui corrige GHSA-3964-798m-7ccq, GHSA-8qhf-47q9-4g2j,
  GHSA-rhw4-jf8v-p749 et GHSA-c576-wqhc-7pm8. La 2.8.1 a été adoptée le 2026-12-21, avant la fin du
  délai de carence de 7 jours (elle est parue le 2026-12-15), sur décision du mainteneur, car deux
  des avis de gravité élevée sont atteignables ici : GHSA-3964-798m-7ccq et GHSA-8qhf-47q9-4g2j (une
  taille de bloc négative ou une réponse gzip en plusieurs membres faisait mettre en mémoire sans
  limite une lecture en flux, ou en répétait les données jusqu’à épuiser la mémoire), et le worker
  lit l’audio depuis MinIO par ce biais. Le torch 2.9.0a0 de NGC présente lui aussi des avis de
  sécurité connus (corrigés dans torch 2.9.0 à 2.13, PYSEC-2026-139 sans correctif ; le worker ne
  charge que des modèles provenant de leurs sources habituelles et ne compile pas de TorchScript) ;
  un torch plus récent nécessite une nouvelle image NGC testée sur le matériel (docs/fr/GPU.md). La
  CI ne peut ni construire ni scanner l’image GPU.
- **Pillow et transformers (workers GPU et CPU)** (à la date du 2026-12-22) : deux avis de sécurité
  qu’aucun chemin de Skriptor n’atteint restent ouverts dans les deux workers. Le fichier de
  verrouillage GPU épingle Pillow 13.0.0 et transformers 5.24.1 ; le worker CPU obtient les mêmes
  versions (Pillow sans épinglage via pyannote.audio et matplotlib, transformers via l’épinglage de
  `[worker]`). Pillow : GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, moyenne ; faible selon Pillow) : une
  division entière ou un modulo de `INT32_MIN` par `-1` dans `ImageMath` sur une image en mode `I`
  fait planter le processus (SIGFPE). Toutes les versions jusqu’à 13.0.0 sont concernées ; le
  correctif est fusionné en amont, mais ne figure encore dans aucune version. Seul `PIL.ImageMath`
  charge le module C concerné, et ni Skriptor ni aucune bibliothèque de la pile du worker ne
  l’appelle ; le worker n’accepte que de l’audio (ffprobe rejette un fichier sans piste audio, ffmpeg
  le décode). transformers : GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808, élevée) : le serveur HTTP
  facultatif `transformers serve` ignore son épinglage `force_model` sur `/load_model` et
  `/v1/audio/transcriptions`, si bien qu’un client peut charger n’importe quel modèle (exécution de
  code uniquement avec `trust_remote_code`). Rien ne lance `transformers serve` : les deux workers
  n’exécutent que Celery et ne publient aucun port, et l’image de l’API ne contient pas
  transformers. La 5.25.0 corrige la faille, mais exige le nouveau paquet `kernels`, que
  `from_pretrained` utilise par défaut ; comme l’image GPU installe son fichier de verrouillage avec
  `--no-deps`, une simple montée de version sauterait silencieusement l’alignement des mots
  (`align_skipped`) pour chaque langue alignée par un modèle Wav2Vec2 de Hugging Face (toutes sauf
  en, fr, de, es et it). Le pip-audit de la CI ignore les deux avis pour le fichier de verrouillage
  GPU, chacun seulement tant que ce fichier épingle la version concernée ; il ne vérifie pas les
  paquets que le worker CPU résout lors de la construction, et le scan Trivy de ce dernier ne
  bloque jamais (il est purement informatif et ne signale que les résultats avec correctif). Pour
  y remédier : transformers 5.25.0 ou plus récent avec `kernels` et `tomlkit` dans le fichier de
  verrouillage (et `USE_HUB_KERNELS=NO`), vérifié sur le DGX Spark, puis une nouvelle version de
  Skriptor ; Pillow 13.1.0 une fois publiée et vieille de 7 jours, vérifiée elle aussi sur le DGX
  Spark, puis une nouvelle version de Skriptor (le worker CPU, qui résout Pillow lors de la
  construction, la reprend à sa prochaine construction). Chaque montée de version retire
  l’exception correspondante de la CI.
- **Images tierces de Compose** (à la date du 2026-12-19) : la CI ne scanne que l’image PostgreSQL
  (à titre informatif seulement, au digest épinglé) ; Dependabot et les alertes GitHub ne voient pas
  leurs paquets. Chacune est épinglée sur le plus récent des digests de son tag qui datent
  de plus de 7 jours (le délai de carence que Dependabot respecte également), sauf PostgreSQL et Keycloak,
  tous deux adoptés le 2026-12-19, avant la fin de ce délai : le digest de PostgreSQL du 2026-12-16
  (le digest plus récent du tag, du 2026-12-17, ne diffère que par son image riscv64) et Keycloak 26.8.3
  du 2026-12-15. Ce qui reste ouvert n’est corrigé que par une
  nouvelle construction en amont ou par une reconstruction de notre part.
  - **Caddy** `caddy:2.11.9-alpine@sha256:003a9780…`, le seul service disposant de ports de l’hôte : le
    binaire Caddy est compilé avec Go 1.27.3 et présente GO-2026-6859 (CVE-2026-97054) : selon l’avis,
    une situation de concurrence dans le `MaxBytesReader` de `net/http` peut faire planter le serveur HTTP/1, et
    `request_body max_size` utilise ce lecteur sur le site S3 et pour `/api/*`, tous deux accessibles depuis
    Internet ; un client sur Internet peut donc faire planter Caddy (Docker le redémarre, `restart: unless-stopped` ; les
    téléversements en cours sont interrompus). Comme à `minio` et à `mcli`, il manque en outre au binaire les correctifs de la
    bibliothèque standard de Go 1.27.5 (GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051,
    GO-2026-7052 : net/http, mime/multipart, encoding/json). En outre : golang.org/x/net 0.60.0 (CVE-2026-78661, GO-2026-6860, GO-2026-6866),
    klauspost/compress 1.20.1 (GO-2026-6865), OpenTelemetry 1.46.0 (GO-2026-6974, GO-2026-6975),
    go-jose v3.0.5 (GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4) et des mises à jour pas encore
    appliquées dans l’image de base Alpine 3.24.4 : OpenSSL 3.5.10 (CVE-2026-107494,
    CVE-2026-124709), busybox jusqu’à 1.37.0-r35 (l’image contient 1.37.0-r31 : CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755), zlib 1.4, zstd, apk-tools.
    De ces CVE de busybox, les deux de `wget` (CVE-2025-60876, CVE-2026-124747) ne sont pas
    atteignables : seul le contrôle de santé de Compose appelle le `wget` de busybox, avec l’URL
    fixe `http://127.0.0.1:8099/` (HTTP sans TLS) sur l’interface de bouclage du conteneur
    lui-même ; ce site répond `ok` sans redirection (aucune URL venue de l’extérieur, aucun
    caractère de contrôle, pas de FTP).
    Il n’existe ni Caddy 2.11.10 ni image reconstruite (dernière construction
    le 2026-11-13). Un Caddy construit localement (image builder officielle avec Go 1.27.5 et `xcaddy`,
    avec `apk upgrade` par-dessus comme dans `backup/`) corrigerait ce problème, mais remplacerait le binaire amont
    du proxy d’entrée, et il n’est pas mis en œuvre ; d’ici là, le correctif arrivera avec la prochaine version de Caddy
    ou une reconstruction, via Dependabot.
  - **PostgreSQL** `postgres:17.12-alpine@sha256:af0fdbc8…` (services `postgres` et
    `keycloak-db`, base de `backup/Dockerfile`, conteneur de test dans `backend/tests/conftest.py` ;
    la CI l’analyse, à titre informatif seulement) : la reconstruction du tag par le projet amont
    du 2026-12-16, sur Alpine 3.25.1. PostgreSQL reste en 17.12 ; ICU 78.1 → 78.3 ne modifie aucune
    collation qu’utilisent les bases de données (elles utilisent le fournisseur libc par défaut,
    qui n’a pas de version de collation sous musl). Les reconstructions du 2026-12-08 et du
    2026-12-16 ont corrigé les résultats Alpine des digests antérieurs : OpenSSL 3.5.10
    (CVE-2026-107494, CVE-2026-124709 et autres), busybox 1.38.0-r9 (CVE-2026-140044), libxml2
    2.13.9-r5 et krb5 1.22.4 (CVE-2026-131917, CVE-2026-131918, CVE-2026-137717, CVE-2026-138338,
    CVE-2026-144713, CVE-2026-144714, CVE-2026-144716, dont trois classés élevés par le NVD).
    Restent ouverts à la date du 2026-12-19 (SBOM de l’image comparé à la base de données de
    sécurité d’Alpine ; l’analyse de la CI montre ce que Trivy signale ; rien n’y est ouvert pour
    OpenSSL 3.5.10) : il manque à busybox 1.38.0-r9 les correctifs de 1.38.0-r10 à 1.38.0-r13 :
    CVE-2026-38753 (utilisation après libération dans `awk`, déni de service au moyen d’un script
    AWK forgé), CVE-2026-38755 (plantage de `ash` au moyen d’un script forgé qui imbrique des
    appels de fonction sans limite), CVE-2025-60876 (`wget` transmet tels quels les caractères de
    contrôle d’une URL, si bien qu’une URL forgée peut injecter des en-têtes dans la requête) et
    CVE-2026-124747 (dépassement de tas lorsque `wget` reprend un téléchargement FTP depuis un
    serveur malveillant). Les services n’exécutent aucun script AWK ou shell venant de
    l’extérieur et n’appellent jamais `wget`. Il manque à krb5 1.22.4 le correctif de 1.22.5
    (CVE-2026-155441, publiée le 2026-12-19 : un client authentifié peut amener kadmind à libérer
    un pointeur invalide lors d’un changement de mot de passe) ; l’image n’exécute pas kadmind, et
    les deux services authentifient les clients réseau par mot de passe (`scram-sha-256`), et non
    par Kerberos. `gosu` 1.20 est compilé avec Go 1.24.6 (dont la vulnérabilité critique
    CVE-2025-68121, environ 60 avis de sécurité de la bibliothèque standard au total) ; il ne
    s’exécute que dans le point d’entrée, pour passer de root à l’utilisateur `postgres`, et ne
    traite aucune entrée provenant de l’extérieur. Les deux services ne sont rattachés qu’au réseau
    interne `data`. Aucune construction du tag ne contient encore un busybox ou un krb5 plus
    récent ; gosu reste ouvert jusqu’à la parution d’une version de gosu compilée avec un Go plus
    récent. `skriptor/backup`
    applique lui-même les mises à jour Alpine et
    supprime gosu.
  - **Redis** `redis:7.4.12-alpine@sha256:7f7d30b7…` (Alpine 3.22.8, construit le 2026-11-12) : il manque
    OpenSSL 3.5.10 (CVE-2026-107494, CVE-2026-124709), les correctifs de busybox jusqu’à 1.37.0-r24
    (l’image contient 1.37.0-r20 : CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876,
    CVE-2026-124747, CVE-2026-38755) et zlib 1.4. Il n’existe ni Redis 7.4.13 ni construction plus récente.
    Redis n’est rattaché qu’au réseau interne `data` et exige un mot de passe. Pour y remédier : une nouvelle
    construction en amont via Dependabot, ou une image légère `FROM <Pin>` avec `apk upgrade` comme dans
    `backup/`.
  - **Keycloak** `quay.io/keycloak/keycloak:26.8.3-0@sha256:d4b6ba7b…` (profil `keycloak`) :
    Keycloak 26.8.3 (image du 2026-12-15) corrige 23 avis de sécurité de Keycloak, dont
    CVE-2026-127227 (critique : prise de contrôle de compte après une connexion via un IdP ; le
    realm fourni n’en a aucun) et CVE-2026-112206 (épuisement de la mémoire sans authentification
    via le point de terminaison PAR, que Caddy transmet). Ses bibliothèques ferment
    GHSA-xxph-c9ww-hj94 (CVE-2026-102554) avec Guava 33.7.2-jre issu de la BOM de Quarkus 3.40.2,
    ainsi que les avis de jackson-databind 2.21.7, du pilote JDBC PostgreSQL 42.7.13, d’ASM 9.10.1
    et de Vert.x 4.5.35 (CHANGELOG) ; le pilote MariaDB 3.5.11 ferme GHSA-fhx5-2xqw-2cgm,
    GHSA-h599-m3w5-9m7x, GHSA-grfq-r75j-rw9x, GHSA-4jq2-8v3c-97w8 et GHSA-wfxr-v78w-p49r
    de la version 3.5.10, un pilote
    que Keycloak n’utilise pas ici, puisque `keycloak-db` est une base PostgreSQL
    (`KC_DB=postgres`). Ses paquets RHEL sont ceux de la reconstruction 26.8.2-5 (2026-12-14) : par
    rapport à 26.8.2-4, seul glibc change, pour 2.34-290.el9_9.2 (RHSA-2026:110819,
    CVE-2026-136270), et sqlite-libs garde le correctif 3.34.1-12.el9_9 (lu dans la base de paquets
    de l’image). Comme toute nouvelle version de Keycloak, elle migre les données des realms à son
    premier démarrage ; revenir à 26.8.2 exige le dump pris avant (OPERATIONS.md, « Épinglage des
    images »). CVE-2026-91403 d’OpenJDK (des certificats d’autorités de certification intermédiaires
    d’eMudhra à clés faibles restaient considérés comme fiables) est corrigée dans cette image :
    l’OpenJDK de RHEL n’a pas de magasin de certificats propre et utilise celui du système, fourni
    par ca-certificates, et l’image contient ca-certificates 2026.2.92_v9.0.319-90.3.el9_8
    (RHSA-2026:88459, CVE-2026-114406), qui retire les autorités racines ayant signé ces autorités
    intermédiaires. Red Hat corrige le problème pour l’OpenJDK de RHEL avec cette mise à jour et
    classe java-21-openjdk dans RHEL 9 en « Will not fix » pour CVE-2026-91403 ;
    java-21-openjdk-headless 21.0.13.1.2-1.2.el9 reste donc tel quel dans l’image. Encore ouverts :
    des paquets RHEL 9 pour lesquels Red Hat n’a pas encore de correctif. Clair de quay.io n’a pas
    encore analysé 26.8.3 ; pour 26.8.2-5, dont les paquets sont les mêmes, il signale pcre2
    10.40-7.el9_8 avec trois résultats élevés (CVE-2026-89161, CVE-2026-86145, CVE-2026-103111) et
    des résultats moyens et faibles dans glibc, libgcc, sqlite-libs, coreutils, sed, ncurses et
    zlib. Seule libselinux charge pcre2, et coreutils, findutils et sed utilisent libselinux ; le
    script de démarrage `kc.sh` ne les appelle que sur sa propre ligne de commande et ses propres
    réglages, et l’environnement d’exécution Java ne dépend d’aucune de ces deux bibliothèques.
    Encore ouvert aussi, comme dans 26.8.2 : OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m,
    moyenne : temps CPU quadratique lors de l’analyse d’un en-tête W3C `tracestate` ; corrigée dans
    1.67.0). Le traçage de Keycloak est une option de construction, que keycloak/Dockerfile laisse à
    sa valeur par défaut, désactivée.
  - **Prometheus** `prom/prometheus:v3.13.7@sha256:51c6c8c4…` (uniquement avec le profil `observability`, uniquement
    sur le réseau interne) : comme 3.13.6, cette version est compilée avec Go 1.26.11 et ne contient donc pas les
    correctifs de Go 1.26.12 (GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 ; les deux
    derniers aussi dans golang.org/x/net 0.62.0). Sa liste de modules contient en outre go-openapi/swag/yamlutils 0.26.0
    (GHSA-hwp8-w8pv-xq8f : alias YAML développés sans limite) ; Prometheus ne lit du YAML que dans les deux
    fichiers montés. Aucune version 3.13 avec ces correctifs n’existe encore ; Dependabot proposera la prochaine
    version corrective. La version 3.13.6 a été sautée : elle n’existe qu’en tant que `v3.13.6-distroless`, dont
    l’index désigne chaque plateforme comme `linux/amd64`, si bien que les hôtes arm64 ne peuvent pas la récupérer.
  - **Image de sauvegarde** (`skriptor/backup`, sur Alpine 3.25 comme sa base PostgreSQL) : `age`
    1.4.0 d’Alpine est compilé avec Go 1.27.4 et contient golang.org/x/crypto 0.55.0 (GO-2026-6354,
    GO-2026-6355 : DoS via les canaux SSH ; age ne fait que lire des clés SSH et n’ouvre aucune
    connexion SSH) ainsi que les avis de sécurité de la bibliothèque standard que corrige Go 1.27.5
    (GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 : net/http,
    mime/multipart, encoding/json ; age n’ouvre aucune connexion réseau et ne traite que les données
    de la sauvegarde elle-même). `mcli` est le même paquet que dans `skriptor/minio` (voir « MinIO sans projet
    amont »), compilé avec Go 1.27.3 : il lui manque les mêmes correctifs de la bibliothèque
    standard, ainsi que celui de GO-2026-6859 (corrigé dans Go 1.27.4). Alpine 3.25 ne propose pas de
    paquets plus récents (à la date du 2026-12-19). Trivy ne signale ni l’un ni l’autre (paquets
    Alpine), de sorte que le contrôle bloquant de l’image est au vert alors que ces programmes ne
    sont pas exempts d’avis de sécurité. `skriptor/frontend`, `skriptor/minio` et cette image
    appliquent les mises à jour d’Alpine lors de leur construction (`apk upgrade`). Sur amd64, la
    plateforme pour laquelle la CI construit, elles obtiennent busybox 1.38.0-r13, qui corrige les
    quatre CVE du 1.38.0-r9 de leurs images de base ; sur arm64, elles obtiennent toujours busybox
    1.38.0-r9, car Alpine n’a pas mis à jour son index de paquets aarch64 pour 3.25 depuis le
    2026-12-15 (à la date du 2026-12-19). Des trois, seule `skriptor/minio` appelle le `wget` de
    busybox : dans son contrôle de santé de Compose, avec l’URL fixe
    `http://127.0.0.1:9000/minio/health/live` (HTTP sans TLS) sur l’interface de bouclage du
    conteneur lui-même ; les deux CVE de `wget` (CVE-2025-60876, CVE-2026-124747) ne sont donc
    pas atteignables sur arm64. La base de cette image contient déjà krb5 1.22.4 ; sur amd64, elle
    obtient en outre krb5 1.22.5 (CVE-2026-155441, voir PostgreSQL), sur arm64 pas encore. Une
    reconstruction avec une nouvelle valeur de `OS_UPGRADE_CACHE_BUST` récupère les correctifs de
    busybox et de krb5 dès que cet index les contient.
- **Paquets Debian sans correctif dans le worker CPU** : pour les paquets de Debian 13 (trixie), il existe des résultats
  sans correctif, dont des CVE de ffmpeg/libav* que Debian reporte pour trixie (pas de DSA) et
  CVE-2026-6653 dans libxml2, ainsi que plusieurs résultats HIGH. Le contrôle Trivy ignore délibérément les résultats sans correctif
  (`--ignore-unfixed` ; le scan du worker est de toute façon purement informatif), et Dependabot et
  les alertes GitHub ne voient pas les paquets Debian. ffmpeg décode les fichiers téléversés par d’autres
  utilisateurs ; le worker encadre ce traitement (`-t`, `-fs` et un délai d’expiration,
  `app/transcription/pipeline.py`) et s’exécute sans root (uid 10001), sans capabilities, avec
  `no-new-privileges` et un système de fichiers racine en lecture seule. Pour y remédier : dès que trixie-security publie un correctif,
  une reconstruction avec une nouvelle valeur de `OS_UPGRADE_CACHE_BUST` l’intègre ([OPERATIONS.md](OPERATIONS.md),
  « Mises à jour de sécurité lors de la reconstruction ») ; la CI construit de cette manière à chaque exécution. C’est ainsi
  que se ferme la vulnérabilité critique CVE-2026-135736 dans ffmpeg/libav* 7:7.1.5-0+deb13u1 : DSA-6684-1
  (2026-12-05) l’a corrigée dans 7:7.1.6-0+deb13u1.
- **Dépendances des outils SAST** (`ci/requirements-sast.txt`, uniquement dans le job CI `sast`) :
  Semgrep 1.189.0 épingle `mcp==1.29.0` et `wcmatch~=8.3`, et des
  avis de sécurité existent pour les deux. mcp (GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23,
  GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv) : vulnérabilités dans le client OAuth, dans la
  vérification des jetons bearer, dans les transports HTTP et dans les sessions du serveur MCP ; `semgrep scan` ne lance
  ni serveur MCP ni client MCP. wcmatch 8.5.2 (GHSA-53pm-wgxf-c6qf) :
  temps d’exécution polynomial lors de la comparaison d’un nom de fichier forgé avec des motifs contenant plusieurs
  `*` ; au pire, un tel nom de fichier dans une pull request ralentit le job jusqu’à ce qu’il atteigne sa
  limite de temps de 15 minutes. mcp 1.30.0
  et wcmatch 11.2 n’arriveront qu’avec une version de Semgrep qui assouplit les épinglages ; d’ici
  là, les alertes sont fermées avec ce motif.
- **Dépendances dans les GitHub Actions** : les actions épinglées par SHA embarquent des paquets npm
  que ne voient ni les alertes Dependabot ni les audits de la CI (vérifié dans le code `dist/`
  construit de chaque action, pas seulement dans son fichier de verrouillage). Parmi ces actions,
  toutes les actions JavaScript sauf actions/setup-node v7.2.0 (undici 6.29.1) embarquent un
  undici concerné par GHSA-2m5v-pch6-74hx (élevée : une fonction passée dans l’option `tls`
  d’`Agent`, comme un `checkServerIdentity` personnalisé, est perdue, tandis que les vérifications
  de certificat par défaut de Node restent actives ; aucun bundle ne contient de
  `checkServerIdentity` personnalisé) : actions/checkout v7.0.1 undici 6.27.0,
  actions/setup-python v7.1.0 6.29.0, astral-sh/setup-uv v10.4.2 6.24.1 et 8.11.0,
  docker/setup-buildx-action v4.4.1 et docker/build-push-action v7.4.0 6.28.0, et dans le workflow
  Pages, actions/configure-pages v6.0.0 5.28.4, actions/deploy-pages v5.0.1 5.28.2 et 6.19.2,
  ainsi qu’actions/upload-artifact v7.0.0 6.23.0 (appelée par l’action composite
  actions/upload-pages-artifact). Aucune de ces copies n’est à jour (corrigées : 6.29.2 et 8.14.1,
  du 2026-12-04), et chacune entre dans le périmètre d’autres avis undici : ceux de la base de
  GitHub et, depuis le 2026-11-05, des avis de dépôt de nodejs/undici que la base n’a pas encore.
  Par copie, le nombre total d’avis undici et ceux de gravité élevée (ceux de gravité moyenne ou
  faible sont seulement comptés) : 6.29.1 (setup-node) 4, avec GHSA-fgj4-8x8v-fqhm et
  GHSA-5p8q-mfqp-v63m (une redirection vers une autre origine vérifie le certificat avec le premier
  nom d’hôte ; `EnvHttpProxyAgent` abandonne les options TLS de la cible) et GHSA-h5rf-4xrf-76mc
  (une réponse HTTP/1.1 forgée arrête le processus) ; 6.29.0 (setup-python) 9, avec ces trois avis
  et GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm et GHSA-xjj6-f33q-929c ; 6.27.0 (checkout) 15 et
  6.28.0 (actions Docker) 12, avec ces six avis et GHSA-rfgv-xxqx-mfg5 ; 6.24.1 (setup-uv) 17, avec
  GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5,
  GHSA-vxpw-j846-p89q, GHSA-fgj4-8x8v-fqhm et GHSA-5p8q-mfqp-v63m ; 6.23.0 (upload-artifact) 22 et
  6.19.2 (deploy-pages) 24, avec GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-rfgv-xxqx-mfg5,
  GHSA-vxpw-j846-p89q, GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q,
  GHSA-fgj4-8x8v-fqhm et GHSA-5p8q-mfqp-v63m, et pour 6.23.0 aussi GHSA-xjj6-f33q-929c ; 5.28.4
  (configure-pages) 19 et 5.28.2 (deploy-pages) 22, avec GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm,
  GHSA-vxpw-j846-p89q, GHSA-v9p9-hfj2-hcw8 et GHSA-vrm6-8vpv-qv8q ; 8.11.0 (setup-uv) 25, avec
  GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-fgj4-8x8v-fqhm,
  GHSA-5p8q-mfqp-v63m, GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg,
  GHSA-mf4q-95qj-5v8f et GHSA-w33r-f3gw-3gch. Toutes les actions JavaScript épinglées sauf
  actions/checkout, y compris setup-node 7.2.0, embarquent aussi d’autres paquets avec des avis de
  gravité allant
  jusqu’à élevée, dont fast-xml-parser, minimatch, brace-expansion, smol-toml, lodash et uuid. Les
  avis critiques concernent deux paquets : handlebars 4.7.9 dans les deux actions Docker
  (GHSA-8r5x-fm3f-whwj, GHSA-p8wg-vrv2-v86f : injection de JavaScript via un objet AST forgé ou,
  avec `allowProtoMethodsByDefault`, via un modèle forgé ; build-push-action ne compile, sans
  cette option, que les chaînes de modèle de ses entrées `context` et `build-contexts`, qui
  proviennent du fichier de workflow, et setup-buildx-action ne compile aucune entrée) et
  form-data 4.0.0 dans deploy-pages (GHSA-fjxv-7rqg-78g4 : délimiteur multipart prévisible).
  trivy-action est une action composite sans bundle propre, et les actions qu’elle appellerait
  (aquasecurity/setup-trivy, actions/cache) ne s’exécutent pas, car la CI définit
  `skip-setup-trivy: true` et `cache: false`. Les actions ne s’exécutent que sur des runners
  GitHub, à destination de GitHub et des registres de paquets : dans `ci.yml` avec
  `contents: read` ; dans `pages.yml`, le job de construction a en plus `pages: read`, et seul le
  job de déploiement a `pages: write` et `id-token: write`, nécessaires pour publier le site.
  Aucune action n’a de version plus récente avec des correctifs ; les correctifs arriveront avec
  les nouvelles versions des actions.

### Vue d'ensemble : avis de sécurité connus, actuellement impossibles à corriger

À la date du 2026-12-19 (lignes Pillow et transformers : 2026-12-22) ; les raisons et l’accessibilité des vulnérabilités sont détaillées dans les points ci-dessus. Les
alertes GitHub correspondantes sont fermées avec le motif indiqué dans ce tableau.

| Composant | Avis de sécurité | Pourquoi encore ouvert | Résolu par |
|---|---|---|---|
| Serveur MinIO RELEASE.2025-10-15T17-29-55Z (`skriptor/minio`) | GHSA-9c4q-hq6p-c237, GHSA-hv4r-mvr4-25vw, GHSA-3rh2-v3gr-35p9, GHSA-h749-fxx7-pwpg (sans correctif), GHSA-xh8f-g2qw-gcm7 (correctif dans aucune version communautaire) | projet archivé, aucune version avec correctif ; en mode multi-hôte, Caddy rejette les requêtes qui les déclenchent, GHSA-xh8f nécessite `/minio/` (`403` à cet endroit) et le JWT root | passage à un serveur S3 maintenu |
| Modules Go des paquets Alpine `minio`, `minio-client` (`mcli`), `age` | dont golang.org/x/crypto, golang.org/x/net, google.golang.org/grpc (GHSA-p77j-4mvh-x3m3), go-jose v4, SDK OpenTelemetry ; Go 1.27.3 (`minio`, `mcli`) : GO-2026-6859, GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 ; Go 1.27.4 (`age`) : les mêmes sans GO-2026-6859 | paquets les plus récents dans Alpine 3.25, pas encore recompilés avec Go 1.27.5 ; Trivy ne les signale pas | nouvelle construction Alpine, puis nouvelle valeur de `OS_UPGRADE_CACHE_BUST` |
| Caddy 2.11.9 (`caddy:2.11.9-alpine`) | Go 1.27.3 : GO-2026-6859 (CVE-2026-97054), GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 ; modules Go : GO-2026-6860, GO-2026-6866, GO-2026-6865, GO-2026-6974, GO-2026-6975, GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4 ; x/net : CVE-2026-78661 ; Alpine : CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib | aucune version de Caddy ni reconstruction de l’image ; Caddy construit localement non mis en œuvre | Caddy 2.11.10 ou une reconstruction (Dependabot) |
| PostgreSQL 17.12 (`postgres:17.12-alpine`, `sha256:af0fdbc8…`) | Alpine : busybox CVE-2026-38753, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 ; krb5 1.22.4 : CVE-2026-155441 ; gosu (Go 1.24.6) : CVE-2025-68121 et autres | busybox 1.38.0-r10 ou plus récent dans aucune construction pour l’instant ; krb5 1.22.5 n’existe que depuis le 2026-12-19, dans aucune construction pour l’instant ; gosu sans version plus récente | busybox et krb5 : une reconstruction ultérieure ; gosu : nouvelle version de gosu |
| Redis 7.4.12 (`redis:7.4.12-alpine`) | Alpine : CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib 1.4 (pas encore appliqué) | ni Redis 7.4.13 ni reconstruction | reconstruction en amont ou image construite localement avec `apk upgrade` |
| Keycloak 26.8.3 (`26.8.3-0`) | RHEL 9 : pcre2 CVE-2026-89161, CVE-2026-86145, CVE-2026-103111 et des résultats moyens et faibles dans glibc, libgcc, sqlite-libs, coreutils, sed, ncurses et zlib ; OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m) | Red Hat n’a pas encore de paquets corrigés ; aucune version de Keycloak avec OpenTelemetry 1.67 | une reconstruction de Keycloak avec des paquets corrigés (Dependabot) ; une version de Keycloak avec OpenTelemetry 1.67 ou plus récente |
| Prometheus 3.13.7 | Go 1.26.11 : GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 (les deux derniers aussi dans golang.org/x/net 0.62.0) ; go-openapi/swag GHSA-hwp8-w8pv-xq8f | aucune version 3.13 avec ces correctifs (au 2026-12-19) | prochaine version corrective 3.13 (Dependabot) |
| Debian 13 dans le worker CPU | ffmpeg/libav* : des CVE que Debian reporte pour trixie (pas de DSA) ; CVE-2026-6653 (libxml2) et d’autres résultats HIGH sans correctif | pas de correctif dans trixie-security | reconstruction avec une nouvelle valeur de `OS_UPGRADE_CACHE_BUST` après le correctif Debian |
| torch NGC 2.9.0a0+nv25.10 (worker GPU) | GHSA-63cw-57p8-fm3p (CVE-2026-24747), GHSA-qfhq-4f3w-5fph, GHSA-rrmf-rvhw-rf47, GHSA-vgrw-7cvw-pwgx, PYSEC-2026-139 (sans correctif) | uniquement avec une nouvelle image NGC, qui doit être testée sur le DGX Spark | mise à jour NGC avec test sur le matériel |
| Outils de l’image NGC (worker GPU) | dont mistune GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn GHSA-7g5w-pq96-8c5w | font partie de la couche NGC, jamais chargés par le worker ; les supprimer modifie `Dockerfile.gpu` | prochaine vérification sur le DGX Spark |
| Pillow 13.0.0 (workers GPU et CPU) | GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, sans correctif) | correctif dans aucune version pour l’instant (annoncé pour la 13.1.0) ; seul `ImageMath` est concerné, que rien n’appelle dans les workers ; la CI l’ignore pour le fichier de verrouillage GPU tant que celui-ci épingle 13.0.0 | Pillow 13.1.0, vieille de 7 jours, vérifiée sur le DGX Spark, et une nouvelle version de Skriptor |
| transformers 5.24.1 (workers GPU et CPU) | GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808) | le correctif de la 5.25.0 exige le nouveau paquet `kernels`, sans lequel l’image GPU saute l’alignement pour la plupart des langues ; seul `transformers serve` est concerné, que rien ne lance ; la CI l’ignore pour le fichier de verrouillage GPU tant que celui-ci épingle 5.24.1 | 5.25.0 ou plus récent avec `kernels` dans le fichier de verrouillage, vérifié sur le DGX Spark, et une nouvelle version de Skriptor |
| whisperx 3.8.7rc1 (métadonnées du paquet) | une installation avec dépendances entraîne torch 2.8.0 : GHSA-63cw-57p8-fm3p, GHSA-qfhq-4f3w-5fph, GHSA-vgrw-7cvw-pwgx, GHSA-rrmf-rvhw-rf47 | whisperx épingle `torch~=2.8.0`, et aucune version n’assouplit cette contrainte ; les deux images l’installent avec `--no-deps` (CONTRIBUTING.md) | version de whisperx avec des épinglages assouplis |
| Paquets npm dans les GitHub Actions | undici, gravité élevée (par copie dans l’entrée) : GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q, GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q, GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m, GHSA-h5rf-4xrf-76mc (les trois derniers aussi dans setup-node 7.2.0), GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg, GHSA-mf4q-95qj-5v8f, GHSA-w33r-f3gw-3gch (undici 8.11.0 de setup-uv), plus des avis de gravité moyenne et faible ; critiques : handlebars GHSA-8r5x-fm3f-whwj, GHSA-p8wg-vrv2-v86f (actions Docker), form-data GHSA-fjxv-7rqg-78g4 (deploy-pages) ; d’autres avis, dont fast-xml-parser, minimatch, brace-expansion, smol-toml, lodash et uuid | pas de versions plus récentes des actions avec correctif ; aucune action ne passe de `checkServerIdentity` personnalisé ; handlebars ne compile que des chaînes de modèle du fichier de workflow | nouvelles versions des actions |
| Dépendances de Semgrep dans le job CI `sast` | mcp : GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23, GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv ; wcmatch : GHSA-53pm-wgxf-c6qf | Semgrep 1.189.0 épingle mcp 1.29.0 et wcmatch 8.x ; le code MCP ne s’exécute pas pendant le scan, et wcmatch ralentit au pire le job | version de Semgrep avec des épinglages assouplis |

## Revues adverses et risques résiduels

Deux revues de sécurité adverses en plusieurs étapes (détection → vérification indépendante) ont été menées.
**Tour 1 :** 12 résultats confirmés — tous corrigés. **Tour 2** (après sous-chemin/proxy de stockage/state OIDC) :
6 résultats confirmés — corrigés :

- **CSRF/fixation de la connexion OIDC** : state lié au navigateur (cookie de state HttpOnly, vérifié dans le callback).
- **Usurpation de X-Forwarded-For** : le Caddy frontal écrase XFF avec la véritable IP du client ; le Caddy de sous-chemin n’accepte XFF
  que depuis `TRUSTED_PROXIES` (par défaut `private_ranges` ; en exploitation, restreignez-le au réseau du proxy externe) et
  transmet exactement une IP client (`{client_ip}`) à l’API/Keycloak ; le proxy externe écrase XFF.
- **Limite de taille des téléversements (TOCTOU)** : le worker télécharge en flux avec une limite d’octets et s’interrompt en cas de dépassement de la limite.
- **Rejeu TOTP** : les codes de connexion sont à usage unique (suivi des pas de temps dans Redis).
- **Message empoisonné (poison pill)** : un compteur de nouvelles livraisons interrompt les boucles de plantage sans fin après 3 tentatives.
- **Worker GPU** : `cap_drop: ALL` ajouté.

**Risques résiduels délibérément acceptés (faibles) :**
- **Jeton HF et mot de passe SMTP au choix via `.env`** au lieu d’un secret Docker — Compose les transmet
  alors sous forme de variables d’environnement uniquement là où ils sont nécessaires (visibles via
  `docker inspect` ; protégez `.env` avec `chmod 600`) : le jeton HF aux workers, le
  mot de passe SMTP aux workers et à l’API (e-mails d’approbation en mode pilote). migrate et maintenance
  ne reçoivent ni l’un ni l’autre, et l’API ne reçoit que l’option `DIARIZATION_ENABLED` au lieu du jeton. Pour éviter
  cette visibilité : placez les valeurs respectivement dans `secrets/hf_token` et `secrets/smtp_password`, et laissez les
  variables vides dans `.env`. Une variable d’environnement vide est considérée comme non définie
  (`env_ignore_empty`) ; une variable non vide est prioritaire sur le fichier. Avec le jeton dans le fichier,
  définissez `DIARIZATION_ENABLED=true`, sinon l’interface web ne propose pas la reconnaissance des locuteurs.
  `SMTP_USER` reste dans `.env`. L’envoi des e-mails se fait au mieux et n’affecte jamais le
  résultat de la tâche ; les e-mails contiennent le statut et un lien (le nom du fichier uniquement avec
  `NOTIFY_INCLUDE_FILENAME=true`), mais ni transcriptions, ni identifiants, ni données de session, et ne sont envoyés
  qu’aux adresses confirmées des comptes qui ne les ont pas désactivés (`app/notifications.py`).
- **`CONFIG` de Redis activé** — une utilisation abusive nécessite déjà le mot de passe Redis (secret, réseau interne).
  Pour la production, `rename-command CONFIG ""` (commentaire dans `redis/redis.conf`).
- **`FORWARDED_ALLOW_IPS`** (par défaut : plages privées au lieu de `*`) — uvicorn n’accepte `X-Forwarded-*` que de
  pairs privés (Docker) et retient l’adresse XFF non fiable la plus à droite ; seul un conteneur déjà
  compromis sur le réseau interne (p. ex. le worker) pourrait encore usurper directement une adresse.

## Tests et CI

Les tests du backend (`backend/tests/`, pytest) couvrent la logique pure critique pour la sécurité par des tests unitaires
(hachage et politique des mots de passe, jetons CSRF, TOTP, portée des cookies/dérivation CORS, fail-fast en production,
filtre de rôles OIDC, validation des jetons OIDC (signature et algorithme, `iss`/`aud`/`exp`, nonce) face à un
IdP de test, en-têtes de sécurité de l’application, CSP dans les Caddyfiles, confiance dans les en-têtes de proxy, validation des schémas,
noms des fichiers téléchargés, `ffprobe` et décodage borné, realm Keycloak et Caddyfiles, fichiers de verrouillage et
épinglage des images, vérification TLS lors de l’envoi d’e-mails auprès d’un relais de test local) et testent l’API par des
tests d’intégration sur de vraies instances PostgreSQL 17 + Redis 7 (testcontainers, images Compose épinglées ; MinIO
et le broker Celery remplacés par des doublures) : connexion/verrouillage, limites de débit et CLI de déverrouillage, application des contrôles CSRF/origine,
RBAC, isolation entre utilisateurs (IDOR), règles de protection des administrateurs (dernier administrateur, suppression par l’utilisateur, rôles SSO),
provisionnement SSO, connexion SSO du démarrage jusqu’à la déconnexion face à l’IdP de test (state lié au navigateur
et à usage unique, PKCE, jetons rejetés, collision d’adresses e-mail, chemin de retour, rafraîchissement du jeton),
`create-admin`, quotas, l’API des tâches, le proxy de stockage (téléversement et téléchargement via l’API, y compris en
mode sous-chemin) et la suppression des tâches et des comptes (deux phases, tâches en cours, erreurs de stockage,
pseudonymisation de l’audit, résidus dans Redis ; les fonctions de suppression strictes du stockage sous forme de tests unitaires face à
un client MinIO simulé), le journal des effacements (une entrée par suppression, mise en miroir et troncature du
fichier, rejeu après une restauration, migration `0007`), les droits du rôle de base de données restreint
(`POSTGRES_APP_USER`) et le service de sauvegarde (`skriptor-backup` et `restore-probe` face à des bouchons :
chiffrement de chaque fichier, conservation selon `BACKUP_KEEP` y compris les jeux complets, copie du
journal des effacements, interruption sans résidus en clair, contrôle de santé). Un autre test d’intégration démarre
l’image Redis épinglée avec la commande et le durcissement de `docker-compose.yml` : Redis s’exécute en tant que `redis`
sans capabilities et reprend d’anciennes données appartenant à root. Les tests couvrent le backend (`app/`) et le
frontend (`src/`) ligne par ligne et branche par branche ; la CI échoue en dessous de 98 %
(backend, lignes et branches cumulées) ou en dessous de 95 % des lignes ou des branches
(frontend). CI (`.github/workflows/ci.yml`) : lint ruff +
format, pytest (unitaires + intégration) avec les versions verrouillées, vérification des types du frontend, Vitest,
build du frontend, validation Compose sur tous les profils (y compris le câblage de `POSTGRES_APP_USER`),
`caddy validate` des deux Caddyfiles, `scripts/test-kc-admin-block.sh`,
`scripts/test-caddy-log-redaction.sh`, la vérification du tag CTranslate2, ainsi que les scans décrits dans « Chaîne d’approvisionnement »
et l’analyse statique (job `sast`, « Analyse statique (SAST) »).
Le test de fumée E2E dans le navigateur `scripts/e2e_smoke.py` s’exécute manuellement contre une pile en cours d’exécution (pas
dans la CI).
**Limitation connue :** ne sont pas couverts automatiquement le flux OIDC face à un véritable Keycloak
(l’IdP de test émet de véritables jetons RS256 mais remplace Keycloak lui-même), MinIO/les URL présignées, la
chaîne de traitement du worker et l’image GPU.
