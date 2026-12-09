# UAM V1 — Dossier de conception technique

Dec 6, 2026 · @KIMOU CHRIS

## Cadrage

UAM V1 donne à Claude Code une mémoire d'expérience persistante, construite à partir de ses propres historiques de sessions, et entièrement hébergée sur le poste local (WSL2).

| Décision | Choix retenu |
| --- | --- |
| Périmètre | Sessions Claude Code uniquement (`~/.claude/projects/*.jsonl`) |
| Hébergement | 100 % local (WSL2 + Docker). VPS et réplication reportés en V3 |
| Autonomie | Faits simples enregistrés automatiquement ; décisions et leçons durables validées par l'humain |
| Langage du moteur | Python (traitement JSONL, accès PostgreSQL, serveur MCP) |
| Stockage | PostgreSQL + pgvector |
| Interface agent | Serveur MCP avec `search_memory` et `save_memory` |

**Hors périmètre V1 :** Graphify, Obsidian, autres agents IA, outils professionnels, réplication VPS, consolidation par agent de réflexion périodique.

**Principes non négociables :**

- Les secrets sont filtrés avant toute écriture en base et avant tout calcul d'embedding.
- Une hypothèse n'est jamais présentée comme un fait vérifié.
- Chaque souvenir garde sa source (session, position dans le fichier JSONL).
- On mémorise les interactions et résultats observables, pas le raisonnement interne du modèle.

## Architecture

&#91;embedded content: architecture UAM V1 · 6 composants\]

Les secrets sont retirés avant l'écriture en base. Claude Code ne lit la mémoire que par le serveur MCP, et seule une validation humaine fait passer un souvenir à `VERIFIED`.

## Modèle relationnel

Quatre tables portent la V1. L'idempotence de l'import repose sur une empreinte (`sha256`) par fichier et par événement.

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE memory_sources (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  file_path     text NOT NULL,
  project_path  text,
  session_id    text NOT NULL UNIQUE,
  file_sha256   text NOT NULL,
  lines_read    integer NOT NULL DEFAULT 0,
  imported_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memory_episodes (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id     uuid NOT NULL REFERENCES memory_sources(id) ON DELETE CASCADE,
  line_start    integer NOT NULL,
  line_end      integer NOT NULL,
  event_hash    text NOT NULL UNIQUE,
  kind          text NOT NULL,  -- message, tool_call, tool_result, error
  summary       text NOT NULL,
  redacted      boolean NOT NULL DEFAULT false,
  occurred_at   timestamptz
);

CREATE TABLE memories (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  content            text NOT NULL,
  memory_type        text NOT NULL,  -- episodic, semantic, procedural
  status             text NOT NULL DEFAULT 'HYPOTHESIS'
                     CHECK (status IN ('HYPOTHESIS','VERIFIED','OBSOLETE')),
  source_session_id  text,
  source_reference   text,
  confidence         numeric(3,2) CHECK (confidence BETWEEN 0 AND 1),
  validated_by       text,
  validated_at       timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memory_embeddings (
  memory_id   uuid PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
  model       text NOT NULL,
  embedding   vector(384) NOT NULL
);

CREATE INDEX memories_status_idx ON memories(status);
CREATE INDEX memory_embeddings_hnsw
  ON memory_embeddings USING hnsw (embedding vector_cosine_ops);
```

**Règles de statut :**

| Transition | Condition |
| --- | --- |
| `HYPOTHESIS` → `VERIFIED` | Validation humaine explicite, ou preuve solide (test ou commande réussie) rattachée via `source_reference`. Jamais sur l'affirmation de Claude seul |
| `VERIFIED` → `OBSOLETE` | Invalidation humaine, ou changement de version, de schéma ou de contexte constaté |
| `HYPOTHESIS` → `OBSOLETE` | Réfutation ou expiration |

La dimension `vector(384)` suppose un modèle d'embedding local de 384 dimensions ; elle est à confirmer au choix du modèle (voir questions ouvertes).

## Flux d'importation JSONL

L'import peut être relancé à volonté : il ne crée jamais de doublon et ne relit que les lignes nouvelles d'un fichier qui a grandi.

1. **Découvrir** les fichiers `~/.claude/projects/*/*.jsonl` en lecture seule (le dossier source n'est jamais modifié).
2. **Comparer** : calculer le `sha256` du fichier ; s'il est inchangé depuis `memory_sources`, passer au suivant. Sinon, reprendre après `lines_read`.
3. **Parser** chaque ligne JSON ; une ligne invalide est journalisée et ignorée, sans arrêter l'import.
4. **Normaliser** en événements : message utilisateur, réponse, appel d'outil, résultat d'outil, erreur.
5. **Filtrer les secrets** sur chaque événement (section suivante), avant toute écriture.
6. **Dédupliquer** par `event_hash` (hash du contenu filtré + `session_id` + position) ; `INSERT ... ON CONFLICT DO NOTHING`.
7. **Regrouper** les événements en épisodes (un épisode = une tâche ou un problème traité dans la session) et rédiger un résumé court.
8. **Proposer des souvenirs** `HYPOTHESIS` pour les erreurs, corrections et décisions identifiées, avec leur `source_reference`.
9. **Calculer les embeddings** des souvenirs, jamais du texte brut non filtré.

Toute l'écriture d'un fichier se fait dans une seule transaction : un échec en cours de route ne laisse aucun import partiel.

**Point à vérifier au P2 :** le format exact des lignes JSONL de Claude Code peut évoluer entre versions. L'importateur doit tolérer les champs inconnus et être testé sur un échantillon réel de tes sessions avant d'être figé.

## Règles de sécurité

Le filtrage s'exécute dans l'importateur, en mémoire, avant toute écriture en base ou calcul d'embedding. Un secret détecté est remplacé par un marqueur (`[REDACTED:type]`) et l'événement est marqué `redacted = true`.

| Catégorie | Exemples détectés |
| --- | --- |
| Jetons et clés d'API | Préfixes connus (`sk-`, `ghp_`, `AKIA`…), en-têtes `Authorization: Bearer` |
| Mots de passe | Valeurs après `password=`, `pwd:`, `secret=` ; variables d'environnement sensibles |
| Chaînes de connexion | URL JDBC et `postgres://` avec identifiants, `spring.datasource` / `quarkus.datasource` avec mot de passe |
| Clés privées | Blocs `-----BEGIN ... PRIVATE KEY-----` |
| Fichiers sensibles | Contenu de `.env`, `application.properties` lu par un outil |
| Textes à entropie élevée | Longues chaînes aléatoires, en complément des motifs |

**Règles complémentaires :**

- Si un événement dépasse un seuil de secrets détectés, il est exclu en entier plutôt que partiellement masqué.
- Les rejets sont journalisés (type, session, ligne), jamais la valeur détectée.
- Une liste de projets ou de chemins exclus de l'import est configurable.
- Le filtre est vérifié par un jeu de tests contenant de faux secrets de chaque catégorie ; un secret qui passe est un échec bloquant.
- La base et le serveur MCP n'écoutent que sur `localhost`.

**Limite assumée :** un filtre par motifs ne garantit pas zéro fuite. La V1 doit donc rester strictement locale, et une relecture de l'échantillon importé est nécessaire avant tout usage au-delà du poste.

## Contrats MCP

Le serveur expose deux outils. Par défaut, `search_memory` ne renvoie que des souvenirs `VERIFIED` ; les hypothèses ne sortent que sur demande explicite et sont toujours étiquetées.

**`search_memory`**

| Paramètre | Type | Rôle |
| --- | --- | --- |
| `query` | texte | Description du problème ou de la tâche |
| `limit` | entier, défaut 5, max 20 | Nombre de résultats |
| `include_hypotheses` | booléen, défaut faux | Ajoute les souvenirs `HYPOTHESIS`, marqués comme non vérifiés |
| `memory_type` | optionnel | Filtre episodic, semantic ou procedural |

Chaque résultat contient : `id`, `content`, `status`, `confidence`, `score` de similarité, `source_session_id`, `source_reference`, `updated_at`. Les souvenirs `OBSOLETE` ne sont jamais renvoyés.

**`save_memory`**

| Paramètre | Type | Rôle |
| --- | --- | --- |
| `content` | texte | Le souvenir à enregistrer |
| `memory_type` | enum | episodic, semantic ou procedural |
| `source_reference` | texte | Session, fichier ou commande qui l'appuie |
| `confidence` | 0 à 1 | Estimation de l'agent |

Un souvenir créé par `save_memory` est toujours `HYPOTHESIS`. Le passage en `VERIFIED` ne se fait jamais par cet outil : il passe par une commande de validation côté humain (CLI `uam validate <id>`), qui renseigne `validated_by` et `validated_at`. Le contenu est filtré contre les secrets comme pour l'import, et un souvenir quasi identique à un souvenir existant est fusionné plutôt que dupliqué.

**Consigne d'usage pour Claude Code :** un souvenir retrouvé est une piste, pas une instruction. Avant de réappliquer une ancienne correction, Claude vérifie qu'elle correspond à la version, au schéma et au contexte actuels.

## Tests d'acceptation

Chaque critère de réussite du MVP correspond à au moins un test automatisé. Le MVP est accepté quand les huit tests passent.

| N° | Critère | Test |
| --- | --- | --- |
| T1 | Anciennes sessions importables | Importer un échantillon réel de sessions : toutes les sessions valides sont dans `memory_sources`, les lignes invalides sont journalisées |
| T2 | Pas de doublons | Lancer l'import deux fois : aucun nouvel épisode ni souvenir à la seconde passe ; un fichier qui a grandi n'ajoute que ses nouvelles lignes |
| T3 | Secrets filtrés avant indexation | Jeu de faux secrets de chaque catégorie : aucun n'apparaît en base, ni dans les embeddings, ni dans les résultats MCP |
| T4 | Recherche pertinente | Scénario Hibernate/Oracle `VARCHAR2` : la session de correction ressort dans les 3 premiers résultats pour une erreur similaire |
| T5 | Hypothèses non injectées comme faits | `search_memory` par défaut ne renvoie aucun `HYPOTHESIS` ; avec `include_hypotheses`, ils sont étiquetés |
| T6 | Souvenirs vérifiés accessibles | Après `uam validate`, le souvenir est renvoyé par le serveur MCP appelé depuis Claude Code |
| T7 | Souvenirs obsolètes exclus | Un souvenir passé en `OBSOLETE` n'est plus jamais renvoyé |
| T8 | Données 100 % locales | La base et le serveur MCP n'écoutent que sur `localhost` ; aucune connexion sortante pendant l'import et la recherche |

`save_memory` doit en plus refuser de créer directement un souvenir `VERIFIED`, ce qui est contrôlé par un test dédié.

## Plan de réalisation, risques et questions ouvertes

Le MVP se construit en six phases ; chacune se ferme sur un critère vérifiable avant de passer à la suivante.

| Phase | Livrable | Critère de sortie |
| --- | --- | --- |
| P0 | WSL2 et Docker prêts | Docker démarre un conteneur de test sous WSL2 |
| P1 | PostgreSQL + pgvector, schéma de la section Modèle relationnel | Les 4 tables existent ; une recherche vectorielle de test répond |
| P2 | Importateur JSONL avec filtrage des secrets | T1, T2 et T3 passent |
| P3 | API de recherche et de sauvegarde, commande `uam validate` | T4, T5 et T7 passent au niveau API |
| P4 | Serveur MCP | T6 passe depuis un client MCP de test |
| P5 | Intégration Claude Code et recette | T1 à T8 passent ; relecture manuelle d'un échantillon importé |

**V2 :** Graphify et Obsidian. **V3 :** autres agents et réplication VPS, après validation de ce qui peut quitter le poste.

**Risques**

| Risque | Parade |
| --- | --- |
| Format JSONL qui change entre versions de Claude Code | Parser tolérant, test sur sessions réelles, champs inconnus ignorés |
| Fuite d'un secret non détecté par les motifs | Exclusion de l'événement au-delà d'un seuil, relecture d'échantillon, base strictement locale |
| Mémoire polluée par de fausses leçons | Statut `HYPOTHESIS` par défaut, validation explicite pour `VERIFIED`, invalidation possible |
| Réutilisation aveugle d'une ancienne correction | Consigne d'usage côté Claude Code : vérifier version, schéma et contexte |
| Qualité des résumés et des souvenirs proposés | Les propositions restent des hypothèses ; mesure par T4 |

**Questions ouvertes**

- [ ] Quel modèle d'embedding local choisir (dimension, langue française) ? Cela fixe la dimension du vecteur.
- [ ] Quels projets ou chemins exclure de l'import dès la première exécution ?
- [ ] Comment générer les résumés d'épisodes et les souvenirs proposés : règles simples, ou appel à un modèle local ? Un appel à un service externe serait en contradiction avec le choix 100 % local.
- [ ] Combien de sessions réelles servent d'échantillon de recette pour P2 et P5 ?

## Décisions d'architecture (ADR)

Sept décisions restent à confirmer avant le code. Chaque ligne porte une recommandation ; la décision 4 est tranchée : la validation passe par la commande uam validate, hors MCP.

| N° | Sujet | Recommandation | Statut |
| --- | --- | --- | --- |
| ADR-1 | Langage | Python pour le cœur de UAM ; Java/Quarkus reste pour les futurs consommateurs | Retenu |
| ADR-2 | Embeddings | Modèle local multilingue (français inclus), comparé sur un échantillon de tes sessions réelles au P1 ; la dimension du vecteur en découle | Retenu |
| ADR-3 | Extraction des mémoires | Claude Code propose les souvenirs, via `save_memory` appelé par Claude Code en session. Tout reste en `HYPOTHESIS`, sans appel à un service externe | Retenu |
| ADR-4 | Validation humaine | Commande `uam validate` / `uam reject` hors MCP, avec `verification_method`, `verified_at`, `validated_by`. Claude Code ne peut pas s'auto-valider | Retenu |
| ADR-5 | Import initial | Progressif : mode simulation (`--dry-run`), puis un projet ou un échantillon de sessions, puis l'ensemble | Retenu |
| ADR-6 | Granularité des épisodes | Un épisode = un tour : message utilisateur, puis réponse et appels d'outils jusqu'au message suivant. Les sorties d'outils très longues sont tronquées | Retenu |
| ADR-7 | Confidentialité | Seul le contenu nettoyé est stocké, jamais une copie brute ; sauvegardes locales protégées ; durée de conservation configurable | Retenu |

**Compléments au modèle de données issus de la spécification externe :**

- `memory_type` prend les valeurs `FACT`, `PREFERENCE`, `DECISION`, `LESSON`, `PROCEDURE`, `TECHNICAL_CONTEXT`, `TASK_CONTEXT`, en plus du classement episodic, semantic, procedural.
- `memories` référence l'épisode d'origine (`source_episode_id`) et porte `verification_method` ; `validated_by` et `validated_at` du schéma ci-dessus remplissent ce rôle d'audit.
- `memory_embeddings` est unique par couple mémoire + modèle, et garde la date de génération.
- `memory_sources` porte un `import_status` pour reprendre un import interrompu.

**Tests à ajouter à la liste d'acceptation :**

| N° | Test |
| --- | --- |
| T9 | Un fichier JSONL mal formé produit une erreur isolée et journalisée, sans bloquer les autres fichiers |
| T10 | Un secret transmis à `save_memory` est masqué ou refusé |
| T11 | Les données survivent à un redémarrage des conteneurs Docker |
| T12 | Hors connexion, import, recherche et enregistrement fonctionnent avec le modèle d'embedding local |

**Ordre de construction recommandé :** modèle de données, import JSONL et filtrage de sécurité d'abord ; le serveur MCP vient après, car la fiabilité de toute la mémoire repose sur ces fondations.

## Diagrammes de séquence

**Import d'un fichier JSONL**

&#91;embedded content: séquence d'import · 5 participants\]

Chaque événement passe par le filtre avant toute écriture ; l'import d'un fichier se fait dans une seule transaction.

**Recherche, enregistrement et validation**

&#91;embedded content: séquence de recherche, d'enregistrement et de validation · 4 participants\]

Claude Code ne lit que du vérifié et n'enregistre que des hypothèses ; seule la commande `uam validate`, hors MCP, fait passer un souvenir à `VERIFIED`.

## ADR détaillés

Un ADR n'est marqué « Retenu » qu'après une décision explicite. Les sept ADR sont retenus : ADR-3 et ADR-4 sur décision explicite, les cinq autres validés le 6 décembre 2026.

### ADR-1 — Langage du cœur de UAM

**Statut :** Retenu (validé le 6 décembre 2026)

**Problème :** choisir le langage de l'importateur, du filtre de secrets, de la recherche et du serveur MCP.

**Options :**

- Python : traitement JSONL simple, bibliothèques d'embeddings locaux et SDK MCP disponibles. En contrepartie, c'est un second langage à maintenir, hors de ta stack habituelle.
- Java/Quarkus : stack maîtrisée et conforme à AppArchiDoc. L'écosystème d'embeddings locaux et de serveurs MCP y est moins direct.
- TypeScript/Node : SDK MCP disponible, mais aucun avantage net sur Python ici.

**Recommandation :** Python pour le cœur. Les applications Java/Quarkus consultent la mémoire plus tard via MCP ou directement en SQL.

**Décision à valider :** confirmer Python pour le cœur de UAM.

### ADR-2 — Modèle d'embedding local

**Statut :** Retenu (validé le 6 décembre 2026)

**Problème :** il faut un modèle local qui comprenne le français et l'anglais technique ; sa dimension fixe la colonne `vector(N)`.

**Options :**

- `multilingual-e5-small` (384 dimensions) : léger, multilingue, utilisable sur CPU. Il demande les préfixes `query:` et `passage:`.
- `paraphrase-multilingual-MiniLM-L12-v2` (384 dimensions) : très répandu et simple, un peu moins fort en recherche de documents.
- `bge-m3` (1024 dimensions) : plus précis, mais plus lourd en mémoire et en temps de calcul sous WSL2 sans GPU.

**Recommandation :** commencer par `multilingual-e5-small`. Au P1, le comparer à MiniLM sur tes sessions réelles : le test T4 (scénario Hibernate/Oracle dans les 3 premiers résultats) et la latence départagent. `bge-m3` reste le plan B. Le nom du modèle est stocké avec chaque vecteur, car changer de modèle impose de tout recalculer. Ces caractéristiques sont à vérifier avant de figer.

**Décision à valider :** `multilingual-e5-small` d'abord, dimension figée après le benchmark du P1.

### ADR-3 — Extraction des souvenirs

**Statut :** Retenu (décision explicite du 6 décembre 2026)

**Problème :** déterminer qui transforme les conversations en souvenirs structurés.

**Options :**

- Règles automatiques à l'import : reproductible et sans modèle, mais produit des souvenirs de qualité médiocre.
- Claude Code en session, via `save_memory` : il comprend le contexte, passe par ton abonnement et rien ne quitte le poste. En contrepartie, la qualité dépend de l'usage réel de l'outil.
- Modèle distinct (API ou modèle local) : traitement en lot possible, mais ajoute un service, des coûts ou un envoi de données hors du poste.

**Décision :** Claude Code propose les souvenirs via `save_memory`. Tous naissent en `HYPOTHESIS`, sans appel à un service externe.

**Conséquences :** l'import ne stocke que des épisodes nettoyés. Une consigne dans les instructions de Claude Code l'invite à enregistrer les leçons et décisions durables. Le flux d'import et le diagramme de séquence restent à aligner sur ce choix.

### ADR-4 — Validation humaine des souvenirs

**Statut :** Retenu (décision explicite du 6 décembre 2026)

**Problème :** garantir qu'aucune hypothèse ne devienne `VERIFIED` sans validation explicite et traçable.

**Options :**

- Outil MCP de validation : pratique, mais Claude Code pourrait valider ses propres souvenirs.
- Commande en ligne hors MCP : séparation nette entre l'agent et l'humain, audit complet. Elle demande une action volontaire hors de la session.
- Confirmation interactive dans Claude Code : fluide, mais difficile à distinguer d'une approbation donnée par l'agent.

**Décision :** commande `uam validate` hors MCP.

**Conséquences :** chaque validation renseigne `verification_method`, `verified_at` et `validated_by`. Commandes envisagées, à préciser au P3 : `uam pending` (lister les hypothèses), `uam validate <id>` (avec une référence de preuve optionnelle), `uam reject <id>` et `uam obsolete <id>`.

### ADR-5 — Import initial

**Statut :** Retenu (validé le 6 décembre 2026)

**Problème :** décider comment importer des historiques potentiellement volumineux et mal connus, sans risque pour les données sensibles.

**Options :**

- Import intégral d'un coup : rapide à lancer, mais une erreur de filtrage ou de format se propage à tout.
- Import progressif : simulation (`--dry-run`), puis un projet ou un échantillon de sessions, puis l'ensemble. C'est plus long, mais chaque étape est vérifiable.
- Nouvelles sessions seulement : très sûr, mais l'historique existant reste inexploité.

**Recommandation :** import progressif. On n'élargit le périmètre qu'une fois T1, T2 et T3 passés sur l'échantillon précédent, avec relecture manuelle des contenus masqués.

**Décision à valider :** import progressif avec mode simulation.

### ADR-6 — Granularité des épisodes

**Statut :** Retenu (validé le 6 décembre 2026)

**Problème :** définir l'unité stockée et indexée, qui conditionne la qualité de la recherche.

**Options :**

- Un message : unité simple, mais sans contexte, donc des résultats pauvres.
- Un tour : le message de l'utilisateur, puis la réponse et les appels d'outils jusqu'au message suivant. Il porte un problème et sa solution ensemble.
- Une fenêtre de taille fixe : régulière, mais coupe souvent au milieu d'une idée.

**Recommandation :** un épisode correspond à un tour. Les sorties d'outils très longues sont tronquées, et un tour trop long est découpé en segments ; les seuils sont à fixer en mesurant sur tes sessions réelles au P2.

**Décision à valider :** un épisode = un tour.

### ADR-7 — Confidentialité et conservation

**Statut :** Retenu (validé le 6 décembre 2026)

**Problème :** définir ce qui est conservé, pendant combien de temps, et comment c'est protégé, sachant que le filtre de secrets ne peut pas être parfait.

**Options :**

- Stocker le brut et filtrer à la lecture : conserve tout, mais les secrets restent en base.
- Stocker uniquement le contenu nettoyé : un secret non détecté peut encore passer, mais aucune copie brute n'existe.
- Ne stocker que les souvenirs, sans les épisodes : exposition minimale, mais on perd la provenance détaillée.

**Recommandation :** ne stocker que le contenu nettoyé, avec un indicateur `redacted` sur chaque événement modifié. Les sauvegardes restent locales et protégées, la durée de conservation est configurable, et des projets ou chemins peuvent être exclus de l'import. Une relecture d'échantillon reste nécessaire avant tout usage hors du poste.

**Décision à valider :** seul le contenu nettoyé est conservé, avec une durée de conservation à fixer.
