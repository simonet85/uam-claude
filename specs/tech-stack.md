# Stack technique — UAM V1

Statut : accepté le 8 décembre 2026. Les mesures citées sont reproductibles
depuis `benchmarks/` et détaillées dans `benchmarks/BENCHMARK.md`. Toute
modification de ce document passe par un ADR validé avant le code.

## 1. Contraintes structurantes

- Tout reste sur le poste : aucune connexion sortante à l'import, à la
  recherche ou à l'enregistrement ; PostgreSQL et le serveur MCP n'écoutent
  que sur `localhost`.
- Les sessions Claude Code peuvent être produites sous Windows et sous WSL2 :
  l'import doit accepter plusieurs racines, pas un chemin figé.
- Le filtre de secrets s'exécute avant toute écriture et avant tout calcul
  d'embedding.
- Un souvenir naît en `HYPOTHESIS` ; seul un humain le passe en `VERIFIED`.
- L'utilisateur cible est un développeur solo ; le système doit fonctionner
  hors connexion, avec un modèle local déjà téléchargé.
- Le corpus V1 est petit (milliers d'épisodes, pas de milliards) : la priorité
  est la justesse et la traçabilité, pas le débit massif.

## 2. Décisions d'architecture (ADR)

| ADR | Décision | Statut |
| --- | --- | --- |
| ADR-1 | Cœur applicatif en Python 3.11 | Accepté, mesuré |
| ADR-2 | Embedding local `intfloat/multilingual-e5-small`, 384 dimensions | Accepté, mesuré |
| ADR-3 | L'import ne crée aucun souvenir ; il ne stocke que des épisodes nettoyés | Accepté |
| ADR-4 | La validation (`validate`, `reject`, `obsolete`) est humaine et hors MCP | Accepté |
| ADR-5 | Import progressif et idempotent, avec `--dry-run` initial | Accepté |
| ADR-6 | Un épisode = un tour (message utilisateur → message utilisateur suivant) | Accepté |
| ADR-7 | Seul le contenu nettoyé est stocké et embeddé | Accepté |
| ADR-8 | Ouverture aux autres agents, mêmes droits que Claude Code, provenance par agent | Accepté (2026-12-19) |

### ADR-1 — Cœur Python

**Décision.** Le cœur (import, filtre, embeddings, recherche, CLI, serveur
MCP) est écrit en Python 3.11, avec `uv` pour l'environnement.

**Contexte mesuré.** Python 3.11.0 et `uv` 0.11.16 étaient déjà fonctionnels
sur la machine cible ; PyTorch 2.13.0+cpu et Transformers 5.15.1 étaient
installés et ont servi au benchmark. Le SDK MCP Python (`mcp` 2.3.0)
s'installe à froid en 22,8 s. Côté TypeScript, le SDK
`@modelcontextprotocol/sdk` 1.32.2 ne pèse que 4,49 Mo décompressés, mais il
n'apporte pas l'écosystème d'embeddings locaux. Côté Java, Java 17.0.12 et
Maven 3.9.12 sont présents, mais aucun équivalent local d'embeddings n'était
disponible sans ajouter un prototype Quarkus complet, hors périmètre.

**Conséquences.** Un seul langage pour l'import, le filtrage, les embeddings
et le serveur MCP ; les dépendances lourdes (torch, transformers) restent
confinées à la machine. Le serveur MCP est un processus Python stdio, lancé
par Claude Code.

### ADR-2 — Modèle d'embedding et dimension

**Décision.** `intfloat/multilingual-e5-small`, 384 dimensions, moyenne
masquée, normalisation L2, préfixes `query: ` / `passage: `. La colonne
pgvector est `vector(384)`.

**Protocole.** 120 épisodes et 60 requêtes synthétiques FR/EN, trois strates
(`en-en` 20, `fr-fr` 19, `fr-en` 21), 512 tokens maximum, 4 threads, latence
batch 1 après chauffe, intervalles de confiance à 95 % par bootstrap sur les
requêtes. Détail complet dans `benchmarks/BENCHMARK.md` §1 et §3.

**Résultats (cache chaud).**

| Modèle | Dim | R@1 | MRR@10 | nDCG@10 | p95 (ms) | Disque |
| --- | --- | --- | --- | --- | --- | --- |
| `e5-small` | 384 | 0,733 | 0,793 | 0,775 | 100,7 | 470 Mo |
| `minilm` | 384 | 0,633 | 0,721 | 0,730 | 49,1 | 458 Mo |
| `bge-m3` | 1024 | 0,733 | 0,816 | 0,826 | 1 340,5 | 4,35 Go |
| TF-IDF | — | 0,650 | 0,723 | 0,720 | — | — |

**Règle pré-engagée.** Adopter 1024 dimensions uniquement si bge-m3 apporte
au moins +0,05 de MRR@10 **et** un p95 au plus égal à 2× celui du modèle 384d.
bge-m3 apporte +0,023 de MRR et un p95 de 13× : la règle le rejette. Les deux
modèles 384d restent donc candidats.

**Choix e5-small.** Meilleur R@1 et meilleur MRR parmi les 384d, meilleur
`en-en` et meilleur `fr-fr` ; 100,7 ms de p95 en batch 1 sur 4 threads est
compatible avec un appel MCP. Un bootstrap apparié ne départage toutefois pas
e5-small et MiniLM au seuil 95 % sur 60 requêtes (IC du gain en MRR :
[−0,019 ; +0,160]) : le choix repose sur les estimations ponctuelles et sur
deux strates sur trois.

**Limite connue.** e5-small est faible en `fr-en` (R@1 0,476, contre 0,619
pour MiniLM et 0,667 pour bge-m3). C'est la strate qui reproduit la requête
française sur un souvenir anglais. Le risque est suivi en recette (T4) ; si
la recette échoue, la parade est un second essai avec MiniLM ou une recherche
hybride lexicale, pas un changement silencieux de modèle.

**Ré-embedding.** Le nom du modèle est stocké avec chaque vecteur. Un
changement de modèle ou de version impose une migration explicite qui
recalcule épisodes et souvenirs dans une nouvelle colonne ou table, vérifie la
dimension, puis bascule ; aucun mélange de dimensions ou de modèles n'est
autorisé dans la même colonne.

### ADR-3 — L'import ne crée aucun souvenir

**Décision.** L'importeur stocke uniquement des sessions, des événements et
des épisodes nettoyés. Il ne crée jamais de ligne dans `memories`.

**Raison.** Un souvenir est une affirmation durable ; l'import ne peut pas
décider seul de sa valeur. Les souvenirs naissent exclusivement par
`save_memory` (donc en `HYPOTHESIS`) ou par la CLI humaine. Cela empêche un
import massif de transformer un historique bruité en fausse connaissance.

**Conséquence.** La phase R3 se termine sans aucun souvenir créé ; la
recherche sémantique sur les souvenirs n'est possible qu'après R4/R5.

### ADR-4 — Validation humaine hors MCP

**Décision.** `validate`, `reject` et `obsolete` sont des commandes CLI. Aucun
outil MCP ne les expose, et l'agent ne peut pas s'auto-valider.

**Conséquence.** Un souvenir `VERIFIED` porte toujours `validated_by`,
`verification_method` et `validated_at`. Le serveur MCP ne peut que proposer
des hypothèses et lire ce qui a été validé.

### ADR-5 — Import progressif et idempotent

**Décision.** L'import accepte `UAM_PROJECT_ROOTS` (une ou plusieurs racines),
compare le `sha256` du fichier et reprend à `lines_read`, avec une transaction
par fichier. Un premier passage en `--dry-run` n'écrit rien.

**Conséquence.** Relancer l'import ne duplique rien ; un fichier qui grandit
n'ajoute que ses nouvelles lignes ; une ligne invalide est journalisée et
ignorée sans bloquer le fichier.

### ADR-6 — Granularité de l'épisode

**Décision.** Un épisode est un tour : le message utilisateur, puis la réponse
et les appels d'outils jusqu'au message utilisateur suivant. Les numéros de
lignes JSONL sont conservés pour la traçabilité.

**Conséquence.** L'unité de recherche et d'embedding correspond à une
expérience réutilisable, pas à un fichier entier ni à un message isolé.

### ADR-7 — Seul le contenu nettoyé est stocké

**Décision.** Le filtre de secrets s'exécute en mémoire avant toute écriture
et avant tout embedding. Un secret détecté devient `[REDACTED:type]` ; au-delà
d'un seuil, l'événement est exclu ; les rejets sont journalisés sans la valeur.

**Conséquence.** Ni la base, ni les vecteurs, ni les réponses MCP ne peuvent
contenir un secret détecté. Les embeddings sont calculés sur le texte déjà
nettoyé.

### ADR-8 — Ouverture aux autres agents (acceptée, 2026-12-19)

**Contexte.** Le harnais `apparchidoc-harness` branche uam sur Gemini CLI et
Qoder en plus de Claude Code, et doit pouvoir en ajouter d'autres (Codex,
Grok). La mission classait « autres agents » en V3, « uniquement après revue
de ce qui peut quitter le poste ». Tout souvenir renvoyé par `search_memory`
part vers le fournisseur de l'agent, comme il part déjà vers Anthropic avec
Claude Code.

**Revue.** Faite par l'utilisateur le 2026-12-19. Une proposition plus
restrictive (lecture seule des souvenirs `VERIFIED` pour les autres agents)
a été écartée : décision de leur donner **les mêmes droits que Claude Code**.

**Décision.**
1. Tout agent client a les deux mêmes outils : `search_memory` (avec
   `include_hypotheses`) et `save_memory`, qui n'enregistre que des
   `HYPOTHESIS`. Le filtre de secrets (ADR-7) s'applique à tous.
2. `validate`, `reject` et `obsolete` restent hors MCP, réservés à l'humain
   (ADR-4), quel que soit l'agent.
3. `UAM_AGENT=<nom>` (minuscules, chiffres, `_`, `-`, 32 caractères au plus ;
   sinon ignoré) nomme l'agent client. Il est journalisé, et sert de préfixe
   à la provenance (`<agent>:<session déclarée>`, `<agent>:unknown` à défaut)
   quand `CLAUDE_CODE_SESSION_ID` est absent. Le préfixe vient du lanceur du
   serveur, pas du modèle.
4. Avec `CLAUDE_CODE_SESSION_ID`, la provenance reste l'identifiant de session
   brut, pour garder le lien avec le JSONL importé.
   Si `UAM_AGENT` nomme un autre agent que `claude`, cette variable est
   ignorée : elle a été héritée d'une session Claude parente (constaté au
   test du 2026-12-19 : un souvenir de Qoder classé sous la session Claude).
5. L'import des sessions des autres agents (`uam-import`) reste en V3.

**Conséquence.** La V3 est ouverte pour les agents clients (lecture et
proposition d'hypothèses) ; la réplication VPS et l'import multi-agents
restent en V3. Sans `UAM_AGENT`, le comportement V1 est inchangé.

## 3. Vue d'ensemble

```text
~/.claude/projects (Windows, WSL2)
        │  JSONL
        ▼
  Importateur tolérant ──► filtre de secrets ──► événements normalisés
        │                                              │
        │                                   regroupement par tour
        ▼                                              ▼
  mémoire_sources / memory_episodes  ◄────────  épisodes nettoyés
        │
        │  (aucun souvenir créé ici, ADR-3)
        ▼
  embeddings e5-small (384d) ──► memory_embeddings (HNSW)
                                      ▲
  save_memory (MCP) ──► memories HYPOTHESIS ──┘
                                      │
  uam validate/reject/obsolete (CLI) ─┘
                                      │
  search_memory (MCP) ◄── VERIFIED par défaut
```

## 4. Composants et versions

Mesures du 8 décembre 2026, machine Windows 10, Docker Desktop actif, CPU
uniquement.

| Composant | Version / choix | Rôle |
| --- | --- | --- |
| Python | 3.11.0, `uv` 0.11.16 | Cœur, CLI, serveur MCP |
| PyTorch | 2.13.0+cpu | Inférence locale |
| Transformers | 5.15.1 | Chargement du modèle |
| NumPy | 2.4.6 | Similarité et outillage du benchmark |
| Modèle | `intfloat/multilingual-e5-small` | Embeddings 384d |
| PostgreSQL | 16.16 | Stockage relationnel et vecteurs |
| pgvector | 1.0.0 | Type `vector`, index HNSW |
| Docker | 29.8.2 | Conteneur PostgreSQL |
| SDK MCP Python | `mcp` 2.3.0 | Serveur stdio |
| Node (comparaison) | 22.12.0 | SDK TS évalué, non retenu |
| Java (comparaison) | 17.0.12, Maven 3.9.12 | Évalué, non retenu |

Aucune dépendance cloud, aucun service externe, aucun appel réseau au
fonctionnement.

## 5. Stockage et index

- Quatre tables : `memory_sources`, `memory_episodes`, `memories`,
  `memory_embeddings`.
- Embeddings en `vector(384)`, normalisés L2, avec le nom du modèle et sa
  version stockés à côté du vecteur.
- Index HNSW : `m = 16`, `ef_construction = 64`, distance cosinus.
  `hnsw.ef_search = 100` par défaut, ajustable par session.
- Les recherches filtrées (`status`, `memory_type`) utilisent le
  post-filtrage pgvector ; `hnsw.iterative_scan` n'est activé que si la
  version installée le supporte (pgvector ≥ 0.8, vérifié en 1.0.0).
- La base n'écoute que sur `127.0.0.1` ; le volume est nommé et survit au
  redémarrage des conteneurs (T11).
- Les migrations sont versionnées dans le dépôt et ne modifient jamais une
  colonne de vecteurs existante sans recalcul complet (ADR-2).

Le micro-benchmark HNSW (50 000 vecteurs synthétiques dérivés des embeddings
réels) est décrit dans `benchmarks/BENCHMARK.md` §4 ; il mesure la fidélité de
l'index par rapport au scan exact, pas la qualité sémantique.

## 6. Import

- Racines configurables par `UAM_PROJECT_ROOTS` : par défaut
  `%USERPROFILE%\.claude\projects` sous Windows et le chemin WSL2 équivalent
  (`/home/<user>/.claude/projects`). Une racine indisponible est signalée et
  n'interrompt pas les autres.
- Déduplication par `session_id` entre racines Windows et WSL2.
- Reprise par `sha256` + `lines_read`, une transaction par fichier.
- Parseur tolérant : les types de lignes inconnus et les lignes JSON invalides
  sont journalisés et ignorés. L'inspection locale a observé 22 types de
  lignes, bien au-delà des quatre types supposés au départ.
- Filtrage des secrets avant normalisation et stockage, déduplication par
  `event_hash`, regroupement en épisodes (ADR-6).
- Aucun souvenir créé par l'import (ADR-3).

## 7. Recherche et enregistrement

- `search_memory` : `VERIFIED` par défaut ; `include_hypotheses` explicite et
  étiqueté ; filtre `memory_type` ; `OBSOLETE` jamais renvoyé ; `limit` 5 par
  défaut, 20 maximum.
- `save_memory` : crée toujours un `HYPOTHESIS`, filtre les secrets, fusionne
  un souvenir quasi identique, refuse de créer un `VERIFIED`.
- Embeddings calculés uniquement sur le contenu nettoyé ; nom du modèle stocké
  avec chaque vecteur.

## 8. Validation humaine

- `uam pending`, `uam validate <id> [--method ...]`, `uam reject <id>`,
  `uam obsolete <id>`.
- Chaque transition est datée et tracée (`validated_by`,
  `verification_method`, `validated_at`).
- Aucune de ces actions n'est exposée via MCP ni accessible à l'agent
  (ADR-4).

## 9. Serveur MCP

- Transport stdio, SDK Python `mcp` 2.3.0 ; `stdout` réservé au JSON-RPC,
  logs sur `stderr`.
- Deux outils seulement : `search_memory` et `save_memory`, schémas stricts.
- Aucun accès réseau ; le modèle et la base sont locaux.
- Test d'intégration : `initialize`, `tools/list`, puis appels d'outils.

## 10. Sécurité et localité

- Secrets filtrés avant écriture et avant embedding (ADR-7) ; remplacement
  par `[REDACTED:type]` ; seuil d'exclusion ; journaux sans valeur détectée.
  Les clés préfixées (`MAIL_PASSWORD`, `j_password`, `DEEPL_API_KEY`) et les
  lignes `.env` lues avec un numéro de ligne (`55:`, `12→`) sont reconnues.
  Le détecteur d'entropie ignore les jetons faits de mots (chemins,
  identifiants) et juge à part les UUID ; mesuré en recette (`recette.md`
  §3.3).
  Les détecteurs lisent une vue où les échappements JSON (`
`, `\n`,
  `\"`) deviennent des séparateurs de même longueur, puis masquent le
  texte d'origine (`recette.md` §4.1).
- PostgreSQL et MCP liés à `localhost` ; aucune connexion sortante.
- Secrets de configuration (mot de passe de base) en variables
  d'environnement, jamais dans le dépôt.
- Aucune session brute copiée dans le dépôt : seuls les agrégats, les données
  synthétiques et le contenu nettoyé sont conservés.

## 11. Risques et conséquences

- **`fr-en` faible avec e5-small** : R@1 0,476. Risque direct pour T4 si la
  requête est française et le souvenir anglais. Parade prévue en recette :
  vérifier T4 sur des cas réels importés ; si échec, tester MiniLM ou une
  recherche hybride avant de changer l'ADR-2.
- **Petit jeu synthétique** : 60 requêtes, intervalles larges ; seules les
  différences appariées importantes sont exploitables.
- **Rappel HNSW et quasi-doublons** : le rappel strict par identifiant est
  pénalisé par les vecteurs équivalents ; le rapport documente cette limite et
  publie le rappel strict comme borne inférieure. La mesure tie-aware reste à
  rejouer sur une machine avec plus de mémoire.
- **Post-filtrage** : le rappel des recherches filtrées dépend de pgvector ;
  `hnsw.iterative_scan` n'existe qu'à partir de 0.8.
- **Windows sans symlinks** : le cache Hugging Face duplique les poids de
  bge-m3 (4,3 Go sur disque pour 2,3 Go de poids) ; e5-small reste à 470 Mo.
- **WSL2** : le chemin UNC des racines WSL2 était faux jusqu'à R7 (corrigé).
  L'import WSL2 est vérifié sur une session synthétique ; aucune vraie session
  n'existe encore côté WSL2 sur le poste de recette.
- **Ré-embedding** : tout changement de modèle impose une migration complète,
  jamais un mélange de dimensions.

## 12. Reproduction

Les commandes, les hachages du dataset et les règles de reproductibilité sont
dans `benchmarks/README.md`. Les résultats bruts sont dans
`benchmarks/results/` (`retrieval.json`, `retrieval_cold.json`,
`retrieval_bge_m3.json`, `vectorstore.json`, `local_sessions.json`,
`env.json`).
