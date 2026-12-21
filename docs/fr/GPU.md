[English](../GPU.md) · [Deutsch](../de/GPU.md) · **Français**

# Utilisation du GPU sur le NVIDIA DGX Spark (GB10 Grace-Blackwell)

Comment **Skriptor** accélère par GPU son worker de transcription sur le DGX Spark.

**En bref :** sur le DGX Spark (ARM64/aarch64 + GPU Blackwell, `sm_121`), presque tout fonctionne
nativement — **sauf CTranslate2**, le backend ASR sur lequel reposent faster-whisper/WhisperX. Pour
celui-ci, il n’existe **aucun wheel CUDA officiel pour aarch64** (situation à la mi-2026, avec CTranslate2 4.8.1) ;
il faut donc le compiler avec CUDA à partir des sources. C’est exactement ce que fait
[`backend/Dockerfile.gpu`](../../backend/Dockerfile.gpu).

## Ai-je besoin de `Mekopa/whisperx-blackwell` ?

En partie — **pour une seule chose : une version de CTranslate2 compatible CUDA.** Sans elle, la
transcription sur le DGX Spark se rabat silencieusement sur le CPU (lente). Tout le reste est désormais
natif :

| Composant | État sur le DGX Spark à la mi-2026 |
|---|---|
| **PyTorch** | ✅ natif via `--index-url https://download.pytorch.org/whl/cu130` (aarch64/CUDA 13). Le `pip install torch` par défaut échoue (`libcudart.so.12`). |
| **torchaudio** | ✅ Le wheel PyPI `torchaudio==2.9.1` (aarch64) se charge avec le torch NGC 2.9.0a0 — mais uniquement avec `--no-deps`, sinon son épinglage `torch==2.9.1` évince le torch NGC. NGC 25.10 **n’en fournit plus lui-même**. **Évitez NGC 25.12.** Détails dans le tableau ci-dessous. |
| **pyannote.audio** (diarisation) | ✅ fonctionne dès que torch fonctionne avec CUDA. |
| **CTranslate2** (ASR) | ❌ **aucun wheel CUDA officiel pour aarch64** → compiler à partir des sources avec CUDA (ou un binaire communautaire). |

Les substitutions d’architecture `sm_121→sm_90` et les correctifs `.abs()` de torchaudio que fournit
`whisperx-blackwell` étaient des contournements pour CUDA 12.8 et ne sont **plus nécessaires sous
CUDA 13**. C’est pourquoi notre image GPU repose sur un conteneur NGC CUDA 13 et ne compile
par-dessus que CTranslate2 — plus légère que le dépôt du fork.

## Comment ce projet le résout

`backend/Dockerfile.gpu` :
- Base : `nvcr.io/nvidia/pytorch:25.10-py3` (CUDA 13, torch compatible Blackwell, aarch64).
- Compile **CTranslate2 avec CUDA** à partir des sources (`-DWITH_CUDA=ON -DWITH_MKL=OFF -DWITH_OPENBLAS=ON
  -DOPENMP_RUNTIME=COMP`). La source est le tag `v${CT2_VERSION}` ; la CI vérifie qu’il pointe
  toujours vers le commit validé (`want=` dans `.github/workflows/ci.yml`) et qu’aucune branche du
  même nom n’existe ; ne modifiez `CT2_VERSION` et `want` qu’ensemble. Avant une reconstruction de
  l’image GPU, faites la même vérification à la main (version telle que définie dans `.env`) :
  `v=$(sed -n 's/^CT2_VERSION=//p' .env); git ls-remote https://github.com/OpenNMT/CTranslate2.git "refs/heads/v${v:-4.8.1}" "refs/tags/v${v:-4.8.1}^{}"`
  doit renvoyer exactement une ligne `refs/tags/v…^{}` avec ce commit.
- Installe WhisperX + l’application Skriptor sans écraser torch/CTranslate2 : la couche ML
  (faster-whisper, pyannote.audio, transformers … ainsi que toutes les sous-dépendances que l’image
  NGC ne fournit pas ou fournit dans une version trop ancienne) provient, avec hachages et
  `--no-deps`, de `backend/requirements-gpu.lock`, c.-à-d. exactement dans les versions du fichier de
  verrouillage. Avec une résolution libre, des paquets PyPI plus récents (torchcodec 0.17,
  pyannote-core 6.1 …) avaient remplacé le torch NGC par torch 2.15, après quoi torchaudio ne se
  chargeait plus.
  Le fichier de verrouillage remplace aussi des paquets NGC que l’installation de base
  (`pip install .`) conserve parce qu’ils satisfont ses exigences sans borne supérieure : ceux qui
  sont trop anciens pour la pile ML (numpy pour pyannote-metrics, regex et safetensors pour
  transformers 5, idna pour httpx2) et ceux qui présentent des vulnérabilités connues (urllib3,
  certifi, anyio, filelock, fsspec, requests, protobuf, Pillow, msgpack). Il contient en outre
  `kernels` (épinglé aussi dans `[worker]`) et sa dépendance `tomlkit` : transformers déclare
  `kernels` comme dépendance à partir de la 5.25, et `from_pretrained` lève une erreur sans lui tant
  que les noyaux du Hub ne sont pas désactivés ; comme `--no-deps` laisse passer une dépendance
  manquante, un worker démarré sans ce réglage sauterait alors l’alignement des mots, avec un simple
  avertissement, pour chaque langue alignée par un modèle Wav2Vec2 de Hugging Face (toutes sauf en,
  fr, de, es et it). Les deux workers définissent `USE_HUB_KERNELS=NO`, afin que transformers ne
  récupère aucun noyau compilé depuis des dépôts du Hub et que les modèles s’exécutent avec le code
  torch propre à transformers (OPERATIONS.md, « Télémétrie des workers »). La CI vérifie le fichier
  de verrouillage avec pip-audit, et ses hachages auprès de PyPI ; pip-audit n’accepte que les avis
  de sécurité non atteignables listés dans SECURITY.md, « Limitations connues », chacun seulement
  tant que le fichier de verrouillage épingle la version concernée.
  Ne modifiez les versions épinglées qu’en même temps que `[worker]` dans `pyproject.toml` (un test le
  vérifie, y compris l’épinglage de whisperx dans `Dockerfile.gpu`), puis lancez `make lock-gpu` :
  il récupère à nouveau sur PyPI les hachages de chaque version épinglée, si bien qu’une version
  modifiée reçoit ceux de sa propre publication.
  Comme `--no-deps` ne résout rien, pip ne vérifie pas non plus si les dépendances sont compatibles
  entre elles : au préalable, comparez avec la liste des paquets de l’image NGC (les paquets que NGC
  fournit dans une version trop ancienne ont leur place dans le fichier de verrouillage) ; ensuite, lancez la
  construction sur le Spark et exécutez une tâche avec alignement et diarisation.
- Se termine par un **test de fumée** qui importe toute la pile (y compris `transformers.Pipeline`
  et `ffprobe`) — ainsi, des dépendances cassées font échouer la *construction* plutôt que la
  première tâche.

Le worker CPU (`backend/Dockerfile`) installe lui aussi whisperx avec `--no-deps`, mais sans fichier
de verrouillage : `TORCH_SPEC` fixe la pile torch (torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0
depuis l’index CPU), pip résout le reste de `[worker]` en fonction de celle-ci, et un `pip check` lors
de la construction échoue si `[worker]` ne couvre pas une dépendance d’exécution de whisperx. Les
deux workers partagent les versions épinglées de la couche ML définies dans `[worker]`, mais pas torch
(torch NGC 2.9 ici, torch 2.15 là-bas) : une exécution du worker CPU n’indique en rien si le worker
GPU fonctionne encore avec un nouvel épinglage.

> **Architecture GPU (piège important).** CTranslate2 4.8.1 configure CUDA au moyen du module
> *obsolète* `FindCUDA` (avertissement CMP0146). Celui-ci ignore `CMAKE_CUDA_ARCHITECTURES` et
> utilise à la place `CUDA_ARCH_LIST` → `cuda_select_nvcc_arch_flags`. Cette fonction auxiliaire ne
> comprend que les capacités de calcul (compute capabilities) à **un seul chiffre** et ne connaît rien
> au-delà d’Ampere — une valeur à deux chiffres comme `12.0` est rejetée avec le message
> « Unknown CUDA Architecture Name », et sans valeur, elle détecte automatiquement une liste
> « common » contenant `compute_53`, que **CUDA 13 ne prend plus en charge**
> (`nvcc fatal: Unsupported gpu architecture 'compute_53'`). C’est pourquoi nous compilons pour
> l’architecture la plus élevée qu’elle sait générer — **Hopper (`9.0`) plus PTX**
> (`CUDA_ARCH_LIST=9.0+PTX`). Au premier chargement d’un kernel, le pilote CUDA compile à la volée
> (JIT) le PTX `compute_90`, en compatibilité ascendante, pour le GPU Blackwell du Spark
> (`sm_120`/`sm_121`) ; le cache JIT se trouve sous `/models`. Les grosses GEMM passent de toute
> façon par cuBLAS, qui prend nativement en charge Blackwell. Pour d’autres GPU : `--build-arg CUDA_ARCH_LIST="8.6+PTX"`.

Pour démarrer :

```bash
COMPOSE_PROFILES=gpu docker compose up -d --build       # + Keycloak externe le cas échéant, voir OPERATIONS.md
```

N’appliquez les mises à jour ultérieures qu’après avoir drainé le worker (OPERATIONS.md, « Mises à
jour et redémarrages sans perte de tâches »), sinon l’API reste indisponible jusqu’à la fin de la
tâche en cours.

Prérequis sur l’hôte : un pilote NVIDIA récent (CUDA 13, p. ex. 580.x) et le
**NVIDIA Container Toolkit** (`nvidia-ctk runtime configure`). Le profil Compose `gpu` réserve le GPU
via `deploy.resources.reservations.devices`.

> ✅ **Vérifié sur le matériel (DGX Spark, GB10).** Toutes les images se construisent ; l’ASR **et**
> la reconnaissance des locuteurs s’exécutent sur le GPU. Mesuré : un **MP3 de 30 minutes, diarisation
> comprise, en ~2,5 minutes** (~12× le temps réel, `large-v3`, float16). Vérifiez par vous-même :
> ```bash
> docker compose exec worker-gpu python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
> # -> True NVIDIA GB10
> docker compose exec worker-gpu python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"
> # -> 1   (0 ⇒ CTranslate2 compilé sans CUDA, vérifier alors compilation/arch)
> ```
> La CI ne construit **pas** cette image (pas de runner Blackwell) — construisez donc toujours les
> modifications de `Dockerfile.gpu` sur le matériel cible.

> ⚠️ **La mesure ci-dessus est antérieure au fichier de verrouillage actuel.** Elle vaut pour la
> version antérieure à la mise à jour vers transformers 5.24.1, nltk 3.10.4 et whisperx 3.8.7rc1
> (ainsi que les paquets NGC remplacés, CHANGELOG, 0.3.0) et n’a pas été refaite. Le
> `requirements-gpu.lock` actuel, avec transformers 5.25.1, a été vérifié sur le Spark le
> 2026-12-22, avec la transcription (`large-v3`, taille de lot 16), l’alignement et la diarisation,
> tous sur le GPU : un dialogue de test en anglais de 58 secondes à deux voix a abouti en 7,4
> secondes, un dialogue en néerlandais de 55 secondes en 16,2 secondes (son modèle d’alignement
> provient de Hugging Face) ; pour les deux, le worker a consigné `align_done`, chaque mot a reçu un
> horodatage (157 et 159) et les deux locuteurs ont été correctement attribués dans les 8 tours de
> parole du dialogue. Le worker ignore un alignement en échec avec un simple avertissement : pour le
> vérifier après une mise à jour, exécutez une tâche et cherchez `align_done` dans le journal du
> worker (`align_skipped` signifie un échec). Incluez une langue autre que en, fr, de, es et it :
> seules ces cinq langues sont alignées sans transformers, par des modèles propres à torchaudio, si
> bien qu’une tâche dans l’une d’elles ne montre pas si transformers fonctionne encore.

### Dépendances Python sur l'image NGC (merci de ne pas « faire le ménage »)

L’image NGC n’est **pas** un environnement PyPI ordinaire. Chacune de ces cinq interventions dans
`Dockerfile.gpu` est motivée par un échec réellement survenu — si vous les supprimez, vous cassez le
worker GPU :

| Intervention | Pourquoi |
|---|---|
| Installer `ffmpeg` | WhisperX appelle `ffprobe`/`ffmpeg` en tant que binaires → sinon `[Errno 2] No such file or directory: 'ffprobe'`. |
| `pip uninstall -y torchao` | Le torchao de NGC est plus ancien que ce qu’attend transformers ; constaté avec `transformers 4.57.6` : lors d’un accès **différé** (lazy) à `transformers.Pipeline`, transformers importe `torchao.prototype.safetensors.safetensors_utils` → la diarisation échoue avec « Could not import module 'Pipeline' ». torchao n’est pas nécessaire (c’est CTranslate2 qui se charge de la quantification). |
| Épingler `torchaudio==2.9.1` | NGC 25.10 ne fournit **aucun** torchaudio. pyannote en a besoin ; pip prendrait la version la plus récente (2.11, compilée pour torch 2.11) → `Could not load _torchaudio.abi3.so` avec le torch NGC 2.9. La 2.9.1 correspond à l’ABI de torch 2.9. |
| `whisperx` avec `--no-deps` | whisperx épingle `torch~=2.8.0` → avec ses dépendances, `ResolutionImpossible` face au torch NGC 2.9. Ses dépendances d’exécution (omegaconf ainsi que `antlr4-python3-runtime`, pyannote.audio, transformers …) proviennent du fichier de verrouillage. |
| Couche ML depuis `requirements-gpu.lock` avec `--no-deps --require-hashes` | Sans résolution, aucune version publiée sur PyPI ne peut remplacer le torch NGC : avec une résolution libre, torchcodec 0.17, pyannote-core 6.1 … avaient entraîné l’installation de torch 2.15, après quoi torchaudio ne se chargeait plus. Un fichier de contraintes à la place du fichier de verrouillage n’y change rien : pip abandonne avec `resolution-too-deep`, car il ne parvient pas à concilier les métadonnées de torchaudio et de torchcodec avec la préversion de torch fournie par NGC. |

Sans gravité, à ignorer sans crainte : un avertissement de chargement de `libtorchcodec_core4.so`
(torchaudio se rabat sur ffmpeg). `triton` semble manquant lors de vérifications naïves des
dépendances — NGC le fournit sous le nom **`pytorch-triton`** ; veuillez ne **pas** installer
par-dessus le `triton` de PyPI. Un `pip check` dans l’image finale ne signale que ce qui
suit et se termine donc avec le code 1 (vérifié sur le Spark le 2026-12-22 ; aucune ne
concerne transformers, `kernels` ou `tomlkit`), toutes sans gravité : des épinglages dans les
métadonnées que `--no-deps` ignore délibérément, ou des paquets NGC que le worker n’utilise pas.

- whisperx exige `torch~=2.8.0`, `torchaudio~=2.8.0` et `torchvision~=0.23.0` (NGC fournit torch
  2.9.0a0 et torchvision 0.24.0a0) : de simples épinglages dans les métadonnées, sans incidence à
  l’exécution.
- `torchaudio 2.9.1 has requirement torch==2.9.1, but you have torch 2.9.0a0+…nv25.10` : même ABI,
  c’est pourquoi la construction installe torchaudio avec `--no-deps`.
- `numba … requires numpy<2.4` (numba de NGC, inutilisé).
- `nvidia-dali-cuda130 … requires packaging<=25.0` : kombu 5.7 avec `[redis]` épingle
  `packaging==26.3` ; DALI n’est pas utilisé.
- `nvidia-resiliency-ext … requires pynvml` : la construction propre à NGC supprime déjà pynvml ; le
  paquet n’est pas utilisé.

Toute autre ligne est nouvelle et doit être analysée avant le déploiement.

## Alternatives (inutiles — à titre indicatif)

1. **Binaire communautaire** : installer `assix/ctranslate2-aarch64-cuda13-binaries` (CTranslate2
   4.6.0, CUDA 13, GB10) en tant que wheel dans `Dockerfile.gpu` au lieu de le compiler.
2. **Image prête à l’emploi** : `mekopa/whisperx-blackwell` ou `WillIsback/whisperx-gb10` — elles
   fonctionnent aujourd’hui, mais sont figées sur CUDA 12.8 / des versions épinglées plus anciennes.

## Réglages

- `WHISPERX_COMPUTE_TYPE=float16` (valeur par défaut sur GPU), un `WHISPERX_BATCH_SIZE` plus grand
  (p. ex. 16). Le worker utilise cette valeur pour chaque tâche dépourvue de son propre `batch_size`
  (l’interface web n’en envoie jamais) ; après une modification, `docker compose up -d --no-build worker-gpu`
  suffit (drainez d’abord les tâches en cours, OPERATIONS.md, « Mises à jour et redémarrages sans
  perte de tâches (Drain) ») ; l’API n’a pas besoin de cette valeur. Des lots plus grands nécessitent
  davantage de mémoire GPU, c.-à-d., avec la mémoire unifiée, de la mémoire vive de l’hôte : mesurez
  une tâche de référence avant d’augmenter la taille de lot (voir OPERATIONS.md, « Limites de
  ressources »).
- Modèles plus grands (`large-v3`) via `WHISPERX_ALLOWED_MODELS`/`WHISPERX_DEFAULT_MODEL`.
- Plusieurs GPU : un worker par GPU, chacun avec son propre `CUDA_VISIBLE_DEVICES` et son propre nom
  `-n`.

Les sources sur la situation de Blackwell sont documentées dans les recherches du projet (entre autres
le ticket WhisperX #1326, les scripts de compilation de CTranslate2, le forum PyTorch sur la
compatibilité sm_120/sm_121).
