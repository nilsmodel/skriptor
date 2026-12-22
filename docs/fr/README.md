[English](../../README.md) · [Deutsch](../de/README.md) · **Français**

# Skriptor

**Transcription WhisperX et diarisation des locuteurs, auto-hébergées et multi-utilisateurs — une application web sécurisée avec comptes locaux et SSO Keycloak.**

Skriptor transforme l’audio et la vidéo en transcriptions précises au niveau du mot, avec
étiquettes de locuteurs (SRT · VTT · TXT · TSV · JSON), au moyen d’une interface web épurée. Il
intègre la chaîne de traitement [WhisperX](https://github.com/m-bain/whisperX) (faster-whisper +
alignement + diarisation [pyannote](https://github.com/pyannote/pyannote-audio)) dans un
backend-for-frontend FastAPI durci, une application monopage React et une pile Docker Compose que
vous pouvez exécuter sur votre propre matériel.

Fonctionne en local sous macOS (Apple Silicon, CPU) pour le développement et, en production, sur
un **NVIDIA DGX Spark** (GB10 Grace-Blackwell) ou sur tout hôte doté d’un GPU CUDA — la même
pile Compose, le basculement se faisant par un profil.

[![CI](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml/badge.svg)](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](../../LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![React 18](https://img.shields.io/badge/react-18-61dafb)
[![NVIDIA Blackwell / DGX Spark ready](https://img.shields.io/badge/NVIDIA-Blackwell%20%2F%20DGX%20Spark%20ready-76B900?logo=nvidia&logoColor=white)](GPU.md)

---

## Qu'est-ce que Skriptor ?

Skriptor est un **service de transcription auto-hébergé** destiné aux équipes. Les utilisateurs
téléversent des enregistrements depuis le navigateur ; un worker GPU/CPU les transcrit avec
WhisperX, aligne les mots sur des horodatages, identifie en option qui a parlé à quel moment et
stocke les résultats en vue de leur téléchargement. Il est conçu pour être exploité au sein de
votre propre infrastructure, afin que les enregistrements audio sensibles n’échappent jamais à
votre contrôle.

Caractéristiques principales :

- **Multi-utilisateur avec isolation entre utilisateurs** — chaque utilisateur ne voit que ses
  propres tâches ; les administrateurs voient tout et gèrent les utilisateurs.
- **Deux modes d’authentification côte à côte** — comptes locaux Argon2id **et** authentification
  unique Keycloak OIDC, qui partagent un même modèle de sessions côté serveur et de RBAC (modèle
  backend-for-frontend / BFF ; le navigateur détient un cookie de session opaque et un cookie
  CSRF, les jetons d’accès et d’actualisation OIDC restent côté serveur).
- **La sécurité avant tout** — protection CSRF, limitation de débit, verrouillage des comptes, 2FA
  TOTP facultative, en-têtes de sécurité stricts, segmentation du réseau, secrets Docker,
  conteneurs applicatifs sans root, ainsi que `cap_drop: ALL` et un système de fichiers racine en
  lecture seule pour tous les services sauf Keycloak. Voir [docs/fr/SECURITY.md](SECURITY.md).
- **Une pile, deux profils de calcul** — le même projet Compose exécute un worker CPU pour le
  développement et un worker CUDA pour le DGX Spark.
- **Paramètres par défaut favorables à la protection des données** — durées de conservation
  configurables avec un aperçu de ce qu’une exécution supprimerait, enregistrements source
  supprimés à la fin de leur tâche, export des données et suppression du compte en libre-service,
  et un guide de protection des données pour les exploitants. Voir
  [Protection des données](#protection-des-données) ci-dessous.

## Fonctionnalités

- 🎙️ **Transcription** avec WhisperX (faster-whisper) et **alignement** précis au mot près.
- 👥 **Diarisation des locuteurs** via pyannote (nécessite un jeton HuggingFace).
- 🎬 **Prise en charge de nombreux formats** : audio (mp3, wav, m4a, flac, ogg, opus, …) et
  vidéo (mp4, mov, mkv, webm, …) — la piste audio est extraite avec ffmpeg.
- 📤 **Téléversement direct de fichiers volumineux** (présigné, jusqu’à 5 Go) vers le stockage
  objet ; un mode proxy fait passer les téléversements par l’API pour les déploiements à origine
  unique.
- 📄 **Formats de sortie** : SRT, VTT, TXT, TSV, JSON.
- 🔐 **Deux modes d’authentification** : comptes locaux Argon2id **et** Keycloak OIDC (PKCE,
  client confidentiel, sessions serveur opaques).
- 🛡️ **RBAC** (user/admin), protection CSRF, limitation de débit par IP, verrouillage par compte,
  **2FA TOTP** facultative et journal d’audit structuré.
- 👤 **Multi-utilisateur** avec isolation entre utilisateurs et gestion des utilisateurs par les
  administrateurs.
- 🚦 **Mode pilote facultatif** : les nouveaux comptes SSO attendent l’approbation d’un
  administrateur et ne voient jusque-là qu’une page d’attente ; les administrateurs les
  approuvent ou les refusent dans la gestion des utilisateurs (approbation également possible avec
  `make approve`). `OIDC_REQUIRED_ROLES` permet en option de n’admettre que les comptes SSO dotés
  d’un rôle donné.
- 🌗 Sélecteur de **thème clair / sombre / automatique** (mémorisé) et **interface trilingue**
  (allemand/anglais/français) avec sélecteur de langue ; tous les textes de l’interface se
  trouvent dans des fichiers de langue YAML.
- 🎨 **Personnalisation de la marque (marque blanche)** via les variables d’environnement
  `BRAND_*` (nom, organisation, logos, couleurs d’accent), fournie à la SPA sous `/api/branding`
  — changez de marque sans recompiler.
- ✉️ **Notifications par e-mail facultatives** — le worker envoie un e-mail au propriétaire de la
  tâche lorsqu’une transcription assez longue se termine (configuration via `SMTP_*`) : par
  défaut uniquement le statut et un lien, à des adresses vérifiées, avec possibilité de
  désactivation pour chaque utilisateur.
- 🖥️ **Prêt pour NVIDIA DGX Spark / Blackwell** — une image de worker CUDA dédiée
  (`Dockerfile.gpu`, CTranslate2 construit à partir des sources en PTX Hopper (`9.0+PTX`), compilé à la volée (JIT) pour Blackwell `sm_121`) ; voir
  [docs/fr/GPU.md](GPU.md).
- 🐳 **Docker Compose** avec profils CPU/GPU, TLS automatique (Caddy), segmentation du réseau et
  secrets Docker.

L’architecture, la conception de l’authentification et les mesures de sécurité sont documentées
dans [docs/fr/ARCHITECTURE.md](ARCHITECTURE.md) et
[docs/fr/SECURITY.md](SECURITY.md).

> **Langues :** le README et les guides détaillés sous [`docs/`](../)
> (architecture, sécurité, exploitation, procédures d’exploitation, protection des données, GPU)
> sont rédigés en anglais, avec des versions allemandes dans [`docs/de/`](../de/) et des versions
> françaises dans [`docs/fr/`](../fr/) (sélecteur en haut de chaque page).
> [CONTRIBUTING.md](../../CONTRIBUTING.md) et [CHANGELOG.md](../../CHANGELOG.md) n’existent qu’en anglais.

## Captures d'écran

| Tableau de bord — téléversement et liste des tâches | Détail d’une tâche — transcription avec étiquettes de locuteurs |
|---|---|
| ![Tableau de bord de Skriptor](../img/dashboard.png) | ![Détail d’une tâche Skriptor avec sa transcription](../img/job-detail.png) |

| Administration — gestion des utilisateurs | Tableau de bord (thème sombre) |
|---|---|
| ![Gestion des utilisateurs dans l’administration de Skriptor](../img/admin.png) | ![Tableau de bord de Skriptor, thème sombre](../img/dashboard-dark.png) |

| Connexion (clair · allemand) | Connexion (sombre · français) |
|---|---|
| ![Connexion à Skriptor, thème clair](../img/login.png) | ![Connexion à Skriptor, thème sombre](../img/login-dark.png) |

L’interface est trilingue (allemand/anglais/français), avec un sélecteur de thème
(clair/sombre/automatique) et une personnalisation de la marque (marque blanche) — le logo
factice neutre ci-dessus se remplace via `BRAND_*`.

La SPA se trouve dans `frontend/` (pages : Login, Dashboard, JobDetail, Account,
Admin, ChangePassword) et est livrée d’origine avec une marque neutre.

## Démarrage rapide (local, macOS / CPU)

Prérequis : **Docker Desktop**.

```bash
make secrets       # générer des secrets locaux robustes dans ./secrets/ (également exécuté par `make up`)
make up            # créer .env à partir de .env.example, construire et démarrer la pile
make trust-ca      # (macOS, une seule fois) faire confiance à la CA racine de dev de Caddy pour que *.localhost n’affiche pas d’avertissement TLS
```

Ouvrez ensuite **https://app.localhost** dans votre navigateur.

- **Administrateur local** : e-mail `admin@example.com` (défini dans `.env`), mot de passe dans
  `secrets/bootstrap_admin_password` (vous devez le changer lors de la première connexion).
- **Essayer le SSO** : cliquez sur « Se connecter avec Keycloak SSO » → utilisateurs de
  développement `sso-admin` (administrateur Skriptor) ou `sso-user`, mot de passe dans
  `secrets/keycloak_demo_password` (généré par `make secrets`, importé au premier démarrage de
  Keycloak ; les anciens volumes de développement conservent leurs mots de passe précédents
  jusqu’à `make clean`).

> Dans tous les navigateurs courants, `*.localhost` (app/auth/s3) est résolu automatiquement en
> `127.0.0.1`. Sans `make trust-ca`, vous verrez des avertissements de certificat dus à la CA de
> développement de Caddy.

Commandes utiles :

```bash
make logs S=worker                    # suivre les journaux d’un service
make ps                               # état des services
make create-admin EMAIL=you@example.com   # ajouter un autre administrateur local
make down                             # arrêter (données conservées)
make clean                            # arrêter + supprimer les volumes (PERTE DE DONNÉES)
```

### Activer la diarisation des locuteurs

La diarisation nécessite un modèle pyannote de HuggingFace :

1. Créez un compte HuggingFace et acceptez une fois pour toutes les conditions d’utilisation
   des modèles (`pyannote/speaker-diarization-*` et son modèle de segmentation).
2. Créez un jeton de lecture et transmettez-le aux workers, de l’une des deux manières
   suivantes :
   - Dans `.env` (`HF_TOKEN=hf_…`), puis exécutez `docker compose up -d` (recrée l’API, qui
     active la case à cocher, et le worker, qui utilise le jeton). Le jeton parvient aux workers
     sous forme de variable d’environnement (visible via `docker inspect`) ; gardez `.env` privé
     (`chmod 600 .env`).
   - Sous forme de secret Docker : laissez `HF_TOKEN` vide dans `.env`, écrivez le jeton dans
     `secrets/hf_token` (`printf '%s' 'hf_…' > secrets/hf_token`, le fichier créé par
     `make secrets`), définissez `DIARIZATION_ENABLED=true` dans `.env` et exécutez
     `docker compose up -d --force-recreate api worker` (profil `gpu` :
     `api worker-gpu`).

   Dans les deux cas, l’API ne reçoit jamais le jeton, seulement l’interrupteur
   `DIARIZATION_ENABLED`.
3. La case à cocher « Reconnaissance des locuteurs » devient active dans l’interface (avec, en
   option, un nombre minimal et maximal de locuteurs).

## Architecture

FastAPI est le seul client OIDC (confidentiel) ; le navigateur ne détient qu’un cookie de session
opaque (plus un cookie CSRF). Les téléversements vont directement vers le stockage objet via des
URL présignées (ou passent par l’API en mode proxy) ; un worker Celery préchargé exécute la
chaîne de traitement WhisperX. L’API et les workers sont rattachés aux deux réseaux (accès sortant
pour le téléchargement des modèles, l’IdP et SMTP) ; seul Caddy publie des ports de l’hôte.

```mermaid
graph TB
  Browser["Navigateur (SPA React)"]
  subgraph public["Réseau : public (sortant ; seul Caddy publie des ports)"]
    Caddy["Caddy 2 · TLS · en-têtes de sécurité · limite de téléversement"]
  end
  subgraph data["Réseau : data (internal:true, aucun port sur l’hôte)"]
    API["FastAPI · BFF · authentification · API des tâches"]
    Worker["Worker Celery (c=1) · WhisperX préchargé"]
    PG[("PostgreSQL 17")]
    Redis[("Redis 7")]
    MinIO[("MinIO")]
    KC["Keycloak 26 (dev)"]
  end
  Browser -->|"HTTPS : SPA + /api/*"| Caddy
  Browser -->|"PUT/GET présignés"| Caddy
  Caddy --> API & KC & MinIO
  API --> Redis & PG & MinIO
  API -->|"OIDC (code/JWKS)"| KC
  Worker -->|"consume"| Redis
  Worker -->|"audio/résultats"| MinIO
  Worker -->|"statut/progression"| PG
```

Description complète, modèle de données et étapes de la chaîne de traitement :
[docs/fr/ARCHITECTURE.md](ARCHITECTURE.md).

## Configuration

La configuration se trouve dans `.env` (à copier depuis `.env.example`). Les secrets sont générés
dans `./secrets/` par `make secrets` et montés en tant que secrets Docker. Les paramètres
facultatifs `HF_TOKEN` et `SMTP_PASSWORD` vont soit dans `.env` (à garder privé,
`chmod 600 .env`), soit dans `secrets/hf_token` et `secrets/smtp_password`
(créés vides). Une valeur non vide dans `.env` l’emporte ; une valeur vide est considérée comme
non définie, et c’est alors le fichier secret qui s’applique. Le jeton ne parvient qu’aux workers, le
mot de passe SMTP aux workers et à l’API (e-mails d’approbation en mode pilote). Aucune donnée
sensible n’est intégrée aux images.

### Personnalisation de la marque (marque blanche)

Skriptor est une solution en marque blanche. La personnalisation de la marque est pilotée par des
variables d’environnement et exposée à la SPA sous **`/api/branding`** :

| Variable | Rôle | Valeur par défaut |
|---|---|---|
| `BRAND_NAME` | Nom du produit | `Skriptor` |
| `BRAND_ORG` / `BRAND_ORG_SHORT` | Organisation exploitante (facultative) | _(vide)_ / `Skriptor` |
| `BRAND_ORG_URL` | Lien vers l’organisation | _(vide)_ |
| `BRAND_LOGO_LIGHT` / `BRAND_LOGO_DARK` | Fichiers de logo dans `frontend/public/` | `logo.svg` / `logo-dark.svg` |
| `BRAND_PRIMARY` / `BRAND_PRIMARY_DARK` | Couleurs d’accent (thème clair / sombre) | `#2563eb` / `#5b7cfa` |
| `BRAND_SUPPORT_EMAIL` | Contact du support | _(vide)_ |
| `DEFAULT_LOCALE` | Langue de l’interface pour les visiteurs sans langue qui leur soit propre (`de` \| `en` \| `fr` ; la casse et la région sont ignorées, toute autre valeur équivaut à `de`) | `de` |
| `PRIVACY_URL` / `IMPRINT_URL` | Valeurs initiales des liens vers les informations sur la protection des données et les mentions légales de l’exploitant sur la page de connexion et dans le pied de page, que les administrateurs modifient sous Administration → « Liens juridiques » (URL http(s) absolue ou chemin sur cet hôte) | _(vide)_ |
| `LEGAL_LINKS_LOCKED` | `true` fait de `PRIVACY_URL` / `IMPRINT_URL` la référence ; l’administration n’affiche alors les liens qu’en lecture seule | `false` |

Les couleurs d’accent remplissent les boutons principaux, dont le texte est blanc (`#fff`) dans
le thème clair et presque noir (`#0d0f13`) dans le thème sombre. Pour que ce texte reste lisible
(WCAG 1.4.3, 4,5:1), `BRAND_PRIMARY` doit présenter un contraste d’au moins
**4,5:1 par rapport à `#fff`** et `BRAND_PRIMARY_DARK` d’au moins **4,5:1 par rapport à
`#0d0f13`**. Les liens utilisent les mêmes couleurs sur la page et sur les cartes ; prévoyez donc
une marge : les valeurs par défaut atteignent 5,17:1 et 5,21:1.

Pour changer de marque : définissez les variables `BRAND_*`, déposez vos propres fichiers de logo
(clair + sombre) dans `frontend/public/` et reconstruisez le frontend
(`docker compose build frontend`). La SPA fournie est livrée avec une marque neutre. L’interface
est entièrement **trilingue (allemand/anglais/français)**, avec un sélecteur de langue intégré.
Un visiteur voit la langue qu’il a choisie dans le sélecteur (enregistrée dans le navigateur), à
défaut la langue de son navigateur si l’interface la propose, sinon `DEFAULT_LOCALE`
(`de`/`en`/`fr`) ; la valeur par défaut n’est pas enregistrée, de sorte qu’une nouvelle valeur
s’applique à tous les visiteurs qui n’ont pas fait leur propre choix. Les textes de l’interface se
trouvent dans `frontend/src/i18n/{de,en,fr}.yaml` — une autre langue nécessite son propre fichier,
déclaré dans `LOCALES` dans `frontend/src/i18n/index.tsx`, et son code dans `UI_LOCALES`
dans `backend/app/config.py`.

### Principaux paramètres de `.env`

| Paramètre | Signification |
|---|---|
| `COMPOSE_PROFILES` | Services exécutés — choisissez `cpu` **ou** `gpu`, ajoutez éventuellement `keycloak`, `observability`, `backup`. |
| `ENVIRONMENT` | `dev` \| `prod` (prod masque la documentation de l’API, produit des journaux JSON et refuse de démarrer avec des secrets factices ou faibles, le secret client OIDC de développement ou `COOKIE_SECURE=false`). |
| `CADDYFILE` | `Caddyfile` (par défaut, multi-hôte : trois hôtes `*.localhost`, téléversements présignés directement vers MinIO) ou `Caddyfile.subpath` (origine unique derrière un proxy externe ; définissez aussi `BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` et `STORAGE_PROXY_MODE=true`, voir `.env.subpath.example`). |
| `CADDY_BIND_ADDRESS` | IP de l’hôte pour les ports publiés de Caddy ; non définie = toutes les interfaces. Utilisez `127.0.0.1` derrière un proxy externe (les ports publiés par Docker contournent ufw). |
| `HSTS_VALUE` | Valeur `Strict-Transport-Security` envoyée par Caddy ; par défaut `max-age=31536000` (uniquement cet hôte). `includeSubDomains` / `preload` sont à activer explicitement (docs/fr/OPERATIONS.md, « TLS / domaines »). |
| `IMAGE_TAG` | Tag des images `skriptor/*` construites localement ; non défini = la version publiée. Un nouveau tag à chaque mise à jour conserve les images précédentes pour un retour arrière sans reconstruction. |
| `WHISPERX_DEFAULT_MODEL` / `WHISPERX_ALLOWED_MODELS` | Sélection du modèle Whisper (`tiny`…`large-v3`). |
| `WHISPERX_COMPUTE_TYPE` | `int8` (CPU) / `float16` (GPU). |
| `HF_TOKEN` | Jeton HuggingFace — active la diarisation (alternative : `secrets/hf_token`). |
| `DIARIZATION_ENABLED` | Propose la diarisation dans l’interface. Suit `HF_TOKEN` ; réglez-le sur `true` lorsque le jeton se trouve dans `secrets/hf_token`. |
| `MAX_UPLOAD_SIZE` / `MAX_UPLOAD_BYTES` / `MAX_AUDIO_SECONDS` | Limites de taille de téléversement et de durée (gardez la valeur en octets et la valeur lisible synchronisées). |
| `OIDC_*` | Émetteur Keycloak, client, correspondance du rôle d’administrateur, en option un rôle obligatoire (`OIDC_REQUIRED_ROLES`). |
| `PILOT_MODE` | Valeur initiale de l’interrupteur du mode pilote dans l’interface d’administration (les nouveaux comptes SSO attendent une approbation). |
| `UPDATE_CHECK` / `UPDATE_CHECK_REPO` | Désactivé par défaut. `true` : l’interface d’administration indique aussi si une version plus récente existe ; lorsqu’un admin l’ouvre, l’API demande à `api.github.com` les tags de `UPDATE_CHECK_REPO` (`owner/name`, par défaut `nilsmodel/skriptor`), au plus une fois par jour (une fois par heure après un échec ; un redémarrage repart de zéro). GitHub voit l’adresse IP du serveur et le dépôt interrogé, et le User-Agent `Skriptor-update-check` nomme le logiciel ; ni données d’utilisateurs, ni version, rien qui identifie l’installation (docs/fr/PRIVACY.md, section 3). La version, la révision et le lien vers les versions s’affichent dans tous les cas (docs/fr/OPERATIONS.md, « Version et vérification des mises à jour »). |
| `SMTP_*` / `NOTIFY_MIN_SECONDS` / `NOTIFY_INCLUDE_FILENAME` | E-mails de fin de traitement facultatifs (actifs dès que `SMTP_HOST` + `SMTP_FROM` sont définis ; le nom de fichier uniquement avec `NOTIFY_INCLUDE_FILENAME=true`). |
| `AUDIT_TRUNCATE_IP` | Ne stocker dans le journal d’audit que le réseau des IP clientes (par défaut : adresse complète, supprimée après la durée de conservation). |
| `RETENTION_*` | Valeurs initiales des durées de conservation que les administrateurs modifient à l’exécution (`RETENTION_LOCKED=true` fait des valeurs de `.env` la référence). |
| `BACKUP_*` | Profil `backup` : sauvegardes chiffrées des bases de données et des transcriptions ; `BACKUP_AGE_RECIPIENTS` (clé publique age) est obligatoire, `BACKUP_KEEP` fichiers de chaque type sont conservés, un jeu toutes les `BACKUP_INTERVAL_SECONDS`. Voir [docs/fr/OPERATIONS.md](OPERATIONS.md#sauvegardes). |
| `ERASURE_JOURNAL_DAYS` | Le journal des effacements conserve la trace des suppressions pendant la fenêtre de sauvegarde plus 7 jours ; augmentez cette valeur lorsque des sauvegardes sont conservées plus longtemps ailleurs. |

Voir `.env.example` pour la liste complète et commentée.

## Déploiement

- **Local / multi-hôte (par défaut) :** trois noms d’hôte `*.localhost`, TLS interne de Caddy,
  téléversements présignés directement vers MinIO — c’est ce que vous obtenez avec `make up`.
- **Sous-chemin sur le DGX Spark (essai en production) :** Skriptor s’exécute sous un chemin
  (`your-host.example/whisperx/`) derrière un Caddy **existant** qui dessert aussi d’autres
  services, en mode origine unique : `STORAGE_PROXY_MODE=true`
  (téléversements/téléchargements via l’API, de sorte que MinIO n’a pas besoin de sa propre route),
  `CADDYFILE=Caddyfile.subpath`, et le Caddy de cette pile publié sur des ports élevés
  liés à l’interface de bouclage (`CADDY_BIND_ADDRESS=127.0.0.1`).
- **GPU (DGX Spark / Blackwell) :** le worker GPU utilise `Dockerfile.gpu` (base NGC
  CUDA 13 + CTranslate2 construit à partir des sources, car il n’existe pas de wheel CUDA officiel
  pour aarch64). Voir [docs/fr/GPU.md](GPU.md).
- **Keycloak de production, vrais domaines TLS, sauvegardes, épinglage des images, mises à jour
  et retour arrière, durcissement :**
  voir [docs/fr/OPERATIONS.md](OPERATIONS.md).
- **Procédures d’exploitation** (drainer le worker, rotation des secrets, restauration, limites
  d’exploitation) : voir [docs/fr/RUNBOOKS.md](RUNBOOKS.md).

## Points forts en matière de sécurité

- Modèle BFF : les jetons d’accès et d’actualisation OIDC résident **uniquement** côté serveur ;
  le navigateur détient un cookie de session opaque (`__Host-sid` ; en mode sous-chemin,
  `wx_sid`, limité à `BASE_PATH`). Le jeton d’ID n’atteint le navigateur qu’une seule fois, sous
  forme de `id_token_hint` dans l’URL de déconnexion.
- Hachage des mots de passe avec Argon2id ; politique de mots de passe alignée sur le NIST ;
  contrôle HIBP facultatif par k-anonymat.
- Keycloak OIDC avec Authorization Code + PKCE (S256), client confidentiel, identité rattachée à
  `(iss, sub)`, sans association automatique par adresse e-mail.
- Jetons CSRF double-submit signés + liste d’autorisation des en-têtes Origin sur chaque requête
  en écriture d’une session (la connexion locale a lieu avant qu’une session existe).
- Téléversements présignés (ou téléversements via le proxy de l’API en mode sous-chemin) avec des
  limites de taille strictes en périphérie, une nouvelle vérification côté serveur et un plafond
  d’octets dans le worker ; validation par `ffprobe` et décodage borné qui impose la limite de
  durée même lorsque les métadonnées manquent (extension et type MIME jamais considérés comme
  fiables).
- Segmentation du réseau ; conteneurs applicatifs sans root ; chaque service avec
  `no-new-privileges` et `cap_drop: ALL` (les images qui démarrent en root ne récupèrent que ce
  dont leur point d’entrée a besoin) et, sauf Keycloak, un système de fichiers racine en lecture
  seule ; secrets Docker (`HF_TOKEN` et `SMTP_PASSWORD` peuvent provenir de `.env` à la place et
  ne parviennent alors qu’aux services qui les utilisent) ; journal d’audit des événements de
  connexion, de compte, de 2FA et de tâches.

Détails, limitations connues et historique des revues adverses :
[docs/fr/SECURITY.md](SECURITY.md).

## Protection des données

Skriptor aide les exploitants en matière de minimisation des données, de limitation de la
conservation et de droits des personnes concernées ; la responsabilité juridique reste celle de
l’exploitant. Ce que fait le code aujourd’hui :

- **Traitement auto-hébergé.** Les enregistrements et les transcriptions sont traités et stockés
  sur votre propre infrastructure ; aucun service de transcription externe n’est utilisé.
  Avec la configuration par défaut, Skriptor établit lui-même des connexions sortantes pour le
  téléchargement des modèles (Hugging Face Hub ; certains modèles d’alignement depuis
  `download.pytorch.org`) et, en option, vers le fournisseur d’identité (SSO), le relais e-mail,
  le contrôle des mots de passe compromis, GitHub pour la vérification des mises à jour
  (désactivée par défaut) et pour les certificats ACME. Il n’existe pas de liste
  d’autorisation pour le trafic sortant.
- **Aucun pistage.** Pas d’outil d’analyse d’audience, pas de polices ni de CDN tiers (CSP
  `default-src 'self'`) ; des cookies uniquement pour la session, la protection CSRF et la
  connexion SSO ; le thème et la langue sont conservés dans le `localStorage` du navigateur.
  La télémétrie des bibliothèques de ML (métriques pyannote, OpenTelemetry, Hugging Face
  Hub) est désactivée dans les deux workers.
- **Isolation entre utilisateurs.** Chaque utilisateur ne voit que ses propres transcriptions ;
  les administrateurs peuvent toutes les consulter et les gérer.
- **Conservation configurable.** Les administrateurs définissent dans le navigateur quand les
  enregistrements, les transcriptions, les entrées de tâches et les entrées d’audit sont
  supprimés. L’interface d’administration affiche ce que la prochaine exécution supprimerait et
  demande confirmation avant que la suppression y soit activée ou qu’une durée y soit raccourcie
  (les durées fixées dans `.env` avec `RETENTION_LOCKED=true` prennent effet au redémarrage) ;
  une installation mise à jour ne supprime rien en fonction des durées tant qu’un administrateur
  n’a pas activé la conservation.
- **Enregistrements supprimés à la fin du traitement.** Lorsque la conservation est active (le
  réglage que `.env.example` utilise pour les nouvelles installations), l’enregistrement source
  est supprimé dès que sa tâche se termine.
- **Dates de suppression visibles.** Lorsque la conservation est active, les utilisateurs voient
  quand leurs transcriptions seront supprimées ; une page publique (accessible aussi avant la
  connexion) liste les durées configurées.
- **Export et suppression en libre-service.** Les utilisateurs téléchargent leurs données au
  format JSON avec leurs transcriptions et suppriment leur compte avec toutes leurs tâches et
  tous leurs fichiers.
- **Journaux minimaux.** Les adresses IP du journal d’audit sont supprimées après une durée
  configurable (lorsque la conservation est active), les adresses e-mail n’y sont stockées que
  sous forme de référence pseudonyme, et l’API n’écrit aucun journal d’accès contenant des
  adresses IP ou des URL. Par défaut, les e-mails de fin de traitement ne contiennent aucun nom de
  fichier, et chaque utilisateur peut les désactiver.
- **Uniquement des étiquettes de locuteurs.** La diarisation stocke des étiquettes de locuteurs
  (`SPEAKER_00` …), pas d’embeddings de locuteurs.
- **Sauvegardes et restaurations.** Les sauvegardes sont chiffrées avec age à l’aide de la clé publique
  de l’exploitant, la fenêtre de sauvegarde est configurable (`BACKUP_KEEP`), et un journal des
  effacements permet à l’exploitant de supprimer à nouveau, après une restauration, ce que la
  sauvegarde a fait réapparaître.
- **Liens de transparence.** Les administrateurs placent dans l’administration les liens vers les
  informations sur la protection des données et les mentions légales propres à l’exploitant
  (initialement issus de `PRIVACY_URL` et `IMPRINT_URL`) ; Skriptor ne rédige aucun texte juridique.

Ne sont pas revendiqués : la conformité ou une certification, le chiffrement au repos (seuls les
secrets TOTP et les sauvegardes sont chiffrés), l’anonymisation (les entrées d’audit des comptes
supprimés sont pseudonymisées) ni la suppression au-delà de Skriptor lui-même (sauvegardes
jusqu’à leur rotation, fournisseur d’identité, boîtes aux lettres, journaux des conteneurs). Le
guide destiné aux exploitants [docs/fr/PRIVACY.md](PRIVACY.md) contient la cartographie des
données, les copies résiduelles, les mesures techniques et organisationnelles et une liste de
contrôle des obligations de l’exploitant ; il ne constitue pas un conseil juridique.

## Tests

La CI (`.github/workflows/ci.yml`) exécute les jobs suivants à chaque push sur `main`, pour chaque PR et chaque semaine :

- **locks** — les fichiers de verrouillage avec hachages (`backend/requirements.lock`,
  `backend/requirements-dev.lock` avec les outils de développement, les fichiers de verrouillage
  des outils de CI dans `ci/`, les hachages du fichier de verrouillage GPU) sont vérifiés par
  rapport à leurs sources et à PyPI, avant le démarrage des jobs qui installent à partir d’eux.
- **backend** — `ruff check` + `ruff format --check` + `pytest` (couverture des lignes et des branches, au moins 98 %) exactement sur les versions verrouillées : tests unitaires de la
  logique pure critique pour la sécurité, plus tests d’intégration avec de vraies instances PostgreSQL 17 +
  Redis 7 via testcontainers (en local, Docker est nécessaire) — connexion/verrouillage, CSRF,
  RBAC, isolation entre utilisateurs, gardes d’accès administrateur et API des tâches.
- **frontend** — `npm run typecheck` (tsc) + `npm run test:coverage` (Vitest, au moins 95 % des lignes et des branches, p. ex. la spécification de parité
  i18n de/en) + `npm run build` (build de production Vite).
- **compose** — `docker compose config` sur tous les profils, une vérification que chaque
  image tierce est épinglée par digest, `caddy validate` pour les deux Caddyfiles, et
  `scripts/test-kc-admin-block.sh` (blocage de l’administration Keycloak dans les deux Caddyfiles),
  ainsi qu’une vérification que le tag CTranslate2 à partir duquel l’image GPU est construite
  pointe toujours vers le commit audité.
- **audit** — `pip-audit` sur `backend/requirements.lock` et
  `backend/requirements-gpu.lock` + `npm audit --audit-level=moderate` (toute l’arborescence du
  frontend, dépendances de développement comprises). Pour le fichier de verrouillage GPU, pip-audit
  n’accepte que les avis de sécurité non atteignables que [docs/fr/SECURITY.md](SECURITY.md)
  énumère sous « Limitations connues », chacun seulement tant que le fichier de
  verrouillage GPU épingle la version concernée.
- **images** — construit les images api, worker CPU, frontend, backup et MinIO (sans
  push) et les analyse avec Trivy (HIGH/CRITICAL avec correctif disponible ; pour le worker,
  rapport uniquement), ainsi que l’image PostgreSQL au digest qu’épingle docker-compose.yml
  (rapport uniquement, sans construction). L’image GPU n’est pas construite dans la CI ([docs/fr/GPU.md](GPU.md)) ;
  les hachages de son fichier de verrouillage sont vérifiés par rapport à PyPI dans le job locks.
- **sast** — analyse statique, tout résultat non exclu fait échouer le job : Bandit (Python,
  toutes les vérifications à tous les niveaux de gravité), Semgrep (jeux de règles du registre
  pour Python, React/TypeScript, Dockerfiles, Compose et GitHub Actions, tests compris) et zizmor
  (les workflows, hors ligne). Voir [docs/fr/SECURITY.md](SECURITY.md) et CONTRIBUTING.md pour
  les exécutions locales.
- **secrets** — gitleaks sur l’intégralité de l’historique git.

### Test de fumée de bout en bout

`scripts/e2e_smoke.py` pilote une pile **en cours d’exécution** avec Chrome en mode headless et
vérifie tout le parcours d’un utilisateur : la SPA se charge sous son chemin de base, la marque,
le thème et la langue fonctionnent, la connexion locale réussit, un téléversement devient une
tâche, le worker produit une transcription, l’artefact se télécharge, la page d’administration se
charge et la déconnexion ramène à la page de connexion *sous le chemin de base*.

```bash
pip install playwright && playwright install chromium
python3 scripts/e2e_smoke.py                            # lit ./.env + ./secrets/
python3 scripts/e2e_smoke.py --audio interview.mp3      # parole réelle -> vérifie la transcription
python3 scripts/e2e_smoke.py --set-password 'S3cret…'   # nouvelle installation : effectue le changement de mot de passe imposé
```

Par défaut, il s’agit d’un test **fermé** : Chromium est lancé avec `--host-resolver-rules`
afin que `APP_HOSTNAME` soit résolu directement vers le port Caddy propre à cette pile, avec le bon
en-tête Host et le bon SNI TLS, en contournant tout proxy en périphérie. Cela permet de distinguer
« Skriptor est-il opérationnel ? » de « le proxy en périphérie est-il correctement configuré ? »
— deux problèmes qui paraissent identiques dans un navigateur. Indiquez
`--base-url https://host/path/` pour tester plutôt via le proxy en périphérie.
Les captures d’écran de chaque étape sont enregistrées dans `e2e-artifacts/` ; le code de sortie
est non nul si une vérification échoue.

Voir [CONTRIBUTING.md](../../CONTRIBUTING.md) pour le développement local, le style et les
conventions de PR.

## Crédits

Skriptor s’appuie sur WhisperX, faster-whisper, CTranslate2, pyannote.audio,
PyTorch, FastAPI, React et de nombreux autres projets open source, et fonctionne aux côtés de
PostgreSQL, Redis, MinIO, Caddy et Keycloak. Les attributions complètes avec les identifiants de
licence — ainsi qu’une explication de la raison pour laquelle Skriptor est sous Apache-2.0 bien
qu’il dépende de MinIO sous AGPL-3.0 et de Redis sous licence à source disponible — se trouvent dans
[CREDITS.md](../../CREDITS.md).

## Licence

Skriptor est distribué sous la **licence Apache 2.0** — voir [LICENSE](../../LICENSE)
et [NOTICE](../../NOTICE). Copyright 2026 Skriptor contributors.
