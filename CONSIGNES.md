# CONSIGNES — reprise du projet UAM V1

À lire avant toute action sur un autre poste. Ce fichier décrit l'état du
dépôt, les règles à ne pas contourner et la prochaine étape. En cas de doute,
`specs/mission.md` (la constitution) prime sur toute décision ad hoc.

## 1. État du projet

- **R0 est clôturée** : la constitution (`specs/`), le benchmark mesuré
  (`benchmarks/`) et le rapport `benchmarks/BENCHMARK.md` sont commités et
  poussés sur `main`.
- **R1 est clôturée** : le socle de stockage est livré (`docker-compose.yml`,
  migration des 4 tables, scripts de fumée et de persistance). Le test a été
  exécuté avec succès, y compris après redémarrage du conteneur.
- **R2 est clôturée** : le filtre de secrets (`src/uam/secrets.py`) et ses
  tests par catégorie passent. Le projet Python 3.11 est synchronisé avec
  `uv`. La prochaine étape est **R3 — Importateur JSONL**.
- **Aucun importateur ni serveur MCP n'existe encore.**
- Le dossier `UAM V1 — Dossier de conception technique.md` est la source de
  conception. Il est volontairement **non modifié** ; les corrections à y
  apporter sont listées dans `benchmarks/BENCHMARK.md` §6.2 et doivent être
  appliquées explicitement, pas au détour d'un commit.
- Dépôt : https://github.com/simonet85/uam-claude, branche `main`.
- Jalon R0 : commit `b8521f6` avant l'ajout de ce fichier.

## 2. Récupérer le dépôt

```bash
git clone https://github.com/simonet85/uam-claude.git
cd uam-claude
git log --oneline -5
```

Sous Windows, utiliser Git Bash. Pour travailler sur l'importateur WSL2,
cloner dans WSL2 (`~/uam-claude`) plutôt que d'accéder au dépôt Windows depuis
WSL2 : les chemins et les fins de ligne restent ainsi natifs.

## 3. Prérequis

| Élément | Exigence |
| --- | --- |
| Python | **3.11** (un venv 3.12 sans torch a déjà fait échouer le benchmark) |
| `uv` | 0.11.x ou plus récent |
| Docker | Docker Desktop (Windows) ou Docker Engine + Compose (WSL2) |
| RAM | 16 Go recommandés ; 8 Go possibles mais le run HNSW 50k peut saturer |
| Disque | ~2 Go pour e5-small + MiniLM, 4,3 Go pour bge-m3 optionnel, image Docker |
| Réseau | nécessaire au premier téléchargement des modèles et de l'image ; le fonctionnement visé est hors ligne |

Le benchmark de rappel a été exécuté avec : Python 3.11.0, `uv` 0.11.16,
PyTorch 2.13.0+cpu, Transformers 5.15.1, NumPy 2.4.6, Docker 29.8.2,
PostgreSQL 16.16, pgvector 1.0.0, `mcp` 2.3.0.

## 4. Environnement du benchmark

Depuis `benchmarks/`, deux options selon ce qui est déjà installé sur le poste.

### Option A — torch/transformers déjà présents (méthode utilisée)

```bash
cd benchmarks
uv venv --system-site-packages .venv --python "C:/Users/<user>/AppData/Local/Programs/Python/Python311/python.exe"
uv pip install --python .venv/Scripts/python.exe scikit-learn psutil "psycopg[binary]" sentencepiece mcp
```

Sous WSL2, remplacer `Scripts/python.exe` par `bin/python` et le chemin
Python par celui de `python3.11`.

### Option B — installation complète dans le venv

```bash
cd benchmarks
uv venv --python 3.11 .venv
uv pip install --python .venv/Scripts/python.exe numpy torch transformers sentencepiece scikit-learn psutil "psycopg[binary]" mcp
```

Vérifier avant de lancer quoi que ce soit :

```bash
.venv/Scripts/python.exe -c "import torch, transformers, numpy; print(torch.__version__, transformers.__version__, numpy.__version__)"
```

Les modèles Hugging Face sont mis en cache dans `benchmarks/.cache/hf`
(ignoré par git). `run_retrieval.py` fixe `HF_HOME` sur ce dossier.
Pour un fonctionnement hors ligne après le premier téléchargement :
`HF_HUB_OFFLINE=1`.

## 5. Reproduire ou vérifier les mesures

Les résultats sont déjà dans `benchmarks/results/` et synthétisés dans
`benchmarks/BENCHMARK.md`. **Ne pas relancer les benchmarks « pour voir »** :
ils coûtent du temps et le run HNSW 50k est sensible à la mémoire. Relancer
seulement si le modèle, la version de pgvector ou le matériel change.

```bash
cd benchmarks

# Environnement et hashs du dataset
.venv/Scripts/python.exe harness/env.py

# Rappel embeddings (e5-small + MiniLM)
.venv/Scripts/python.exe harness/run_retrieval.py

# bge-m3 optionnel (2,3 Go de poids, 4,3 Go de cache sans symlinks Windows)
.venv/Scripts/python.exe harness/run_retrieval.py --models bge-m3 --out results/retrieval_bge_m3.json

# Index pgvector : shm=1g requis, fermer les applications gourmandes
.venv/Scripts/python.exe harness/run_vectorstore.py --npz .cache/embeddings/e5-small-512-564dd3896f80-ce078c521e12.npz --count 50000

# Inspection locale en lecture seule, agrégats uniquement
.venv/Scripts/python.exe harness/inspect_local_sessions.py --include-wsl
```

Contrôles de reproductibilité :

- Hashs attendus du dataset :
  `episodes.jsonl` = `564dd3896f80eaffd8a4692171bef9ca794fb742ef195eba0282f99f1e2c356d`,
  `queries.jsonl` = `ce078c521e128873d959d95b87b5a5fe424fd0e7ea8e5fdb626ae6d137ac2196`.
  Si ces hashs diffèrent, **ne pas continuer** : les caches d'embeddings et les
  chiffres du rapport ne correspondent plus.
- Le passage à froid et le passage à chaud doivent donner des métriques
  identiques (seuls chargement et latence varient).
- Docker Desktop : `/dev/shm` par défaut (64 Mo) fait échouer la construction
  HNSW. Le harness lance le conteneur avec `--shm-size=1g` et
  `maintenance_work_mem=512MB`.
- Sur un hôte 8 Go, fermer Docker inutile, l'IDE lourd et les navigateurs
  avant le run 50k. Deux tentatives ont déjà été interrompues par saturation
  mémoire pendant le `COPY` ; ce n'est pas un bug du harness.

## 6. Décisions verrouillées par la mesure

Ne pas les changer sans nouvel ADR et nouveau benchmark.

| Sujet | Décision |
| --- | --- |
| Modèle d'embedding | `intfloat/multilingual-e5-small`, 384d, moyenne masquée, préfixes `query:` / `passage:`, L2 |
| Dimension pgvector | `vector(384)` — confirmée par la mesure, pas de changement |
| bge-m3 (1024d) | Rejeté : +0,023 MRR (< +0,05) et p95 13× (> 2×), 4,35 Go de cache |
| Index | HNSW `m=16`, `ef_construction=64`, `ef_search=100`, cosinus |
| Recherche filtrée | `hnsw.iterative_scan` si pgvector ≥ 0.8 (1.0.0 vérifié) |
| Cœur | Python 3.11 |
| Base | PostgreSQL 16 + pgvector, conteneur local sur `127.0.0.1` |
| MCP | SDK Python 2.3.0, stdio, deux outils seulement |

Le dataset (`benchmarks/dataset/*.jsonl`) est **gelé** : il sert de clé de
cache et de référence aux hashs du rapport. Ne pas l'éditer ; créer un
nouveau dataset versionné si un autre cas de test est nécessaire.

## 7. Prochaine étape : R3 — Importateur JSONL

R1 est livrée et vérifiée :

- `docker-compose.yml` (`pgvector/pgvector:pg16`, port
  `127.0.0.1:${UAM_DB_PORT}`, volume nommé, `shm_size: 1gb`, healthcheck) ;
- `db/migrations/001_initial_schema.sql` (4 tables, `vector(384)`, HNSW) ;
- `db/apply_migrations.sh` (migrations idempotentes) ;
- `db/smoke_test.sql`, `db/verify_persistence.sql`, `db/r1_smoke.sh`.

Pour rejouer la vérification : copier `.env.example` vers `.env`, définir
`POSTGRES_PASSWORD`, puis `bash db/r1_smoke.sh`.

R2 est livrée :

- module `src/uam/secrets.py`, sans dépendance runtime ;
- `tests/test_secrets.py`, un scénario par catégorie ;
- commande : `.venv/Scripts/python.exe -m pytest` (33 tests).

Le contrat est explicite : après `filter_secrets(...)`, seul
`FilterResult.require_text()` peut alimenter une écriture PostgreSQL ou un
embedding. Si `result.rejected` est vrai, `text` est `None` : l'événement est
exclu. Si `result.redacted` est vrai, le texte contient
`[REDACTED:type]`. Aucun log de rejet ne contient la valeur détectée.

R3 — importateur JSONL :

1. Découvrir les racines configurées par `UAM_PROJECT_ROOTS` (Windows
   `%USERPROFILE%\.claude\projects` et WSL2), avec déduplication par
   `session_id`.
2. Comparer `sha256` et reprendre à `lines_read` ; une transaction par
   fichier, avec `--dry-run` initial (ADR-5).
3. Parser chaque ligne JSON de façon tolérante ; une ligne invalide est
   journalisée et ignorée sans bloquer les autres fichiers.
4. Normaliser les événements, appeler le filtre **avant toute écriture**,
   dédupliquer par `event_hash`, puis regrouper par tour (ADR-6).
5. **ADR-3 : l'import ne crée aucun souvenir.** Il stocke uniquement les
   sessions et épisodes nettoyés.

Ensuite, respecter l'ordre de la roadmap : **R4 recherche/sauvegarde → R5
validation humaine → R6 MCP → R7 recette**. Le serveur MCP reste en dernier.

## 8. Règles non négociables (rappel)

1. **Secrets filtrés avant écriture et avant embedding.** Remplacement par
   `[REDACTED:type]` ; au-delà d'un seuil, l'événement est exclu ; les rejets
   sont journalisés sans la valeur.
2. **Une hypothèse n'est jamais un fait.** Tout souvenir naît en
   `HYPOTHESIS` ; seul un humain le passe en `VERIFIED` (`validated_by`,
   `verification_method`, date).
3. **L'import ne crée aucun souvenir** (ADR-3). Il stocke uniquement des
   sessions, événements et épisodes nettoyés.
4. **Validation humaine hors MCP.** `uam validate/reject/obsolete` en CLI,
   jamais exposé à l'agent.
5. **Tout reste local.** PostgreSQL et MCP sur `localhost` ; aucune connexion
   sortante à l'import, la recherche ou l'enregistrement.
6. **Aucune session brute dans le dépôt.** Seuls des agrégats, des données
   synthétiques ou du contenu nettoyé sont conservés.
7. **Racines multiples.** L'import doit accepter Windows et WSL2 via
   `UAM_PROJECT_ROOTS`, dédupliquer par `session_id` et tolérer les types de
   lignes inconnus (22 types observés).
8. **Pas de force-push** sur `main`. Commits explicites, fichiers ciblés.

## 9. Pièges connus

- **Python 3.12** : le venv peut être créé sans torch si
  `--system-site-packages` pointe vers un interpréteur sans PyTorch.
  Toujours vérifier l'import de torch avant de lancer le harness.
- **Docker `/dev/shm`** : échec `could not resize shared memory segment` si le
  conteneur n'a pas `--shm-size=1g`.
- **Mémoire de l'hôte** : sur 8 Go, le `COPY` de 50k vecteurs peut bloquer
  Docker. Utiliser 16 Go si possible ou réduire les applications ouvertes.
- **WSL2** : le disque `ext4.vhdx` ne se montait pas sur la machine de
  benchmark (`OSError`). L'importateur doit signaler une racine indisponible
  sans bloquer les autres ; l'import WSL2 reste à valider en R3.
- **Cache Hugging Face** : sans symlinks Windows, bge-m3 duplique ses poids
  (4,3 Go). `.cache/` est ignoré par git ; ne pas le commiter.
- **Fins de ligne** : `.gitattributes` force LF pour les JSONL, Python et
  Markdown. Ne pas renormaliser en CRLF : le hash du dataset changerait.
- **`fr-en` faible** : e5-small 0,476 R@1 sur une requête française vers un
  souvenir anglais. Le scénario T4 doit être vérifié en recette ; en cas
  d'échec, tester MiniLM (0,619) ou une recherche hybride, sans changer
  silencieusement l'ADR-2.
- **Rappel HNSW strict** : 0,60 est une borne inférieure à cause des 5 % de
  quasi-doublons. Le code tie-aware existe dans `run_vectorstore.py`, mais son
  run n'a pas abouti par manque de mémoire. À rejouer sur une machine plus
  grande, sans modifier le dataset.
- **Mot de passe de benchmark** : `uam_bench_local` est un mot de passe jetable
  du conteneur local, pas un secret de production. Les secrets réels ne vont
  jamais dans le dépôt.

## 10. Avant de committer et pousser

```bash
git status
git diff --cached --check
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m py_compile benchmarks/harness/*.py
bash db/r1_smoke.sh   # si Docker et .env sont disponibles
```

- Vérifier qu'aucun fichier `.cache/`, `.venv/`, `__pycache__/` ni session
  brute n'est ajouté.
- Ne pas modifier le dataset ni les résultats déjà publiés sans documenter
  pourquoi dans `BENCHMARK.md`.
- `git push` uniquement après revue ; pas de `--force`.

## 11. Références

- `specs/mission.md` : problème, périmètre, principes, T1–T12, glossaire.
- `specs/roadmap.md` : phases R0–R8 et critères de sortie.
- `specs/tech-stack.md` : stack, 7 ADR, versions mesurées, risques.
- `benchmarks/BENCHMARK.md` : méthode, résultats, limites, alignement du
  dossier (§6.2), commandes de reproduction.
- `benchmarks/README.md` : installation et exécution du harness.
- `UAM V1 — Dossier de conception technique.md` : conception détaillée, à
  corriger hors session selon §6.2 du rapport.

## 12. Définition de « prochaine session terminée »

Une session suivante est terminée lorsque :

1. le critère de sortie de la phase en cours est vérifié (pour R3 : T1, T2 et
   T9 passent, `--dry-run` n'écrit rien et l'import ne crée aucun souvenir) ;
2. `specs/roadmap.md` et, si nécessaire, `specs/tech-stack.md` reflètent l'état
   réel ;
3. les tests de fumée sont rejouables par une commande documentée ;
4. le commit est poussé sur `main`, sans secret ni contenu de session brut ;
5. les écarts éventuels par rapport à la constitution sont justifiés par un
   ADR validé avant le code.
