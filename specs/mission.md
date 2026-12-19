# Mission — UAM V1

## En une phrase

UAM V1 donne à Claude Code une mémoire d'expérience persistante, construite à
partir de ses propres historiques de sessions et hébergée entièrement sur le
poste local.

## Problème

Chaque nouvelle session Claude Code repart sans mémoire : les corrections, les
causes racines et les décisions durables restent enfouies dans des fichiers
JSONL que personne ne relit. Un service de mémoire hébergé résoudrait le
problème mais ferait sortir du poste des historiques qui peuvent contenir des
secrets.

UAM V1 conserve la mémoire là où elle est produite, la nettoie avant stockage et
ne la rend utilisable par l'agent que sous forme de pistes traçables, jamais
d'affirmations non vérifiées.

## Publics cibles

1. **Développeur solo utilisant Claude Code sous WSL2** (public principal) :
   veut retrouver ses anciennes corrections sans recherche manuelle dans les
   JSONL, et refuse d'envoyer ses historiques à un service externe.
2. **Étudiants et développeurs qui apprennent le spec-driven development avec
   des agents** : UAM sert d'exemple réel de constitution, de benchmark mesuré
   et de découpage en petites phases vérifiables.
3. **Démonstrateurs en conférence** : besoin d'un système entièrement local,
   reproductible et sans dépendance réseau pour montrer une mémoire d'agent
   crédible.

## Ce que la V1 fait

- Importe les sessions `~/.claude/projects/*/*.jsonl` (racines Windows et WSL2)
  en épisodes nettoyés, de façon idempotente.
- Filtre les secrets avant toute écriture en base et avant tout calcul
  d'embedding.
- Recherche sémantiquement parmi les souvenirs `VERIFIED` par défaut ; les
  `HYPOTHESIS` ne sortent que sur demande explicite et sont étiquetés.
- Enregistre des hypothèses via l'outil MCP `save_memory`.
- Valide, rejette ou rend obsolète un souvenir uniquement par commande humaine
  hors MCP (`uam validate`, `uam reject`, `uam obsolete`).
- Expose `search_memory` et `save_memory` par un serveur MCP local (stdio).

## Hors périmètre

| Version | Hors périmètre |
| --- | --- |
| V1 | Graphify, Obsidian, autres agents IA, outils professionnels, réplication VPS, consolidation par agent de réflexion périodique |
| V2 | Graphify / Obsidian (après validation de la V1) |
| V3 | Autres agents et réplication VPS, uniquement après revue de ce qui peut quitter le poste (accès MCP des agents clients ouvert par l'ADR-8, 2026-12-19) |

## Principes non négociables

1. **Secrets filtrés avant écriture.** Le filtre s'exécute en mémoire, avant
   toute écriture et tout embedding ; un secret détecté est remplacé par
   `[REDACTED:type]`. Au-delà d'un seuil, l'événement est exclu en entier. Les
   rejets sont journalisés sans la valeur détectée.
2. **Une hypothèse n'est jamais un fait.** Tout souvenir naît en `HYPOTHESIS` ;
   seul un humain peut le passer en `VERIFIED`, avec `validated_by`,
   `verification_method` et la date.
3. **La source est conservée.** Chaque souvenir garde sa session d'origine, sa
   référence et, pour les épisodes, les lignes du fichier JSONL.
4. **On mémorise l'observable.** Interactions, commandes et résultats, jamais le
   raisonnement interne du modèle.
5. **Tout reste local.** Base et serveur MCP n'écoutent que sur `localhost` ;
   aucune connexion sortante pendant l'import, la recherche ou l'enregistrement.
6. **Aucune copie brute hors du poste.** Les sessions ne sont jamais copiées
   dans un dépôt ni envoyées à un service externe ; seuls des agrégats, des
   données synthétiques ou du contenu nettoyé sont conservés.

## Critères de succès

| N° | Critère |
| --- | --- |
| T1 | Anciennes sessions importables ; les lignes invalides sont journalisées sans bloquer |
| T2 | Import relançable sans doublon ; un fichier qui grandit n'ajoute que ses nouvelles lignes |
| T3 | Aucun faux secret de chaque catégorie n'apparaît en base, dans les embeddings ou via MCP |
| T4 | Le scénario Hibernate/Oracle `VARCHAR2` ressort dans les 3 premiers résultats |
| T5 | `search_memory` ne renvoie aucun `HYPOTHESIS` par défaut ; étiquetés si demandés |
| T6 | Après `uam validate`, le souvenir est renvoyé par le serveur MCP depuis Claude Code |
| T7 | Un souvenir `OBSOLETE` n'est plus jamais renvoyé |
| T8 | Base et MCP n'écoutent que sur `localhost` ; aucune connexion sortante |
| T9 | Un JSONL mal formé produit une erreur isolée et journalisée |
| T10 | Un secret transmis à `save_memory` est masqué ou refusé |
| T11 | Les données survivent à un redémarrage des conteneurs |
| T12 | Import, recherche et enregistrement fonctionnent hors connexion avec le modèle local |

## Règle de préséance

La constitution prime sur toute décision ad hoc. Un écart doit être motivé dans
un ADR et validé explicitement avant le code ; dans le doute, la présente
constitution et le dossier de conception technique font foi.

## Glossaire

| Terme | Sens |
| --- | --- |
| Session | Un fichier JSONL produit par une session Claude Code |
| Épisode | Un tour : message utilisateur, puis réponse et appels d'outils jusqu'au message suivant (ADR-6) |
| Souvenir | Une unité de mémoire durable, typée et datée, avec statut et provenance |
| `HYPOTHESIS` | Souvenir proposé, non vérifié ; valeur par défaut |
| `VERIFIED` | Souvenir validé par un humain (`uam validate`) avec preuve |
| `OBSOLETE` | Souvenir invalidé ou expiré ; jamais renvoyé |
| Redaction | Remplacement d'un secret détecté par `[REDACTED:type]` avant stockage |
| `FACT` | Fait technique vérifiable (version, contrainte, comportement observé) |
| `PREFERENCE` | Préférence durable de l'utilisateur (style, outil, convention) |
| `DECISION` | Décision d'architecture ou de produit et sa justification |
| `LESSON` | Leçon tirée d'une erreur, d'une correction ou d'un incident |
| `PROCEDURE` | Suite d'étapes reproductible pour accomplir une tâche |
| `TECHNICAL_CONTEXT` | Contexte durable d'un projet (stack, contraintes, versions) |
| `TASK_CONTEXT` | Contexte d'une tâche en cours, à durée de vie courte |
| Vérification | Preuve rattachée à un souvenir (test réussi, commande, référence) |
