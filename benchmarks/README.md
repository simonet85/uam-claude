# Benchmarks UAM V1

Ce répertoire contient le benchmark qui fixe les choix de la constitution :
modèle d'embedding et dimension `vector(N)`, et fidélité de l'index pgvector.

## Données

- `dataset/episodes.jsonl` : 120 épisodes techniques synthétiques (FR/EN), en
  huit clusters (Hibernate/Oracle, Spring datasource, Docker/WSL2, pgvector,
  MCP, TypeScript, Git Bash, Python) avec des négatifs difficiles.
- `dataset/queries.jsonl` : 60 requêtes avec pertinence graduée (2 = correctif
  exact, 1 = bon thème mais mauvaise cause racine), réparties en trois strates :
  `en-en`, `fr-fr`, `fr-en` (requête française vers épisode anglais).
- Les données sont entièrement synthétiques et versionnées. Le script
  `harness/inspect_local_sessions.py` inspecte les sessions Claude Code
  locales en lecture seule et n'écrit que des **statistiques agrégées**
  (aucun contenu n'est copié dans le dépôt).

## Installation

```bash
uv venv --system-site-packages .venv
uv pip install --python .venv/Scripts/python.exe scikit-learn psutil "psycopg[binary]" sentencepiece mcp
```

`--system-site-packages` réutilise le `torch` et le `transformers` déjà
installés. Les modèles Hugging Face sont mis en cache dans
`benchmarks/.cache/hf` (ignoré par git, réutilisable avec `HF_HUB_OFFLINE=1`).

## Exécution

```bash
cd benchmarks

# Environnement et hashes du dataset
.venv/Scripts/python.exe harness/env.py

# Rappel des modèles d'embedding (e5-small + MiniLM, ~1 Go de modèles)
.venv/Scripts/python.exe harness/run_retrieval.py
# Optionnel, 2,3 Go de poids (4,3 Go de cache sans symlinks Windows) :
.venv/Scripts/python.exe harness/run_retrieval.py --models bge-m3 --out results/retrieval_bge_m3.json

# Index pgvector (Docker Desktop démarré automatiquement ; shm=1g requis)
.venv/Scripts/python.exe harness/run_vectorstore.py --npz .cache/embeddings/e5-small-512-564dd3896f80-ce078c521e12.npz --count 50000

# Statistiques agrégées des sessions locales, sans contenu
.venv/Scripts/python.exe harness/inspect_local_sessions.py --include-wsl
```

Les résultats sont écrits dans `results/` et la synthèse dans
`BENCHMARK.md`.

## Reproductibilité

- Le hash des fichiers du dataset est calculé avant tout run et stocké dans
  `results/retrieval.json` et `results/env.json`.
- Les embeddings sont mis en cache par modèle, longueur maximale et hash du
  dataset ; un second run produit les mêmes métriques.
- La latence est mesurée en batch 1 après cinq encodages de chauffe, avec un
  nombre de threads fixé (`--threads`, défaut 4).
- Règle de décision fixée avant les mesures : le modèle 1024d n'est retenu que
  si le gain de MRR@10 est au moins 0,05 avec un p95 inférieur ou égal à deux
  fois celui du modèle 384d.
