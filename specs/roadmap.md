# Roadmap — UAM V1

Chaque phase se ferme sur un critère vérifiable avant d'ouvrir la suivante.
L'ordre est non négociable : modèle de données, filtre de secrets et import
d'abord ; le serveur MCP vient en dernier, car la fiabilité de la mémoire
repose sur ces fondations.

## Vue d'ensemble

| Phase | Objectif | Livrable | Critère de sortie |
| --- | --- | --- | --- |
| R0 | Trancher les choix techniques par la mesure | `specs/`, `benchmarks/`, rapport `BENCHMARK.md` | Modèle d'embedding et dimension `vector(N)` fixés ; choix de stack documentés avec mesures |
| R1 | Socle de stockage | `docker-compose.yml` (PostgreSQL 16 + pgvector), migrations du schéma à 4 tables | Les 4 tables existent ; une recherche vectorielle de test répond ; redémarrage des conteneurs sans perte |
| R2 | Filtre de secrets | Module de filtrage + jeu de tests par catégorie | T3 (volet filtre) et T10 (volet API) passent sur les faux secrets |
| R3 | Importateur JSONL | Import idempotent, racines Windows + WSL2 configurables | T1, T2 et T9 passent ; aucun souvenir créé par l'import (ADR-3) |
| R4 | Recherche et sauvegarde | API `search_memory` / `save_memory`, embeddings locaux | T4, T5, T7 et T10 passent au niveau API |
| R5 | Validation humaine | CLI `uam pending`, `uam validate`, `uam reject`, `uam obsolete` | Transitions de statut traçables (`validated_by`, `verification_method`, date) |
| R6 | Serveur MCP | Serveur stdio exposant `search_memory` et `save_memory` | T6 passe depuis un client MCP de test ; aucun outil de validation exposé |
| R7 | Recette et intégration | Intégration Claude Code et passe d'acceptation complète | T1 à T12 passent ; relecture manuelle d'un échantillon importé |
| R8 | V2 | Graphify et Obsidian | Non planifié avant la clôture de la V1 |

## Phase R0 — Benchmark et décisions (clôturée)

**Livré** : constitution (`mission.md`, `tech-stack.md`, cette roadmap),
dataset synthétique FR/EN, harness de rappel et de fidélité pgvector, rapport
`benchmarks/BENCHMARK.md`.

**Sortie** : modèle d'embedding retenu, dimension `vector(N)` fixée, règles de
décision pré-engagées et limites documentées. Toute modification du dossier de
conception qui en découle est listée dans `BENCHMARK.md` et appliquée à part.

## Phase R1 — Socle de stockage (clôturée)

**Livré** : `docker-compose.yml` (`pgvector/pgvector:pg16`, port
`127.0.0.1:${UAM_DB_PORT}`, volume nommé, `shm_size: 1gb`, healthcheck),
migration idempotente `db/migrations/001_initial_schema.sql`, scripts
`db/apply_migrations.sh` et `db/r1_smoke.sh`.

1. `docker-compose.yml` avec l'image `pgvector/pgvector:pg16`, volume nommé,
   port publié sur `127.0.0.1` uniquement, healthcheck `pg_isready`.
2. Migration initiale : `memory_sources`, `memory_episodes`, `memories`,
   `memory_embeddings`, extension `vector`, index HNSW.
3. Test de fumée : insertion de deux vecteurs, recherche `<=>`.

**Sortie atteinte** : les 4 tables existent ; une recherche vectorielle répond
(plus proche voisin attendu, distance cosinus 0) ; les données survivent à un
redémarrage du conteneur (vérifié par `db/verify_persistence.sql`, rejoué deux
fois pour confirmer l'idempotence des migrations et des insertions).

## Phase R2 — Filtre de secrets (clôturée)

**Livré** : module `src/uam/secrets.py` (sans dépendance runtime), suite
`tests/test_secrets.py` (33 tests), projet Python 3.11 synchronisé avec `uv`
(`pyproject.toml`, `.python-version`, `uv.lock`).

1. Détecteurs : préfixes de clés (`sk-`, `ghp_`, `AKIA`, etc.), en-têtes
   `Authorization: Bearer`, `password=`, `pwd:`, `secret=`, URL JDBC et
   `postgres://` avec identifiants, blocs de clé privée, contenu de `.env` et
   `application.properties`, valeurs à forte entropie.
2. Remplacement par `[REDACTED:type]`, drapeau `redacted`, rejet au-delà d'un
   seuil de secrets. Le résultat refusé ne porte aucun texte ; les rejets sont
   journalisés avec type, session et ligne, jamais la valeur.
3. Tests : un faux secret par catégorie ; un secret qui passe est bloquant.

**Sortie atteinte** : le volet filtre de T3 et le volet API de T10 passent au
niveau du module. `FilterResult.require_text()` est le seul point de sortie
autorisé vers une écriture PostgreSQL ou un calcul d'embedding. Les tests
couvrent chaque catégorie, le seuil de rejet, l'absence de secret dans les
logs et l'idempotence du filtrage.

## Phase R3 — Importateur JSONL (clôturée)

**Livré** : `src/uam/config.py` (racines Windows/WSL2, chargement du `.env`,
paramètres PostgreSQL), `src/uam/store.py` (écriture limitée à
`memory_sources` et `memory_episodes`, une transaction par fichier), et
`src/uam/importer.py` (reprise par `sha256`/`lines_read`, parsing tolérant,
filtrage avant écriture, un épisode par tour, `--dry-run`). Tests
`tests/test_importer.py` et `tests/test_config.py` ; smoke PostgreSQL
`db/r3_smoke.sh`. L'ensemble de la suite compte 61 tests.

1. Découverte des racines configurées (`UAM_PROJECT_ROOTS`, `--root`, puis
   Windows `%USERPROFILE%\.claude\projects` et WSL2), avec déduplication par
   `session_id` et signalement des racines indisponibles.
2. Comparaison `sha256` et reprise à `lines_read` ; une transaction par
   fichier. Un fichier tronqué est refusé sans réécriture. Le dernier tour,
   encore ouvert à la fin du fichier, est rouvert et mis à jour quand le
   fichier grandit.
3. Parsing tolérant : une ligne JSON invalide est journalisée et ignorée sans
   bloquer les autres lignes ou fichiers. Les types de lignes inconnus, les
   messages méta et les chaînes latérales sont ignorés.
4. Normalisation en événements (texte utilisateur/assistant, appels et
   résultats d'outils, erreurs), filtrage des secrets avant toute écriture,
   puis regroupement en épisodes (un tour, ADR-6). Le résumé et `event_hash`
   sont déterministes ; les événements refusés par le filtre sont exclus.
5. **ADR-3 : l'import ne crée aucun souvenir.** Le store ne référence ni
   `memories` ni `memory_embeddings` ; le smoke vérifie `memories = 0`.

**Sortie atteinte** : T1, T2 et T9 passent au niveau importateur (lignes
invalides isolées, relance idempotente, croissance du fichier) ;
`--dry-run` ne modifie aucune ligne en base ; l'import ne crée aucun souvenir.
Le smoke s'exécute avec `bash db/r3_smoke.sh` sur une base temporaire et vérifie
les secrets masqués, la reprise et l'absence de souvenir. La commande
d'import est `uv run uam-import --dry-run` (ou
`uv run python -m uam.importer --dry-run`).

## Phase R4 — Recherche et sauvegarde (clôturée)

**Livré** : `src/uam/embeddings.py` (`intfloat/multilingual-e5-small`,
384d, moyenne masquée, L2, préfixes `query:`/`passage:`, imports paresseux de
torch/transformers), `src/uam/memory_store.py` (recherche HNSW filtrée,
sauvegarde transactionnelle et fusion d'un souvenir quasi identique),
`src/uam/memory.py` (`MemoryService.search_memory` / `save_memory`),
`tests/test_memory.py` (21 tests, 82 au total) et `db/r4_smoke.sh`. Le runtime
d'embedding est l'extra optionnel `embeddings` (`uv sync --extra embeddings`) ;
le smoke utilise `benchmarks/.venv` et le cache Hugging Face local hors ligne.

1. `search_memory` : `VERIFIED` par défaut, `include_hypotheses` explicite et
   étiqueté, filtres `memory_type`, `OBSOLETE` jamais renvoyé, `limit` 5 par
   défaut et 20 maximum.
2. `save_memory` : toujours `HYPOTHESIS`, filtrage des secrets, fusion d'un
   souvenir quasi identique, refus de créer un `VERIFIED`.
3. Embeddings calculés uniquement sur le contenu nettoyé ; nom du modèle stocké
   avec chaque vecteur.

**Sortie atteinte** : T4, T5, T7 et T10 passent au niveau API. Le smoke réel
vérifie avec le modèle e5-small hors ligne : le souvenir Hibernate/Oracle
`VARCHAR2` ressort dans les 3 premiers résultats parmi des souvenirs `VERIFIED`,
les hypothèses ne sortent que sur demande et sont étiquetées, un souvenir
`OBSOLETE` n'est jamais renvoyé, un doublon est fusionné, et un contenu à quatre
secrets est refusé sans fuite. Le risque `fr-en` de l'ADR-2 reste à contrôler
en recette (R7).

## Phase R5 — Validation humaine (clôturée)

**Livré** : `src/uam/validation.py` (`ValidationService`), `src/uam/cli.py`
(commande `uam` : `pending`, `validate`, `reject`, `obsolete`),
`tests/test_validation.py` et `tests/test_cli.py` (30 tests, 112 au total),
`db/r5_smoke.sh`. Les transitions sont strictes : `HYPOTHESIS` → `VERIFIED`,
`HYPOTHESIS` → `OBSOLETE` (rejet) et `VERIFIED` → `OBSOLETE`. Chaque transition
renseigne `validated_by`, `verification_method` et `validated_at` ; ces champs
décrivent la dernière décision humaine. Aucune commande de validation n'est
exposée par un serveur MCP.

1. `uam pending` : liste des hypothèses avec source et confiance.
2. `uam validate <id> [--method ...]` : `HYPOTHESIS` → `VERIFIED`, renseigne
   `validated_by`, `verification_method`, `validated_at`.
3. `uam reject <id>` et `uam obsolete <id>` : transitions documentées.
4. Aucune de ces actions n'est exposée via MCP ni accessible à l'agent.

**Sortie atteinte** : chaque transition est auditée et testée ; une transition
depuis un statut inattendu, un identifiant inconnu ou invalide est refusé avec
un code de sortie non nul. L'identité du validateur vient de `--by`, de
`UAM_VALIDATED_BY` ou du compte OS. Claude Code ne peut pas s'auto-valider
(ADR-4) ; T6 est vérifié en R6 via le serveur MCP.

## Phase R6 — Serveur MCP (clôturée)

**Livré** : `src/uam/mcp_server.py` (commande `uam-mcp`, SDK `mcp` 2.3.0,
serveur bas niveau stdio), `tests/test_mcp_server.py` et
`tests/mcp_fake_server.py` (25 tests, 137 au total), `db/r6_smoke.sh` et son
client MCP de test `db/r6_client.py`. `mcp` devient une dépendance du projet.

1. Serveur stdio, logs sur `stderr` uniquement. Pendant la session,
   `sys.stdout` est redirigé vers `stderr` : un `print()` égaré n'atteint pas
   le canal JSON-RPC (le SDK ne détourne que le descripteur 1, et un tampon
   Python non vidé y aurait écrit à la sortie).
2. Deux outils seulement, `search_memory` et `save_memory`, avec des schémas
   JSON stricts (`additionalProperties: false`). `save_memory` n'a pas de
   paramètre `status` : l'agent ne peut pas s'auto-valider (ADR-4). Les
   erreurs d'arguments ne recopient jamais la valeur reçue.
3. Résultats en JSON (texte et `structuredContent`) ; une hypothèse porte
   `verified: false` et un libellé explicite, et la réponse ajoute un
   avertissement. `save_memory` rappelle la commande `uam validate`.
4. La connexion PostgreSQL s'ouvre au premier appel d'outil et se rouvre après
   une erreur : `tools/list` répond même base arrêtée, et un redémarrage du
   conteneur ne fige pas le serveur. Le modèle e5-small est préchargé en
   arrière-plan au démarrage (`UAM_MCP_WARMUP=0` pour le désactiver) ;
   `HF_HUB_OFFLINE=1` est posé par défaut.

**Sortie atteinte** : T6 passe depuis un client MCP de test sur la vraie
chaîne (`bash db/r6_smoke.sh`) : `save_memory` crée une `HYPOTHESIS` invisible
par défaut, `uam validate` la passe en `VERIFIED` hors MCP, puis
`search_memory` la renvoie en tête parmi des distracteurs ; T7 et T10 sont
rejoués via MCP. Le test stdio vérifie `initialize`, `tools/list` et les appels
d'outils, et que chaque ligne de `stdout` est du JSON-RPC.

## Phase R7 — Recette et intégration Claude Code (en cours)

**Livré** : rapport `specs/recette.md`, serveur déclaré dans Claude Code au
niveau utilisateur (`uv run --offline --frozen --extra embeddings uam-mcp`),
88 vraies sessions importées (685 épisodes), 166 tests, smokes R1 à R6
rejoués. Défauts trouvés et corrigés : chemins UNC WSL2, caractère NUL qui
faisait échouer des sessions entières, faux positifs massifs et deux fuites du
filtre de secrets, smoke R1 qui écrivait dans la vraie base, première
recherche en erreur après un redémarrage de PostgreSQL.

1. Intégration dans Claude Code (scope projet ou utilisateur, secrets en
   variables d'environnement). ✅
2. Passe complète T1 à T12, y compris hors connexion (T12) et localhost
   uniquement (T8). ✅ sauf T4 sur cas réels et T12 réseau coupé.
3. Relecture manuelle d'un échantillon importé ; vérification que les secrets
   masqués le sont correctement. ✅ (WSL2 réinstallé, import WSL2 vérifié
   sur une session synthétique)

**Sortie** : T1 à T12 passent ; la V1 est acceptée. Reste T4 sur des
souvenirs réels (risque `fr-en`), à mesurer quand la base en contiendra
(voir `recette.md` §4).

## Phase R8 — V2 (hors périmètre actuel)

Graphify et Obsidian, puis, en V3 seulement, autres agents et réplication VPS
après validation de ce qui peut quitter le poste.
