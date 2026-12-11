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
  `uv`.
- **R3 est clôturée** : l'importateur JSONL (`src/uam/config.py`,
  `src/uam/store.py`, `src/uam/importer.py`) reprend par `sha256`/`lines_read`,
  filtre avant écriture, accepte plusieurs racines Windows/WSL2, refuse un
  fichier tronqué et ne crée aucun souvenir (ADR-3). `db/r3_smoke.sh` vérifie
  la base réelle.
- **R4 est clôturée** : `src/uam/embeddings.py` (e5-small local 384d, imports
  paresseux), `src/uam/memory_store.py` (recherche HNSW filtrée, sauvegarde
  transactionnelle, fusion) et `src/uam/memory.py` (`search_memory`,
  `save_memory`). `db/r4_smoke.sh` vérifie le modèle réel hors ligne.
- **R5 est clôturée** : `src/uam/validation.py` et `src/uam/cli.py` exposent
  `uam pending`, `uam validate`, `uam reject`, `uam obsolete` avec transitions
  strictes et audit (`validated_by`, `verification_method`, `validated_at`).
  `db/r5_smoke.sh` vérifie les transitions réelles.
- **R6 est clôturée** : `src/uam/mcp_server.py` (commande `uam-mcp`) expose
  `search_memory` et `save_memory` en stdio, avec des schémas stricts. Les 137
  tests passent et `db/r6_smoke.sh` vérifie T6 sur la vraie chaîne. La
  prochaine étape est **R7 — Recette et intégration Claude Code**.
- **R7 est en cours** : voir `specs/recette.md`. Serveur déclaré dans Claude
  Code (scope utilisateur), 88 sessions réelles importées, 176 tests. Restent
  T4 sur souvenirs réels ; T6 est vérifié depuis Claude Code.
  Test de bout en bout sur le projet Documentation (`recette.md` §4) : une
  fuite (secrets après échappement JSON) et la provenance MCP corrigées ;
  le serveur prend `CLAUDE_CODE_SESSION_ID` comme `source_session_id`.
  Constats ouverts : pas de seuil de pertinence, ADR-4 contournable par
  Bash (`uv run uam validate`), qualité des souvenirs proposés.
  WSL2 a été réinstallé ; l'import WSL2 est vérifié sur une session
  synthétique.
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
| Embeddings | `torch` + `transformers` via `uv sync --extra embeddings`, ou `benchmarks/.venv` ; modèle e5-small (~470 Mo de cache) |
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

## 7. R6 livrée, prochaine étape : R7 — Recette et intégration

R1 à R3 restent les fondations vérifiées :

- `docker-compose.yml` (pgvector/pgvector:pg16, port
  `127.0.0.1:${UAM_DB_PORT}`, volume nommé, `shm_size: 1gb`, healthcheck) ;
- `db/migrations/001_initial_schema.sql` (4 tables, `vector(384)`, HNSW) ;
- `db/apply_migrations.sh`, `db/smoke_test.sql`, `db/verify_persistence.sql`,
  `db/r1_smoke.sh`, `db/r3_smoke.sh` ;
- filtre de secrets `src/uam/secrets.py` et ses 33 tests ;
- importateur `src/uam/config.py`, `src/uam/store.py`, `src/uam/importer.py`
  (reprise, racines multiples, filtrage, aucun souvenir créé).

R4 est livrée :

- `src/uam/embeddings.py` : `intfloat/multilingual-e5-small`, 384d, moyenne
  masquée, L2, préfixes `query:`/`passage:`. torch/transformers sont importés
  paresseusement ; l'extra `embeddings` les installe.
- `src/uam/memory_store.py` : recherche cosinus HNSW filtrée (statut, type),
  `hnsw.iterative_scan` si pgvector ≥ 0.8, sauvegarde transactionnelle,
  fusion d'un souvenir quasi identique (distance ≤ 0,02, même type, jamais
  `OBSOLETE`).
- `src/uam/memory.py` : `MemoryService.search_memory` (`VERIFIED` par défaut,
  `include_hypotheses` explicite et étiqueté, `OBSOLETE` jamais renvoyé,
  `limit` 5/20) et `save_memory` (`HYPOTHESIS` uniquement, filtrage avant
  embedding, refus d'un statut `VERIFIED`).
- `src/uam/memory_store.py` expose aussi `list_pending` et `transition` ;
  `MemoryRecord` porte les champs d'audit `validated_by`,
  `verification_method`, `validated_at`.
- `db/r4_smoke.sh` : base temporaire, vrai modèle e5-small hors ligne,
  T4 dans les 3 premiers résultats, hypothèses étiquetées, `OBSOLETE` exclu,
  fusion, refus de quatre secrets, embeddings alignés sur les souvenirs.

R5 est livrée :

- `src/uam/validation.py` : transitions strictes `HYPOTHESIS` → `VERIFIED`,
  `HYPOTHESIS` → `OBSOLETE` (rejet) et `VERIFIED` → `OBSOLETE`. Chaque
  transition renseigne `validated_by`, `verification_method`, `validated_at` ;
  ces champs décrivent la dernière décision humaine et sont écrasés lorsqu'un
  souvenir vérifié devient obsolète.
- `src/uam/cli.py` : commande `uam` avec `pending`, `validate <id>
  [--method ...]`, `reject <id>`, `obsolete <id>` ; sortie texte ou `--json` ;
  identité par `--by`, `UAM_VALIDATED_BY` ou compte OS ; codes de sortie 1
  (transition invalide, identifiant inconnu) et 2 (configuration/connexion).
- `tests/test_validation.py`, `tests/test_cli.py` : 30 tests ajoutés, 112 au
  total.
- `db/r5_smoke.sh` : base temporaire, `pending`, validation, rejet,
  obsolescence, refus des transitions invalides et audit SQL.

R6 est livrée :

- `src/uam/mcp_server.py` : serveur bas niveau du SDK `mcp` 2.3.0 en stdio,
  commande `uam-mcp` (ou `python -m uam.mcp_server`). Deux outils seulement,
  schémas JSON stricts validés avant `MemoryService`. La base s'ouvre au
  premier appel et se rouvre après une erreur ; le modèle est préchargé en
  arrière-plan.
- `tests/test_mcp_server.py` (client en processus et vrai processus stdio
  piloté par `tests/mcp_fake_server.py`) : 25 tests ajoutés, 137 au total.
- `db/r6_smoke.sh` + `db/r6_client.py` : client MCP de test (`initialize`,
  `tools/list`, appels), base temporaire, vrai modèle hors ligne, T6, T7, T10.

Vérifier avant de continuer :

```bash
uv sync
uv run pytest
uv run uam pending                 # lecture seule
bash db/r3_smoke.sh                # Docker doit être démarré
bash db/r4_smoke.sh                # benchmarks/.venv et cache HF requis
bash db/r5_smoke.sh                # CLI de validation sur base temporaire
bash db/r6_smoke.sh                # serveur MCP réel, environ 3 minutes
```

Comportements à respecter pour R4 :

- `save_memory` ne calcule l'embedding que sur le contenu déjà filtré ; un
  contenu refusé par le filtre ne produit ni souvenir ni vecteur ;
- une hypothèse n'est jamais renvoyée par défaut ; `include_hypotheses` la
  renvoie avec son statut, ce qui l'étiquette ;
- un `OBSOLETE` n'est jamais renvoyé, même avec `include_hypotheses` ;
- la fusion ne traverse ni les types, ni un souvenir `OBSOLETE` ; un souvenir
  `VERIFIED` existant peut absorber un doublon sans être rétrogradé ;
- le nom du modèle est stocké avec chaque vecteur ; aucun mélange de modèles
  ou de dimensions.

Comportements à respecter pour R5 :

- `validate` n'accepte que `HYPOTHESIS` ; `reject` n'accepte que `HYPOTHESIS` ;
  `obsolete` n'accepte que `VERIFIED` ; tout autre état est refusé ;
- les transitions sont atomiques (`SELECT ... FOR UPDATE` puis `UPDATE`) et
  datées par PostgreSQL ; un statut `VERIFIED` a toujours les trois champs
  d'audit ;
- `validate` exige une méthode non vide (`--method`, défaut
  `manual-review`) ; `reject` enregistre `rejected`, `obsolete` enregistre
  `obsolete` ;
- aucune de ces commandes n'est exposée par MCP ni appelable par l'agent.

Le risque `fr-en` de l'ADR-2 (e5-small R@1 0,476) reste à contrôler sur des
sessions réelles en R7. Le smoke R4 vérifie T4 au niveau API sur des données
synthétiques, avec le français et l'anglais mêlés mais sans conclure sur ce
risque. L'import effectif de sessions WSL2 reste aussi à valider en R7.

Comportements à respecter pour R6 :

- `stdout` ne porte que du JSON-RPC : logs sur `stderr`, et `sys.stdout`
  redirigé vers `stderr` pendant la session. Ne jamais écrire sur le vrai
  `stdout` depuis le serveur ;
- les schémas restent stricts (`additionalProperties: false`) ; `save_memory`
  n'accepte pas de `status`, et aucun outil `validate/reject/obsolete` ne doit
  être ajouté (ADR-4) ;
- les messages d'erreur ne recopient pas les valeurs reçues (un secret refusé
  ne revient pas au client) ;
- le SDK arrête la session dès la fin de `stdin` et abandonne les requêtes en
  cours : un client de test doit garder `stdin` ouvert jusqu'aux réponses ;
- le serveur a besoin de torch et transformers : `uv sync --extra embeddings`,
  ou l'interpréteur de `benchmarks/.venv` avec `PYTHONPATH=src`. Le cache
  Hugging Face doit contenir e5-small (`HF_HOME`), car `HF_HUB_OFFLINE=1` est
  posé par défaut.

R7 — recette et intégration Claude Code (en cours, `specs/recette.md`) :

- Le serveur est déclaré au niveau utilisateur : `claude mcp add --scope user
  uam -e HF_HOME=<dépôt>/benchmarks/.cache/hf -- uv run --directory <dépôt>
  --offline --frozen --extra embeddings uam-mcp`. Le nom doit précéder `-e`
  (option variadique).
- Les smokes travaillent tous sur une base temporaire, R1 compris ; aucun ne
  doit écrire dans la vraie base `uam`.
- Toute évolution du filtre se mesure sur les vraies sessions par la *forme*
  des jetons (longueur, classes de caractères), jamais en affichant les
  valeurs ; chaque règle a des tests dans les deux sens (encore masqué / plus
  masqué).
- Un `--dry-run` ne détecte pas les erreurs d'écriture PostgreSQL (NUL par
  exemple) : la recette se fait sur un vrai import.
- Reste : T4 sur souvenirs réels (risque `fr-en`).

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
  benchmark (`OSError`). L'importateur signale une racine indisponible sans
  bloquer les autres ; l'import d'une session WSL réelle reste à valider en
  recette (R7). Si le nom d'utilisateur WSL diffère du nom Windows, définir
  `UAM_PROJECT_ROOTS` explicitement.
- **Import append-only** : `sha256` couvre le fichier entier, y compris une
  éventuelle ligne finale sans `\n` (différée). Un fichier qui rétrécit est
  refusé ; une réécriture sans nouvelle ligne complète est ignorée. Ne pas
  éditer ni tronquer un JSONL déjà importé : la reprise ne sait pas réécrire
  l'historique.
- **`uv run uam-import`** : le projet est installé en editable par `uv sync`
  (backend Hatchling) ; pas besoin de `PYTHONPATH=src`. La commande
  `uam-import --dry-run` lit l'état PostgreSQL et ne peut pas travailler sans
  `.env` ni conteneur `db`.
- **Embeddings optionnels** : `uv sync` n'installe ni torch ni transformers ;
  les tests unitaires utilisent un faux embedder. Pour le vrai modèle,
  `uv sync --extra embeddings` (ou `benchmarks/.venv`). Le smoke R4 choisit
  `benchmarks/.venv` par défaut ; `UAM_EMBED_PYTHON` permet d'indiquer un autre
  interpréteur qui possède torch, transformers et psycopg.
- **Modèle e5-small hors ligne** : le smoke R4 fixe `HF_HOME` sur
  `benchmarks/.cache/hf` et `HF_HUB_OFFLINE=1`. Le premier téléchargement
  demande le réseau (~470 Mo) ; ensuite la recherche et l'enregistrement
  n'ouvrent aucune connexion sortante (T12).
- **Fusion de souvenirs** : seuil de distance cosinus 0,02, même `memory_type`,
  jamais vers un `OBSOLETE`. Ne pas relever ce seuil sans mesurer les faux
  positifs : la fusion renvoie le contenu existant et n'ajoute pas le nouveau.
- **Recherche HNSW filtrée** : `hnsw.iterative_scan` n'est activé que si
  pgvector ≥ 0.8 (1.0.0 vérifié). Sur une version antérieure, le rappel d'une
  recherche filtrée peut être moindre ; ne pas retirer les filtres SQL.
- **Nom du modèle dans les vecteurs** : chaque ligne de `memory_embeddings`
  porte le modèle. Changer de modèle exige une migration explicite ; ne jamais
  mélanger deux modèles ou deux dimensions dans la même colonne.
- **Identité de validation** : `uam validate/reject/obsolete` exigent un
  humain. L'identité vient de `--by`, puis `UAM_VALIDATED_BY`, puis du compte
  OS. Sans identité, la commande échoue (code 1) au lieu d'écrire un acteur
  fictif.
- **Transitions strictes** : `validate` et `reject` n'acceptent qu'un
  `HYPOTHESIS` ; `obsolete` n'accepte qu'un `VERIFIED`. Un souvenir rejeté ou
  obsolète n'est jamais réactivé : proposer à nouveau le contenu crée une
  nouvelle hypothèse.
- **Audit de la dernière décision** : `validated_by`, `verification_method` et
  `validated_at` décrivent la transition la plus récente. Passer un `VERIFIED`
  en `OBSOLETE` écrase donc les champs de validation d'origine ; le schéma à
  quatre tables ne conserve pas l'historique complet des transitions.
- **`uam pending`** : lecture seule, triée par création ; l'option `--json`
  sert aux scripts. Aucune commande de validation n'est exposée par MCP.
- **`UAM_DATABASE_URL`** : si cette variable est dans `.env`, elle prend le
  pas sur `POSTGRES_DB`. Le smoke la vide explicitement pour utiliser une base
  temporaire ; ne pas la définir par accident vers une base de production.
- **Base temporaire des smokes** : `db/r3_smoke.sh` et `db/r4_smoke.sh`
  créent `uam_r3_smoke_<pid>` ou `uam_r4_smoke_<pid>`, appliquent la migration,
  puis la suppriment via `trap`. Ne pas interrompre brutalement sans vérifier
  les bases restantes.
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
uv sync
uv run pytest
uv run python -m py_compile benchmarks/harness/*.py
bash db/r1_smoke.sh   # si Docker et .env sont disponibles
bash db/r3_smoke.sh   # idem ; base temporaire supprimée à la fin
bash db/r4_smoke.sh   # idem ; utilise benchmarks/.venv et le cache HF
bash db/r5_smoke.sh   # idem ; CLI de validation sur base temporaire
uv run uam pending    # lecture seule sur la base configurée
uv run uam-import --dry-run   # lecture seule sur les racines par défaut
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

1. le critère de sortie de la phase en cours est vérifié (pour R7 : T1 à T12
   passent depuis Claude Code, y compris hors connexion et en localhost
   uniquement ; T4 et l'import WSL2 sont confirmés sur des sessions réelles ;
   un échantillon importé est relu à la main) ;
2. `specs/roadmap.md` et, si nécessaire, `specs/tech-stack.md` reflètent l'état
   réel ;
3. les tests de fumée sont rejouables par une commande documentée ;
4. le commit est poussé sur `main`, sans secret ni contenu de session brut ;
5. les écarts éventuels par rapport à la constitution sont justifiés par un
   ADR validé avant le code.
