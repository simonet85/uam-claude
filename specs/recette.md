# Recette V1 — R7

Passe d'acceptance des critères T1 à T12 de `mission.md`, menée le 2026-12-11
sur le poste Windows 11 de développement, avec les vraies sessions Claude Code
(`%USERPROFILE%\.claude\projects`) et la vraie base `uam`.

## Résultat

| N° | Critère | Statut | Preuve |
| --- | --- | --- | --- |
| T1 | Sessions importables, lignes invalides journalisées | ✅ | 96 fichiers, 88 sessions uniques importées, 53 539 lignes, 685 épisodes, 0 échec (après correctif NUL, §3.2) |
| T2 | Import relançable sans doublon, croissance incrémentale | ✅ | 2ᵉ passage : 0 fichier importé, 88 ignorés ; la session en cours a grandi et son dernier tour a été rouvert (`updated=1`) |
| T3 | Aucun faux secret en base, embeddings ou MCP | ✅ | Tests par catégorie, smokes R3/R4/R6 ; scan de la vraie base : 0 clé `sk-`, `ghp_`, `AKIA`, JWT, Bearer, PEM ou URL à identifiants ; 2 fuites réelles trouvées puis corrigées (§3.3) |
| T4 | Scénario Hibernate/Oracle `VARCHAR2` dans le top 3 | ✅ synthétique · ⏳ réel | Rang 1 via MCP (`db/r6_smoke.sh`) et top 3 au niveau API (R4). Non mesurable sur des cas réels : la base ne contient pas encore de souvenirs réels (§4) |
| T5 | Pas de `HYPOTHESIS` par défaut ; étiquetés sur demande | ✅ | Depuis Claude Code (`claude -p`) : 0 résultat par défaut, 1 résultat `HYPOTHESIS`/`verified: false` avec `include_hypotheses` |
| T6 | Après `uam validate`, le souvenir revient via MCP dans Claude Code | ✅ | Souvenir `84e10db8-…` enregistré par Claude Code (`save_memory`), invisible par défaut, validé par `uam validate` (décision de chris, commande exécutée par l'agent sur sa demande, consigné dans `verification_method`), puis renvoyé en tête (score 0,90, `VERIFIED`) à une nouvelle session Claude Code sur une question reformulée ; aussi `db/r6_smoke.sh` |
| T7 | Un `OBSOLETE` n'est jamais renvoyé | ✅ | Tests unitaires, smokes R4 et R6 (même avec `include_hypotheses`) |
| T8 | Base et MCP sur `localhost` ; aucune connexion sortante | ✅ | PostgreSQL écoute sur `127.0.0.1:5434` seulement ; le serveur MCP n'ouvre aucun port (stdio), 0 socket UDP, seules connexions : `127.0.0.1:5434` et la paire loopback interne de la boucle asyncio |
| T9 | JSONL mal formé : erreur isolée et journalisée | ✅ | Tests unitaires et smoke R3. Les vraies sessions ne contiennent aucune ligne invalide (`invalid_lines=0`) |
| T10 | Un secret transmis à `save_memory` est masqué ou refusé | ✅ | Smoke R6 via MCP : contenu à 4 secrets refusé sans écho ; paramètre `status` refusé |
| T11 | Données conservées après redémarrage des conteneurs | ✅ | Smoke R1 ; redémarrage du conteneur pendant une session MCP : comptes identiques (88/685/1), la recherche suivante se reconnecte et réussit sans erreur visible |
| T12 | Fonctionne hors connexion avec le modèle local | ✅ partiel | Lancement `uv run --offline --frozen`, `HF_HUB_OFFLINE=1`, modèle lu depuis le cache local, aucune connexion sortante observée (T8). Pas de test réseau physiquement coupé |

## 1. Intégration Claude Code

Le serveur est déclaré au niveau utilisateur (disponible dans tous les
projets) :

```bash
claude mcp add --scope user uam \
  -e HF_HOME=C:/Users/chris/IdeaProjects/uam/benchmarks/.cache/hf \
  -- uv run --directory C:/Users/chris/IdeaProjects/uam --offline --frozen \
     --extra embeddings uam-mcp
```

- `--offline --frozen` : `uv` n'interroge jamais le réseau ; une dépendance
  manquante fait échouer le lancement au lieu de la télécharger (T12).
- Le mot de passe PostgreSQL vient de `.env` (lu à la racine du dépôt), jamais
  de la configuration Claude Code.
- `-e` est variadique : le nom du serveur doit précéder `-e`, sinon il est lu
  comme une variable d'environnement.
- Connexion en ~4 s. Le modèle se charge en arrière-plan (20 à 90 s à froid
  selon le cache disque) ; un appel arrivé avant la fin attend le chargement.

## 2. Données importées

| Mesure | Valeur |
| --- | --- |
| Fichiers JSONL trouvés | 96 (8 doublons de session) |
| Sessions importées | 88 |
| Lignes lues | 53 539 |
| Épisodes (tours) | 685 |
| Souvenirs créés par l'import | 0 (ADR-3) |
| Racines WSL2 | accessibles après réinstallation ; aucune session réelle (§3.1) |

## 3. Défauts trouvés et corrigés pendant la recette

### 3.1 Racines WSL2 jamais atteignables

`Path("//wsl.localhost") / distro` perd une barre sous Windows et produit
`\wsl.localhost\…`, un chemin relatif au disque courant. Les racines WSL2
n'existaient donc jamais. Correctif : le partage UNC est construit en une seule
chaîne ; le test vérifie maintenant le lecteur UNC au lieu de sous-chaînes.

La distribution `Ubuntu-22.04` de ce poste ne démarrait plus : son disque
`ext4.vhdx` avait disparu (dossier `LocalState` vide, aucune copie sur C:).
Elle a été réenregistrée à neuf (`wsl --unregister`, puis
`ubuntu2204.exe install --root`, utilisateur `chris` par défaut) ; le contenu
de l'ancien disque est perdu. Vérification : avec une session synthétique
déposée dans `~/.claude/projects` côté WSL, le `--dry-run` voit les 3 racines
(`unavailable=0`), lit la session via `\\wsl.localhost\…` et dédoublonne la
même session vue par `\\wsl$\…`. La session synthétique a ensuite été
supprimée. Aucune vraie session Claude Code n'existe encore côté WSL2.

### 3.2 Caractère NUL : sessions entières en échec

Cinq sessions (les plus volumineuses) échouaient en entier : une sortie d'outil
binaire contenait `\u0000`, que PostgreSQL refuse en `text`, et la transaction
du fichier était annulée. Le `--dry-run` ne pouvait pas le voir. Correctif : NUL
retiré des événements dès la normalisation.

### 3.3 Filtre de secrets : faux positifs massifs et deux fuites

**Faux positifs.** Sur les vraies sessions, le détecteur `high_entropy`
masquait 2 264 événements et en rejetait 399 en entier, surtout des chemins de
fichiers (`src/main/java/…`), des identifiants camelCase/snake_case, des slugs
suivis d'un UUID. Analyse faite sur la forme des jetons, sans afficher les
valeurs. Règles ajoutées :

- un jeton qui se découpe en fragments de mots (longueur moyenne ≥ 3,
  ≤ 20 % de chiffres) n'est pas un secret ;
- un chemin majoritairement composé de mots n'est masqué que si l'un de ses
  segments est lui-même aléatoire et long ;
- un UUID inclus dans un jeton est jugé à part.

Résultat : 332 à 407 événements masqués et 78 à 86 rejetés (selon la passe),
contre 2 264 et 399. Les jetons aléatoires (y compris base64 avec `/`) restent
masqués ; chaque règle a des tests dans les deux sens. Restent masqués à tort :
des noms de fichiers horodatés (migrations, captures) et des hashes ; on les
garde masqués plutôt que de relâcher la règle sur les chiffres.

**Fuites.** La relecture de la base a trouvé deux vrais mots de passe non
masqués :

1. un `.env` Laravel lu par un outil, dont les lignes étaient préfixées par un
   numéro (`55:MAIL_PASSWORD=…`) : le détecteur `.env` exigeait `CLÉ=` en début
   de ligne ;
2. `curl -d "j_username=…&j_password=…"` : `\bpassword` ne reconnaît pas une
   clé préfixée par `_` (`MAIL_PASSWORD`, `j_password`, `DEEPL_API_KEY`).

Correctif : clés préfixées acceptées (`MAIL_`, `j_`, `DEEPL_`…), préfixes de
numéro de ligne (`55:`, `12→`, tabulation) acceptés devant une ligne `.env`.
Les valeurs fuitées ont été retirées de la base (réimport complet et
`VACUUM FULL`). Après correctif, les seules affectations non masquées restantes
sont du code (`token: .text::TOKEN.`, motifs grok, variables).

### 3.4 Smoke R1 écrivant dans la vraie base

`db/r1_smoke.sh` insérait ses fixtures (dont un faux souvenir `VERIFIED` sur
Oracle) dans la base `uam` réelle, ce qui aurait faussé T4. Il travaille
désormais sur une base temporaire, comme les autres smokes ; les fixtures ont
été retirées de la vraie base.

### 3.5 Première recherche après redémarrage en erreur

Après un redémarrage de PostgreSQL, le premier appel renvoyait « memory
database unavailable ». `search_memory` (lecture seule) se reconnecte et
réessaie désormais une fois ; `save_memory` ne réessaie jamais, une écriture
coupée pendant son commit ne pouvant pas être rejouée sans risque.

## 4. Test de bout en bout sur Documentation

Le 2026-12-11, uam a été exercé par de vraies sessions Claude Code lancées
dans `C:\Users\chris\IdeaProjects\Documentation` (Quarkus, 3 modules), sans
démarrer `C:\tools\dev` : ses 3 Oracle 12c, MySQL et Keycloak dépassent la VM
Docker (4 Go, 2 CPU) et l'espace libre de C:. Les souvenirs de test étaient
marqués `source_reference = "uam-e2e"` et ont été supprimés ensuite.

| Couture | Scénario | Résultat |
| --- | --- | --- |
| Travail réel | Session Sonnet : consulte la mémoire, explore, `mvn -o -q compile`, enregistre 5 souvenirs du projet | ✅ 5 `HYPOTHESIS` créées ; défaut de provenance (§4.2) |
| Enregistrement | Doublon, secret isolé, 4 secrets, `status`, type inconnu | ✅ fusion, masquage, refus sans écho, deux refus de schéma |
| Recherche | Défaut, hypothèses, type simple et liste, `limit`, autre projet, requête anglaise sur souvenir français | ✅ ; constat : aucun seuil de pertinence (§4.3) |
| Étape humaine | `pending`, `validate`, `reject`, transition invalide, `obsolete` | ✅ le validé sort par défaut (0,93), le rejeté et l'obsolète jamais |
| Import | Sessions du test réimportées, relance | ✅ idempotent, 0 souvenir créé ; fuite trouvée puis corrigée (§4.1) |
| Résilience | Base arrêtée pendant une recherche Claude Code | ✅ erreur claire (hôte, port, base), serveur intact |
| Concurrence | Deux sessions enregistrent le même souvenir en parallèle | ✅ une seule ligne (verrou `pg_advisory_xact_lock`) |

### 4.1 Fuite : secrets après un échappement JSON (corrigé)

Les entrées d'outils sont importées en JSON sérialisé : un retour à la ligne y
devient `\n`, et le `n` se colle au mot suivant. `\npassword=…` et `\nAKIA…`
échappaient donc aux détecteurs ; un JSON imbriqué (prompt cité dans une
commande) double les barres (`\\n`). Le filtre détecte désormais sur une vue
du texte où toute suite de `\` avant `n`, `r`, `t` ou `"` devient un
séparateur de même longueur, puis masque le texte d'origine aux mêmes
positions. Après réimport complet et `VACUUM FULL` : 0 faux secret et 0 clé
connue (`sk-`, `ghp_`, `AKIA`, JWT, PEM, URL à identifiants) en clair.

### 4.2 Provenance absente des souvenirs MCP (corrigé)

Les souvenirs enregistrés par Claude Code n'avaient pas de
`source_session_id` (principe 3). Claude Code transmet `CLAUDE_CODE_SESSION_ID`
(et `CLAUDE_PROJECT_DIR`) aux serveurs MCP qu'il lance, et
`uv run --directory` conserve l'environnement : le serveur l'utilise
désormais, en priorité sur un identifiant fourni par l'agent. Vérifié de bout
en bout : souvenir → session → JSONL du projet Documentation. Les 6 souvenirs
existants ont été complétés à partir des JSONL.

### 4.3 Constats ouverts

1. **Pas de seuil de pertinence.** La recherche renvoie toujours ses meilleurs
   résultats, même hors sujet : « configuration Oracle » renvoie la leçon WSL
   (0,80) quand les bons résultats sont vers 0,87. Les scores e5 sont tassés ;
   un seuil fixe serait fragile. Piste : seuil relatif au meilleur résultat, à
   mesurer sur des souvenirs réels avec T4.
2. **ADR-4 contournable par Bash.** Aucun outil MCP ne valide, mais un agent
   autorisé à lancer des commandes peut exécuter `uv run uam validate`, et
   l'audit enregistre alors le compte système comme s'il s'agissait d'un
   humain. **Atténué** : `~/.claude/settings.json` refuse (`permissions.deny`,
   outils Bash et PowerShell) `uam`, `uv run uam` et
   `uv run --directory <dépôt> uam` suivis de `validate`, `reject` ou
   `obsolete` ; vérifié en session `claude -p` même avec `--allowedTools Bash`.
   Ces règles portent sur des préfixes de commande : une autre forme
   (`python -m`, options dans un autre ordre) passerait encore. La vraie
   garantie reste hors de portée de l'agent (rôle PostgreSQL distinct pour
   la validation, piste V2).
3. **Qualité des souvenirs proposés.** Un des 5 souvenirs réels (`dd7f7c99`,
   « la compilation a réussi le 2026-12-11 ») est un résultat ponctuel, pas une
   connaissance durable : c'est à l'humain de le rejeter au tri.

## 5. Reste à faire pour clôturer la V1

1. **T4 sur des cas réels et risque `fr-en`** : à mesurer quand la base
   contiendra une vingtaine de souvenirs réels validés, avec des requêtes
   françaises sur des souvenirs anglais et inversement. Si le rappel est
   insuffisant, tester MiniLM ou une recherche hybride avant de changer
   l'ADR-2.
2. **T12 réseau coupé** (optionnel) : rejouer `db/r6_smoke.sh` carte réseau
   désactivée.

## 6. Rejouer la recette

```bash
uv sync --extra embeddings
uv run pytest                      # 176 tests
bash db/r1_smoke.sh                # schéma, pgvector, persistance (base temporaire)
bash db/r3_smoke.sh                # import
bash db/r4_smoke.sh                # recherche et sauvegarde, modèle réel
bash db/r5_smoke.sh                # validation humaine
bash db/r6_smoke.sh                # serveur MCP réel (T6, T7, T10)
uv run uam-import --dry-run        # vraies sessions, sans écriture
claude mcp get uam                 # déclaration Claude Code
```
