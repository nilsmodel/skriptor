[English](../ARCHITECTURE.md) · [Deutsch](../de/ARCHITECTURE.md) · **Français**

# Architecture

**Skriptor** est une interface web auto-hébergée et multi-utilisateur pour la transcription
WhisperX avec reconnaissance des locuteurs. Ce document décrit la pile technologique, le flux de
données et le modèle de données. Conception de l’authentification et contrôles de sécurité : voir
[SECURITY.md](SECURITY.md).

## Pile technologique

| Couche | Choix | Justification |
|---|---|---|
| API (BFF) | FastAPI (Python 3.13) | Asynchrone, contrôles d’authentification par injection de dépendances, prise en charge mature d’OIDC/JWT |
| Worker | Celery, prefork `--concurrency=1` | Limité par le calcul GPU ; le modèle reste chargé en mémoire, 1:1 sur le GPU |
| Frontend | React + Vite + TypeScript (SPA) | build statique, client « passif » dans le modèle BFF |
| Base de données | PostgreSQL 17 | JSONB pour les paramètres des tâches, migrations Alembic |
| File d’attente/cache/sessions | Redis 7 | Broker + sessions opaques + limitation de débit + indicateurs d’annulation |
| Stockage objet | MinIO (S3) | téléversements directs présignés ; règles de cycle de vie comme filet de sécurité de la conservation |
| Maintenance | `python -m app.maintenance` (image de l’API) | Exécutions de conservation, suppressions de compte en attente, tâches bloquées, objets orphelins, journal des effacements |
| Proxy inverse/TLS | Caddy 2 | HTTPS automatique + en-têtes de sécurité |
| IdP | Keycloak 26 | OIDC (intégré en dev / externe en prod) |

## Services et flux de données

```mermaid
graph TB
  Browser["Navigateur (SPA React)"]
  subgraph public["Réseau : public (sortant ; seul Caddy publie des ports)"]
    Caddy["Caddy 2 · TLS · en-têtes de sécurité · limite de téléversement"]
  end
  subgraph data["Réseau : data (internal:true, aucun port sur l’hôte)"]
    API["FastAPI · BFF · authentification · API des tâches"]
    Worker["Worker Celery (c=1) · WhisperX préchargé"]
    Maint["Maintenance · conservation"]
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
  Maint --> PG & Redis & MinIO
```

L’API et le worker sont rattachés aux deux réseaux (accès sortant pour les téléchargements de
modèles, l’IdP, SMTP et la vérification facultative des mises à jour par l’API, désactivée par
défaut) ; seul Caddy publie des ports de l’hôte. Le service de maintenance
(`maintenance`) n’est rattaché qu’au réseau `data`.

**Conservation :** par défaut, le service de maintenance effectue une exécution toutes les heures
(`app/privacy/retention.py`) :
terminer les tâches bloquées, mener à terme les suppressions de compte en attente, appliquer les
durées de conservation (uniquement en mode `on`), supprimer les objets sans compte ni tâche, et
remettre en cohérence les règles de cycle de vie des buckets. Un verrou consultatif (advisory lock) Postgres
empêche les exécutions du service et celles de la CLI de se chevaucher. Détails :
[OPERATIONS.md](OPERATIONS.md), « Service de maintenance et exécutions de suppression ».

**Journal des effacements :** chaque suppression d’un compte ou d’une tâche est consignée sous forme
d’UUID dans `erasure_journal` (dans la même transaction). Le service de maintenance réplique les
entrées dans un fichier sur son volume `erasurejournal` (en dehors de `pgdata`) ; le service de
sauvegarde copie ce fichier à côté des sauvegardes. Après la restauration d’un dump,
`python -m app.manage erasure-journal replay` supprime de nouveau tout ce que le dump a ramené
(`app/privacy/journal.py` ; OPERATIONS.md, « Sauvegardes »). Quelles données sont stockées à quel endroit, et
quand elles sont supprimées : [PRIVACY.md](PRIVACY.md).

**Flux de transcription :** le navigateur obtient de l’API un PUT présigné → téléverse le fichier
directement vers MinIO → l’API valide la taille (HEAD) et met la tâche en file d’attente → le worker
récupère l’audio, le valide (ffprobe), le transcrit (modèle préchargé), l’aligne, effectue en option
la diarisation, écrit les artefacts dans MinIO, met à jour le statut dans Postgres → le navigateur
interroge périodiquement `GET /api/jobs/{id}` et télécharge les résultats via un GET présigné
(ou par l’intermédiaire de l’API en mode proxy de stockage). En option, le worker envoie un e-mail au
propriétaire de la tâche à la fin du traitement (SMTP, voir ci-dessous).

## Chaîne de traitement (WhisperX)

1. **ASR** — `whisperx.load_model` (mis en cache, reste chargé) + `transcribe(batch_size, language?)`
2. **Alignement** — `load_align_model` + `align` (horodatages par mot ; les langues non prises en charge sont ignorées)
3. **Diarisation** (facultative) — `whisperx.diarize.DiarizationPipeline` + `assign_word_speakers` (jeton HF)
4. **Écriture** — `whisperx.utils.get_writer` → SRT/VTT/TXT/TSV/JSON → MinIO

La progression et l’annulation sont signalées entre les étapes (interrogation périodique ; indicateur
d’annulation coopératif dans Redis).

## Modèle de données (noyau)

- **users** : id, email (unique), email_verified, display_name (comptes locaux uniquement, p. ex.
  « Administrator » ; aucun nom d’affichage n’est enregistré pour les comptes SSO), identity_provider
  (`local`/`keycloak`), external_issuer/subject
  (unique), app_role, password_hash (Argon2id, comptes locaux uniquement), totp_* (totp_setup_at :
  début d’une configuration 2FA pas encore confirmée), must_change_password, disabled,
  last_login_at, last_activity_at (dernière connexion, locale ou SSO), deletion_requested_at
  (le compte est en cours de suppression : aucune connexion, réactivation impossible) et
  deletion_requested_by (`admin`/`self`/`retention`/`restore`), notify_on_completion,
  approval_status (`pending`/`approved`/`rejected`, mode pilote : `app/auth/approval.py` ; un
  compte en attente d’approbation ne voit que `/auth/me` et la page d’attente de la SPA).
- **jobs** : id, user_id, original_filename (suit le sort des fichiers de transcription), status,
  params (JSONB), input_key (un téléversement appartient à exactement une tâche), output_keys,
  progress, stage, detected_language, error, idempotency_key (unique par utilisateur), horodatages,
  media_purged_at, artifacts_purged_at.
- **transcript_artifacts** : job_id, kind, object_key, bytes.
- **audit_events** : ts, actor_user_id, event_type, source_ip, user_agent, correlation_id, detail
  (adresses e-mail uniquement sous forme de la référence `email_ref`, `app/security/pseudonym.py`).
- **runtime_settings** : exactement une ligne contenant les paramètres modifiables à l’exécution
  (durées et mode de conservation, marqueur « aperçu en attente », mode pilote, les liens vers les
  informations sur la protection des données et les mentions légales de l’exploitant) ; règles dans
  `app/privacy/policy.py`, accès via `app/runtime_settings.py`.
- **retention_runs** : historique des exécutions de conservation (uniquement des nombres, aucune
  donnée à caractère personnel) ; interface d’administration et API correspondantes :
  `app/admin/retention_routes.py`, `frontend/src/components/RetentionSettings.tsx`.
  `GET /api/privacy/policy` (`app/privacy/routes.py`) renvoie publiquement les durées effectives ;
  les tâches et `GET /api/auth/me` portent les dates de suppression calculées à partir de celles-ci.
- **erasure_journal** : comptes (`user`) et tâches (`job`) supprimés, sous forme d’UUID avec un
  horodatage et `mirrored_at` (moment de l’écriture dans le fichier du journal) ; unique par type et par UUID. Ne
  fait pas partie du journal d’audit ; les entrées expirent après la fenêtre de
  sauvegarde plus 7 jours.

Droits des personnes concernées : export des données (`app/privacy/export.py`, archive ZIP générée
pendant son envoi) et suppression par l’utilisateur (`app/privacy/account_routes.py`, `/api/account` ;
export par les administrateurs dans `app/admin/routes.py`) ; la suppression elle-même est assurée par
`app/privacy/erasure.py`.

## Conception de l'authentification

Voir [SECURITY.md](SECURITY.md). En résumé : FastAPI est le seul client OIDC (confidentiel) ; le
navigateur détient un cookie de session opaque et un cookie CSRF. Les jetons d’accès et
d’actualisation OIDC restent côté serveur ; le jeton d’ID n’atteint le navigateur qu’à la
déconnexion, sous forme de `id_token_hint`. Les comptes locaux (Argon2id) et les comptes Keycloak
partagent le même mécanisme de session/RBAC.

## Frontend, personnalisation de la marque et i18n

- La SPA (React + Vite) est un build statique ; au démarrage, elle récupère sa configuration
  d’authentification (`GET /api/auth/config`) et sa personnalisation en marque blanche
  (`GET /api/branding`).
- La **personnalisation de la marque** est pilotée par des variables d’environnement (`BRAND_*`) et
  servie côté serveur via `/api/branding` (nom, organisation, logos, couleurs d’accent,
  `default_locale`, ainsi que les liens `privacy_url`/`imprint_url` issus des paramètres
  d’exécution, que les administrateurs définissent dans l’administration ; initialement, et tant que
  `LEGAL_LINKS_LOCKED=true` s’applique, issus de `PRIVACY_URL`/`IMPRINT_URL`, qui prennent aussi le
  relais lorsque la base de données n’est pas lisible). Changement de marque sans reconstruction du
  backend ; les fichiers de logo se trouvent dans `frontend/public/`. Après une modification des
  liens, la carte d’administration fait recharger la personnalisation par la SPA. → `app/meta.py`,
  `frontend/src/branding.tsx`
- **Transparence** : la page de connexion, la page d’attente et le pied de page renvoient vers les
  informations sur la protection des données et les mentions légales de l’exploitant (si elles sont
  définies) ainsi que vers la page publique `/retention` indiquant les durées configurées
  (`GET /api/privacy/policy`, sans connexion).
  → `frontend/src/components/LegalLinks.tsx`, `components/LegalLinksSettings.tsx` (carte
  d’administration), `pages/RetentionInfo.tsx`, `components/RetentionCard.tsx`
- **Mode sombre** : sélectionnable (Clair / Sombre / Automatique), avec persistance dans
  `localStorage` ; « Automatique » suit `prefers-color-scheme`. Chaque thème a sa propre couleur
  d’accent, et il existe un fichier de logo distinct pour le mode sombre. → `frontend/src/theme.tsx`,
  `components/Controls.tsx`
- **i18n** : trilingue (allemand/anglais/français) avec un sélecteur de langue ; tous les textes de
  l’interface se trouvent dans des fichiers de langue YAML (`frontend/src/i18n/{de,en,fr}.yaml`), qu’un
  petit chargeur YAML dans `frontend/vite.config.ts` (js-yaml) convertit en objets simples lors de la
  construction. La langue choisie est mémorisée dans le navigateur ; à défaut, la langue du
  navigateur s’applique si l’interface la propose, sinon `DEFAULT_LOCALE`. → `frontend/src/i18n/`

## Notifications (facultatives)

Si `SMTP_HOST` + `SMTP_FROM` sont définis (`notifications_enabled`), le worker envoie un e-mail au
propriétaire de la tâche dès qu’une transcription dont le traitement a duré plus de
`NOTIFY_MIN_SECONDS` est terminée. L’envoi se fait au mieux (une erreur est journalisée, mais
n’affecte jamais le résultat de la tâche). → `app/notifications.py`

## Une pile, deux profils de calcul

CPU (Apple Silicon, `int8`) et GPU (DGX Spark, CUDA `float16`) via les profils Compose `cpu`/`gpu`.
Le worker GPU utilise sa propre image (`Dockerfile.gpu`, NGC CUDA 13 + CTranslate2 compilé à partir
des sources), voir [GPU.md](GPU.md).
