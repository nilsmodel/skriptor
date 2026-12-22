[English](../PRIVACY.md) · [Deutsch](../de/PRIVACY.md) · **Français**

# Protection des données : guide pour les exploitants

Ce guide décrit quelles données à caractère personnel Skriptor traite, où elles sont stockées, quand
l’application les supprime et ce que l’exploitant doit organiser lui-même. Il s’adresse aux
exploitants et à leurs délégués à la protection des données et sert de base au registre des
activités de traitement, aux informations sur la protection des données et à la politique de
suppression et de sécurité.

> **Ceci n’est pas un conseil juridique.** Skriptor aide les exploitants en matière de minimisation
> des données, de limitation de la conservation et de droits des personnes concernées. La conformité
> d’une installation donnée au droit de la protection des données dépend de la finalité, de la base
> légale, des contrats, de la configuration et de l’organisation ; cette responsabilité reste celle
> de l’exploitant. Lorsque ce guide cite des dispositions légales, il s’agit de points à vérifier,
> non d’appréciations.

Version : ce guide décrit le code du même commit. Paramètres et procédures en détail :
[OPERATIONS.md](OPERATIONS.md) ; mesures de sécurité : [SECURITY.md](SECURITY.md) ; structure et
modèle de données : [ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Qui est concerné ?

- **Utilisateurs** disposant d’un compte (local ou via authentification unique) : données du
  compte, connexions, tâches.
- **Personnes figurant dans les enregistrements** : toute personne qui parle ou qui est nommée dans
  un enregistrement est concernée par la transcription, même sans compte. Skriptor ne connaît pas
  ces personnes ; seul l’exploitant peut donner suite à l’exercice de leurs droits (droit d’accès,
  effacement), conjointement avec la personne qui a téléversé l’enregistrement.
- **Tiers lors de la connexion** : quiconque saisit l’adresse e-mail d’une autre personne laisse son
  adresse IP et son agent utilisateur dans le journal d’audit (l’adresse elle-même uniquement sous
  forme de référence, voir ci-dessous).
- **Administrateurs** : leurs actions sont journalisées.

## 2. Cartographie des données

Durées en jours ; « mode `on` » signifie : la conservation est active (Administration →
« Conservation et suppression »). En mode aperçu (`dry_run`) et en mode `off`, l’application ne
supprime rien en fonction des durées ; les suppressions explicites (compte, tâche) s’exécutent dans
tous les modes. Les valeurs entre parenthèses sont les valeurs par défaut de `.env.example`.

| Catégorie | Emplacement | Finalité | Suppression | Paramètre |
|---|---|---|---|---|
| Données du compte : adresse e-mail, rôle, mode de connexion, identifiant SSO (issuer, subject), date de création, dernière connexion et dernière activité, statut (désactivé, approbation, suppression), préférence de notification | PostgreSQL `users` | Connexion, droits, attribution des tâches | Suppression du compte (par un administrateur ou par l’utilisateur) ; en mode `on`, comptes sans connexion après `inactive_account_days` (désactivé), jamais les administrateurs ni les comptes désactivés | `RETENTION_INACTIVE_ACCOUNT_DAYS` |
| Hachage du mot de passe (Argon2id, comptes locaux uniquement), secret 2FA (chiffré) | `users` | Authentification | avec le compte ; une configuration 2FA non confirmée après 1 jour (mode `on`) | – |
| Nom d’affichage | `users` | comptes locaux uniquement (« Administrator ») ; aucun n’est stocké pour les comptes SSO | avec le compte | – |
| Enregistrements sources (audio, vidéo) | MinIO `uploads/<account>/<upload>/` | Transcription | Mode `on` : dès la fin de la tâche (par défaut) ; sans ce paramètre, `media_max_days` (3) après la création de la tâche. Jamais avant la fin de la tâche : une tâche encore en attente ou en cours à ce moment-là conserve son enregistrement jusqu’à sa fin (au plus 7 jours en file d’attente plus trois fois la limite de temps stricte de la tâche ; ensuite, le service de maintenance y met fin). Règle de cycle de vie comme filet de sécurité | `RETENTION_MEDIA_DELETE_ON_COMPLETION`, `RETENTION_MEDIA_MAX_DAYS` |
| Copies temporaires des enregistrements | API : volume `apicache` (téléversements en mode proxy uniquement) ; worker : `/models/tmp` | Téléversement, traitement | après le téléversement ou la tâche ; restes d’un processus interrompu au démarrage suivant (API : plus anciens que 6 h, worker : plus anciens que la limite de temps de la tâche + 1 h) | – |
| Fichiers de transcription (texte, horodatages, étiquettes de locuteur `SPEAKER_00` …) | MinIO `transcripts/<account>/<job>/`, table `transcript_artifacts` | Résultat pour les utilisateurs | Mode `on` : `transcript_days` (30) après la fin de la tâche ; règle de cycle de vie 7 jours plus tard | `RETENTION_TRANSCRIPT_DAYS` |
| Entrées des tâches : nom de fichier de l’enregistrement, statut, paramètres, langue détectée, message d’erreur, horodatages | `jobs` | Gestion, affichage | nom de fichier en même temps que les fichiers de transcription ; entrée après `job_days` (30) ou `failed_job_days` (7) à compter de la fin de la tâche (mode `on`) | `RETENTION_JOB_DAYS`, `RETENTION_FAILED_JOB_DAYS` |
| Journal d’audit : événement, date et heure, UUID du compte, adresse IP (complète ou réseau uniquement), agent utilisateur, identifiant de requête, détails (adresses e-mail uniquement sous forme de la référence `email_ref`) | `audit_events` | Sécurité, traçabilité des actions d’administration et des actions sur les comptes | Mode `on` : entrée après `audit_days` (90), IP/agent utilisateur/identifiant de requête après `audit_network_days` (30) ; lors d’une suppression de compte, l’IP, l’agent utilisateur, l’identifiant de requête et la référence e-mail sont retirés immédiatement | `RETENTION_AUDIT_DAYS`, `RETENTION_AUDIT_NETWORK_DAYS`, `AUDIT_TRUNCATE_IP` |
| Journal des exécutions de conservation | `retention_runs` | Preuve des exécutions de suppression | uniquement des comptages, aucune donnée à caractère personnel ; 7 jours ou au moins 90 jours | – |
| Paramètres d’exécution | `runtime_settings` | Durées, mode pilote, liens vers les informations sur la protection des données et les mentions légales | permanent ; contient uniquement l’UUID de l’administrateur auteur de la dernière modification | – |
| Journal des effacements : UUID des comptes et des tâches supprimés, date et heure | `erasure_journal`, fichier dans le volume `erasurejournal`, copie `./backups/erasure-journal.jsonl` | Rejouer les suppressions après la restauration d’une sauvegarde | fenêtre de sauvegarde + 7 jours (21) | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `ERASURE_JOURNAL_DAYS` |
| Sessions : identifiant du compte, mode de connexion, secret CSRF, horodatages, avec SSO les jetons du fournisseur d’identité et l’heure de la connexion auprès de celui-ci | Redis | Connexion | déconnexion, 8 h sans activité, 24 h au plus tard ; suppression du compte | – |
| Compteurs et marqueurs : limites de connexion par adresse IP (1 min, 1 h), verrouillage du compte sous `lockout:<email_ref>` (15 min), compteurs horaires par compte, codes 2FA utilisés, marqueurs de téléversement (1 h), indicateurs d’annulation, jetons d’export (60 s, uniquement sous forme de hachage) | Redis | Protection contre les abus, déroulement des traitements | expirent d’eux-mêmes ; la suppression du compte retire ceux qui sont liés au compte | – |
| File d’attente : identifiant de la tâche | Redis (Celery) | Traitement | après le traitement ; entrées de résultat après 1 h | – |
| Journaux des conteneurs de l’API, du worker et du service de maintenance : par requête, la méthode, le modèle de route, le statut et la durée ; lignes d’audit sans adresse IP ni agent utilisateur ; messages d’erreur. Caddy : par requête, l’IP du client uniquement sous forme de réseau (`/24` ou `/48`), l’hôte, le chemin sans chaîne de requête (avec les UUID de compte et de tâche), le statut, la durée, aucun en-tête ; de même pour les lignes d’erreur. Journaux de Keycloak, PostgreSQL et MinIO selon leurs propres règles | Docker (`json-file`, 10 MB × 5 par service) | Exploitation, dépannage | rotation selon la taille uniquement, sans durée | `CADDY_LOG_IPV4_PREFIX`, `CADDY_LOG_IPV6_PREFIX` |
| Sauvegardes : base de données de l’application (toutes les tables ci-dessus), bucket `transcripts`, avec `BACKUP_KEYCLOAK_DB=true` la base de données Keycloak | `./backups/*.age` (profil `backup`, chiffré avec age) | Restauration | pour chaque type, les `BACKUP_KEEP` (14) fichiers les plus récents, un jeu par `BACKUP_INTERVAL_SECONDS` (1 jour) ; si des parties échouent, en plus les `BACKUP_KEEP` jeux complets les plus récents | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `BACKUP_KEYCLOAK_DB` |
| E-mails : adresse du destinataire, statut, lien ; nom de fichier uniquement avec `NOTIFY_INCLUDE_FILENAME=true` ; aux administrateurs, uniquement le nombre d’approbations en attente | Relais SMTP, boîtes aux lettres | E-mail de fin de traitement, mode pilote | hors de Skriptor | `SMTP_*`, `NOTIFY_*` |
| Navigateur : cookies (session, CSRF, état de la connexion SSO pendant 10 min), `localStorage` (`skriptor.theme`, `skriptor.locale`) | Terminal de l’utilisateur | Connexion, apparence et langue choisies | déconnexion ou expiration ; paramètres jusqu’à ce que l’utilisateur les supprime | – |
| Compte auprès du fournisseur d’identité | Base de données Keycloak (`kcdata`) ou IdP externe | Authentification unique | hors de Skriptor, même après une suppression du compte dans Skriptor | – |
| Métriques | `/api/metrics` (réseau interne uniquement) | Exploitation | uniquement des comptages (comptes, tâches par statut) | – |

Ce que les utilisateurs en voient : la page publique **« Durées de conservation »** (`/retention`,
accessible par un lien sur la page de connexion et dans le pied de page) et la page du compte
indiquent les durées définies ; la liste des tâches et la page de la tâche affichent la date de
suppression (uniquement en mode `on`). La page reproduit les durées, pas un texte juridique.

## 3. Connexions sortantes

Skriptor traite les enregistrements et les transcriptions sur le serveur même de l’exploitant ;
aucun service de transcription externe n’est utilisé. L’application ouvre elle-même les connexions
suivantes : téléchargements de modèles dans toute installation (à la première utilisation d’un
modèle), les autres uniquement si la fonctionnalité correspondante est configurée. Il n’existe pas
de liste d’autorisation pour le trafic sortant : l’API et le worker sont rattachés au réseau
`public`, qui dispose d’un accès à Internet ([SECURITY.md](SECURITY.md), « Infrastructure »).

| Destination | Quand | Ce qui est transféré |
|---|---|---|
| Hugging Face Hub et, pour certains modèles d’alignement, `download.pytorch.org` | Worker, à la première utilisation d’un modèle (ensuite mis en cache dans le volume `modelcache`) | Nom du modèle, adresse IP du serveur, pour la reconnaissance des locuteurs, le `HF_TOKEN` ; ni enregistrements ni textes |
| Fournisseur d’identité (OIDC) | uniquement avec SSO (`OIDC_ENABLED=true`) : l’API à chaque connexion SSO (jetons, clés) ; le navigateur à la connexion et à la déconnexion | paramètres OIDC habituels ; à la déconnexion, le jeton d’ID sous forme de `id_token_hint` dans le navigateur |
| Relais SMTP | facultatif, si `SMTP_HOST` et `SMTP_FROM` sont définis | voir E-mails ci-dessus |
| Have I Been Pwned (`api.pwnedpasswords.com`) | facultatif (`HIBP_CHECK_ENABLED=true`), pour un nouveau mot de passe | les cinq premiers caractères du hachage SHA-1 |
| API de GitHub (`api.github.com`) | facultatif (`UPDATE_CHECK=true`, désactivé par défaut) : l’API, lorsqu’un admin ouvre l’administration, au plus une fois par jour (une fois par heure après un échec) | adresse IP du serveur et dépôt interrogé (`UPDATE_CHECK_REPO`) ; ni données d’utilisateurs, ni version, rien qui identifie l’installation |
| Autorité de certification ACME (p. ex. Let’s Encrypt) | Caddy, uniquement si des certificats publics sont configurés au lieu de `tls internal` | Noms d’hôte |

La télémétrie des bibliothèques de ML est désactivée : les deux workers définissent
`PYANNOTE_METRICS_ENABLED=false`, `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` et
`DO_NOT_TRACK=1` (vérifié dans le code source des versions utilisées, voir
[OPERATIONS.md](OPERATIONS.md), « Minimisation des données »). Ils définissent aussi
`USE_HUB_KERNELS=NO`, afin que transformers ne télécharge, en plus des modèles, aucun noyau compilé
depuis des dépôts du Hugging Face Hub. Le navigateur ne charge de contenu que depuis le serveur
lui-même (CSP `default-src 'self'`, pas de polices externes, pas d’outils d’analyse d’audience). Un
`WHISPERX_DIARIZATION_MODEL` personnalisé peut contacter d’autres sources ; c’est à l’exploitant de
le vérifier. L’administration renvoie dans tous les cas vers la page des versions sur GitHub ; le
navigateur ne l’ouvre que lorsqu’un admin suit le lien ([OPERATIONS.md](OPERATIONS.md), « Version et
vérification des mises à jour »).

## 4. Conservation et suppression automatique

Les administrateurs définissent les durées à l’exécution (ou via `.env` avec
`RETENTION_LOCKED=true`) ; le service `maintenance` les applique toutes les heures. Ce que fait une
exécution, dans quel ordre et avec quels garde-fous (jamais les données de tâches non terminées,
les objets avant les entrées de base de données, l’aperçu avant la première suppression) :
[OPERATIONS.md](OPERATIONS.md), « Conservation et mode pilote » et « Service de maintenance et
exécutions de suppression ». Après une mise à jour vers cette version, une installation existante
ne supprime des données en fonction des durées qu’une fois qu’un administrateur a activé la
conservation.

**Copies résiduelles.** Même après une suppression dans l’application, des données subsistent aux
emplacements suivants jusqu’à ce que la condition indiquée soit remplie. Ces durées doivent figurer
dans la politique de suppression et, si nécessaire, dans les informations sur la protection des
données :

- **Sauvegardes** (`./backups`, base de données de l’application et fichiers de transcription, en
  option la base de données Keycloak) : jusqu’à ce que le dernier jeu antérieur à la suppression
  sorte de la rotation, en général après `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS` (14 jours). Si
  une partie des jeux échoue sur plusieurs exécutions (par exemple MinIO), des jeux complets plus
  anciens sont conservés plus longtemps. L’interface d’administration affiche la fenêtre et avertit
  si elle dépasse la durée de conservation du journal d’audit. L’exploitant assure lui-même le
  suivi des copies conservées ailleurs (hors site). Le profil ne sauvegarde pas les enregistrements
  sources (bucket `uploads`). Pendant une exécution, une copie non chiffrée des fichiers de
  transcription se trouve dans la mémoire vive du conteneur de sauvegarde.
- **Dumps non chiffrés hors de `./backups`**, uniquement si l’exploitant en crée : avant les mises
  à jour (`backups-pre-update/`, [OPERATIONS.md](OPERATIONS.md), « Mises à jour et retour
  arrière ») et de la base de données du Keycloak intégré (`backups-keycloak/`,
  [RUNBOOKS.md](RUNBOOKS.md), « Restauration ») : jusqu’à ce que l’exploitant les supprime ; il n’y
  a pas de rotation. Ne conservez pas les dumps antérieurs aux mises à jour plus longtemps que les
  images de la version dont ils proviennent.
- **Après une restauration**, les comptes et les tâches supprimés sont de retour. Le journal des
  effacements consigne ce qui a été supprimé depuis le dump, à condition que celui-ci ne soit pas
  plus ancien que le journal (fenêtre de sauvegarde plus 7 jours ; pour un jeu plus ancien,
  `restore-probe` émet un avertissement) ; `make erasure-replay` le supprime à nouveau. Cela n’a
  volontairement pas lieu automatiquement ([OPERATIONS.md](OPERATIONS.md), « Sauvegardes »). À
  l’inverse, le service de maintenance supprime, en tant qu’objets orphelins, les enregistrements
  et les fichiers de transcription des tâches créées après le dump (s’ils sont inhabituellement
  nombreux, seulement après confirmation de l’exploitant). Les durées de conservation s’appliquent
  de nouveau dès que la base de données restaurée est en mode `on`.
- **Journaux des conteneurs** : rotation selon la taille uniquement. L’API, le worker et le service
  de maintenance n’y écrivent ni adresses IP, ni paramètres d’URL, ni adresses e-mail, ni noms de
  fichiers : messages d’erreur SQL sans les paramètres de la requête, sortie d’erreur de ffmpeg sans
  les métadonnées de l’enregistrement. Exception : pour certaines erreurs de base de données, le
  message de PostgreSQL lui-même nomme déjà la valeur concernée (par exemple une adresse e-mail en
  double lors d’une violation de contrainte d’unicité) ; si une telle erreur se retrouve dans le
  journal, la valeur s’y trouve. Les lignes écrites par des versions antérieures subsistent jusqu’à
  ce que la rotation de Docker les élimine. D’autres services peuvent journaliser des données à
  caractère personnel, par exemple Keycloak (événements de connexion) ou PostgreSQL dans ses
  messages d’erreur ; leurs journaux doivent figurer dans la politique de suppression.
- **Redis** : la persistance (AOF, instantanés dans le volume `redisdata`) contient des clés
  expirées jusqu’à la prochaine réécriture ; le service de maintenance fait réécrire l’AOF
  quotidiennement.
- **PostgreSQL** : les lignes supprimées ou modifiées (par exemple des adresses IP retirées)
  subsistent sous forme d’anciennes versions de ligne jusqu’au prochain `VACUUM` (autovacuum), et
  dans le journal de transactions (WAL) jusqu’au recyclage de ses segments sur le disque.
- Les **règles de cycle de vie** de MinIO ne sont qu’un filet de sécurité au cas où le service de
  maintenance tomberait en panne ; elles suppriment quelques jours après l’expiration de la durée.
  En dehors du mode `on`, il n’y en a aucune.
- **Fichiers téléversés après une suppression** : une URL de téléversement reste valide jusqu’à
  1 h. Si un navigateur téléverse encore un fichier après la suppression, le service de maintenance
  supprime ce fichier en tant qu’objet orphelin dès qu’il date de plus de 24 h.
- **Tâche en cours supprimée** : si une tâche est supprimée pendant que le worker la traite,
  l’entrée et les fichiers dans le stockage objet disparaissent immédiatement ; le worker reçoit
  seulement le signal d’annulation et le vérifie entre ses étapes. D’ici là (pour les
  enregistrements longs, voire plusieurs heures), sa copie de l’enregistrement reste dans
  `/models/tmp` et l’enregistrement en mémoire vive ; ensuite, il supprime la copie et retire les
  fichiers de transcription qu’il téléverse encore.
- **Hors de Skriptor** : le compte auprès du fournisseur d’identité (une nouvelle connexion SSO crée
  un nouveau compte vide), les boîtes aux lettres et les journaux du relais SMTP, les fichiers de
  transcription et les exports téléchargés sur les terminaux des utilisateurs, les historiques de
  navigation. Les téléchargements sont envoyés avec `Cache-Control: no-store` afin que les fichiers
  de transcription ne restent pas dans le cache du navigateur.

Lors d’une suppression de compte, le journal d’audit est pseudonymisé, et non anonymisé : le type
d’événement, la date et l’heure ainsi que l’UUID du compte subsistent jusqu’à ce que la durée de
conservation du journal d’audit les supprime.

## 5. Droits des personnes concernées

| Droit | Ce que Skriptor fournit | Ce que l’exploitant prend en charge lui-même |
|---|---|---|
| Droit d’accès, portabilité des données (art. 15 et 20 RGPD (en allemand : DSGVO)) | « Exporter mes données » sur la page du compte : archive ZIP contenant les données du compte, les tâches, les fichiers de transcription encore stockés (dans les formats produits), les entrées d’audit propres au compte avec adresse IP et agent utilisateur, ainsi que les actions des administrateurs sur le compte, y compris les accès des administrateurs à ses fichiers de transcription (JSON). Les administrateurs peuvent exporter les données de n’importe quel compte, y compris des comptes désactivés et de ceux en cours de suppression ([OPERATIONS.md](OPERATIONS.md), « Droit d’accès et export des données ») | Informations sur les finalités, les destinataires et les durées (informations sur la protection des données) ; données chez l’IdP, dans le relais SMTP, dans les journaux et les sauvegardes ; adresses IP des connexions échouées (volontairement exclues de l’export, car elles peuvent provenir de tiers ; à décider au cas par cas) ; personnes figurant dans des enregistrements sans compte |
| Rectification (art. 16) | Les comptes SSO reprennent l’adresse e-mail vérifiée de l’IdP à chaque connexion | Adresse e-mail des comptes locaux (pas d’interface ; recréer le compte ou modifier directement la base de données) ; contenu des transcriptions (les utilisateurs les téléchargent et les corrigent ailleurs) |
| Effacement (art. 17) | « Supprimer le compte » sur la page du compte et dans la gestion des utilisateurs : compte, tâches, enregistrements, fichiers de transcription, compteurs Redis ; entrées d’audit pseudonymisées. Les utilisateurs peuvent supprimer des tâches individuelles à tout moment. Les durées entraînent une suppression automatique | Compte auprès de l’IdP ; sauvegardes (restauration avec `make erasure-replay`) ; boîtes aux lettres ; personnes figurant dans des enregistrements sans compte : supprimer la tâche en accord avec la personne qui l’a téléversée |
| Limitation du traitement (art. 18) | « Désactiver » bloque la connexion et protège le compte contre la suppression pour inactivité | Il n’existe pas de blocage de tâches individuelles empêchant l’application des durées : les sauvegarder au préalable au moyen d’un export administrateur ou adapter les durées (s’applique à tous) |
| Opposition (art. 21), retrait du consentement | Chaque personne peut désactiver les notifications par e-mail sur la page du compte | sur le plan organisationnel |

Toute personne qui ne peut pas se connecter (compte désactivé, en cours de suppression, en attente
d’approbation en mode pilote) s’adresse aux administrateurs ; pour ces comptes, l’export et la
suppression sont disponibles dans la gestion des utilisateurs.

## 6. Mesures techniques et organisationnelles

Skriptor intègre les mesures suivantes (détails et limites dans [SECURITY.md](SECURITY.md)) :

- **Accès au système et aux données** : mots de passe hachés avec Argon2id, authentification à deux
  facteurs facultative, SSO via OIDC avec PKCE, protection contre la force brute, sessions côté
  serveur, protection CSRF, rôles `user`/`admin`. Chaque personne ne voit que ses propres tâches ;
  **les administrateurs peuvent consulter toutes les tâches et tous les fichiers de
  transcription**. Tout accès à la transcription d’une autre personne est journalisé
  (téléchargement, ainsi que l’aperçu sur la page de la tâche, qui charge automatiquement la
  transcription ; `foreign_artifact_accessed`, dans l’export des données de la personne concernée
  sans le nom de l’administrateur) ; la liste et les métadonnées des tâches ne le sont pas.
- **Séparation et minimisation** : segmentation du réseau (base de données, Redis, MinIO sans accès
  à Internet et sans ports exposés sur l’hôte), en option un rôle de base de données sans droits DDL
  ni droits de superutilisateur pour api, le service de maintenance et le worker
  (`POSTGRES_APP_USER`), adresses e-mail dans le journal d’audit et dans le verrouillage du compte
  uniquement sous forme de référence pseudonyme, en option uniquement le réseau de l’adresse IP
  (`AUDIT_TRUNCATE_IP`), aucun nom d’affichage pour les comptes SSO, aucun nom de fichier dans les
  e-mails (par défaut), journaux d’accès sans adresses IP complètes (Caddy : réseau uniquement,
  API : aucune).
- **Chiffrement en transit** : TLS entre le navigateur et Caddy. À l’intérieur du réseau Docker, les
  services communiquent entre eux sans chiffrement.
- **Politique de suppression** : durées, aperçu, journal des exécutions, suppression de compte en
  deux phases, journal des effacements pour les restaurations.
- **Journalisation** : journal d’audit pour les connexions, les actions sur les comptes et
  les actions d’administration, les exports, les suppressions et les exécutions de suppression.

Non inclus, à organiser par l’exploitant :

- **Chiffrement au repos** : seul le secret 2FA est chiffré dans la base de données, et les jeux
  dans `./backups` sont chiffrés avec age (à l’exception de la copie du journal des effacements, qui
  ne contient que des UUID). La base de données, MinIO, Redis et les journaux sont stockés sans
  chiffrement sur l’hôte ; l’exploitant met en place le chiffrement du disque (p. ex. LUKS).
- **Accès à l’hôte** : quiconque peut utiliser Docker ou root sur l’hôte peut lire toutes les
  données (volumes, `./secrets`, `.env`). Maintenez ce groupe restreint et journalisez ses accès.
- **Sauvegardes** : le profil `backup` sauvegarde la base de données de l’application, les fichiers
  de transcription et, en option, la base de données Keycloak, chiffrés avec age, sur le même hôte.
  Il ne sauvegarde ni les enregistrements sources, ni Redis, ni `./secrets` ; sans
  `app_secret_key`, les secrets 2FA d’une sauvegarde restaurée sont illisibles. L’exploitant
  organise la mise en sécurité de la clé privée age (pas sur le serveur), le stockage hors de l’hôte
  et la conservation de ces copies.
- **Disponibilité** : un seul hôte, pas de réplication.
- **Mises à jour** : maintenez les images et les dépendances à jour ([OPERATIONS.md](OPERATIONS.md),
  « Épinglage des images »).
- **Comptes d’administrateur** : la 2FA n’est pas imposée ; exigez-la pour les administrateurs par
  des mesures organisationnelles (avec SSO, dans le fournisseur d’identité).

## 7. Liste de contrôle pour les exploitants

Les points suivants sont **à vérifier** avant la mise en production ; la liste n’est pas
exhaustive.

1. **Clarifier le rôle** : qui est le responsable du traitement ? Skriptor est-il exploité pour le
   compte de tiers (sous-traitance, art. 28 RGPD) ?
2. **Base légale** pour chaque finalité (art. 6 RGPD), y compris pour les personnes figurant dans
   les enregistrements. Pour les enregistrements de conversations : consentement ou autre base
   légale pour les personnes enregistrées ; l’enregistrement à leur insu de paroles prononcées à
   titre privé peut constituer une infraction pénale (§ 201 StGB (code pénal allemand)).
3. **Catégories particulières** (art. 9 RGPD) : les enregistrements peuvent contenir des
   informations relatives à la santé, à l’appartenance syndicale ou d’autres informations
   sensibles ; pour la reconnaissance des locuteurs, voir la section 8.
4. **Obligations d’information** (art. 13 et 14 RGPD) : rédiger les informations sur la protection
   des données et placer leur lien sous Administration → « Liens juridiques » (page de connexion,
   pied de page, page d’attente), de même pour les mentions légales ; `PRIVACY_URL` et `IMPRINT_URL`
   dans le `.env` ne sont que les valeurs initiales, contraignantes avec `LEGAL_LINKS_LOCKED=true`
   ([OPERATIONS.md](OPERATIONS.md), « Informations sur la protection des données et mentions légales »). La cartographie des données et la page « Durées de
   conservation » fournissent les informations sur les données et les durées ; la fenêtre de
   sauvegarde et les copies résiduelles (section 4) en font partie.
5. **Registre des activités de traitement** (art. 30 RGPD) : l’établir en s’appuyant sur la
   section 2.
6. **Définir les durées** et les paramétrer sous Administration ; après une mise à jour, vérifier
   l’aperçu et activer la conservation. Tenir compte des obligations légales de conservation propres
   à votre domaine (allonger les durées plutôt que de collecter les données ailleurs).
7. **Contrats** (art. 28 RGPD) avec l’hébergeur ou le centre de données, le fournisseur SMTP, le
   fournisseur d’identité externe et le lieu de stockage des sauvegardes hors site ; pour les
   prestataires situés hors de l’UE, vérifier le transfert (chapitre V du RGPD). La récupération
   de modèles depuis le Hugging Face Hub transfère elle aussi l’adresse IP du serveur, tout comme
   la vérification facultative des mises à jour auprès de GitHub (`UPDATE_CHECK=true`).
8. **Analyse d’impact relative à la protection des données (AIPD)** (art. 35 RGPD) : vérifier si
   elle est requise, par exemple en cas de traitement à grande échelle de conversations, de données
   des salariés ou de contenus sensibles.
9. **Salariés** : le journal d’audit, la dernière activité et les données des tâches peuvent
   permettre de tirer des conclusions sur le comportement et les performances. Vérifier la
   codétermination (§ 87, al. 1, n° 6 BetrVG (loi allemande sur l’organisation des entreprises) ou
   droit de la représentation du personnel) et la protection des données des salariés (art. 88
   RGPD, § 26 BDSG (loi fédérale allemande sur la protection des données)) ; encadrer l’accès des
   administrateurs aux fichiers de transcription.
10. **Accès au terminal** (§ 25 TDDDG (loi allemande sur la protection des données dans les
    télécommunications et les services numériques)) : Skriptor ne dépose des cookies que pour la
    session, la protection CSRF et la connexion SSO, et enregistre l’apparence et la langue dans
    `localStorage` ; vérifier si ceux-ci sont considérés comme strictement nécessaires.
11. **Rôles et droits** : qui est administrateur (voit tous les fichiers de transcription), qui a
    accès à l’hôte, aux sauvegardes et à `./secrets` ? Exiger la 2FA pour les administrateurs.
12. **Violations de données à caractère personnel** (art. 33 et 34 RGPD) : définir le circuit de
    notification et les responsabilités ; le journal d’audit et `make audit-ref` facilitent
    l’investigation.
13. **Demandes des personnes concernées** : définir la procédure pour le droit d’accès,
    l’effacement et la rectification (section 5), y compris pour les personnes sans compte.
14. **Sauvegardes et restauration** : définir la conservation des jeux, le stockage hors de l’hôte,
    la mise en sécurité de la clé privée age et la procédure de restauration
    (`make restore-probe`, `make erasure-export`, `make erasure-replay`), puis s’y exercer.
15. **Mode pilote et rôles auprès de l’IdP** : qui est autorisé à se connecter ? `PILOT_MODE` et
    `OIDC_REQUIRED_ROLES` restreignent le cercle des personnes autorisées
    ([OPERATIONS.md](OPERATIONS.md)).

## 8. Reconnaissance des locuteurs

La reconnaissance des locuteurs (pyannote), facultative, sépare les voix au sein d’un
enregistrement. Ce faisant, des caractéristiques vocales (embeddings) sont générées dans la mémoire
vive du worker ; seules les étiquettes de locuteur (`SPEAKER_00`, `SPEAKER_01`, …) associées aux
segments de texte sont stockées, aucun embedding, et il n’y a aucun rapprochement avec des personnes
connues d’un enregistrement à l’autre. Il convient de vérifier si, et dans quels cas, il s’agit d’un
traitement de données biométriques au sens de l’art. 9 RGPD. La fonctionnalité peut être désactivée
pour chaque tâche et n’est disponible que si un jeton Hugging Face est configuré (`HF_TOKEN` ou
`secrets/hf_token` avec `DIARIZATION_ENABLED=true`).

## 9. Ce que Skriptor ne fait pas

- Skriptor ne génère pas d’informations sur la protection des données ni aucun autre texte
  juridique et ne recueille pas de consentement ; il renvoie aux textes de l’exploitant.
- Pas de chiffrement au repos, sauf pour le secret 2FA et les sauvegardes ; pas de sauvegarde des
  enregistrements sources ni de Redis, et une sauvegarde de la base de données Keycloak uniquement
  avec `BACKUP_KEYCLOAK_DB=true`.
- Pas d’anonymisation : le journal d’audit est pseudonymisé lors d’une suppression de compte.
- Pas de suppression auprès du fournisseur d’identité, dans les boîtes aux lettres ni dans les
  journaux des conteneurs.
- Pas de rejeu automatique des suppressions après une restauration (volontairement ; voir la
  section 4).
- Pas de blocage de comptes ou de tâches individuels empêchant l’application des durées (art. 18)
  et pas d’interface pour modifier l’adresse e-mail des comptes locaux.
- Pas de liste d’autorisation pour le trafic sortant de l’API et du worker.
- Aucune garantie de conformité juridique et aucune certification.
