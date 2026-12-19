# UAM — mémoire locale pour Claude Code

UAM donne à Claude Code une mémoire d'expérience persistante, construite à
partir de ses propres sessions et hébergée entièrement sur ton poste. Claude
Code peut y chercher des leçons, des décisions et des procédures passées, et en
proposer de nouvelles ; seul un humain décide de ce qui devient un souvenir
fiable.

- **Tout reste local** : PostgreSQL écoute sur `127.0.0.1`, le serveur MCP
  passe par stdio, le modèle d'embedding tourne hors ligne.
- **Les secrets sont filtrés avant tout stockage** : remplacés par
  `[REDACTED:type]`, ou l'événement est exclu s'il en contient trop.
- **Une hypothèse n'est jamais un fait** : tout souvenir proposé par l'agent
  naît en `HYPOTHESIS` ; seul `uam validate`, hors de Claude Code, le passe en
  `VERIFIED`.

## Fonctionnement

```
sessions Claude Code (~/.claude/projects/*.jsonl, Windows et WSL2)
        │  uam-import : filtre des secrets, un épisode par tour
        ▼
PostgreSQL + pgvector (127.0.0.1:5434)
        ▲                                  ▲
        │ save_memory → HYPOTHESIS         │ uam validate / reject / obsolete
        │ search_memory ← VERIFIED         │ (humain, hors MCP)
        │                                  │
   Claude Code (serveur MCP uam)        toi, dans un terminal
```

Statuts d'un souvenir :

| Statut | Sens | Renvoyé par `search_memory` |
| --- | --- | --- |
| `HYPOTHESIS` | Proposé par l'agent, non vérifié | Seulement avec `include_hypotheses`, et étiqueté |
| `VERIFIED` | Validé par un humain, avec la méthode et la date | Oui |
| `OBSOLETE` | Rejeté ou devenu faux | Jamais |

## Prérequis

| Élément | Version |
| --- | --- |
| Python | 3.11 |
| [uv](https://docs.astral.sh/uv/) | 0.11 ou plus récent |
| Docker | Docker Desktop (Windows) ou Docker Engine + Compose (Linux, WSL2) |
| Claude Code | avec la commande `claude` |
| Disque | ~3 Go (torch, modèle e5-small de 470 Mo, image PostgreSQL) |
| Réseau | uniquement pendant l'installation |

Sous Windows, lance les commandes ci-dessous depuis Git Bash.

## Installation

```bash
# 1. Récupérer le code
git clone https://github.com/simonet85/uam-claude.git
cd uam-claude

# 2. Configurer : copier le modèle, puis remplacer POSTGRES_PASSWORD dans .env
cp .env.example .env

# 3. Démarrer PostgreSQL et créer le schéma
docker compose up -d --wait db
bash db/apply_migrations.sh

# 4. Installer les dépendances, torch compris
uv sync --extra embeddings

# 5. Télécharger le modèle d'embedding, une seule fois (~470 Mo)
export HF_HOME="$PWD/benchmarks/.cache/hf"
HF_HUB_OFFLINE=0 uv run --extra embeddings python -c \
  "from uam.embeddings import E5SmallEmbedder; E5SmallEmbedder().embed_query('test')"

# 6. Vérifier
uv run pytest
bash db/r6_smoke.sh        # serveur MCP réel sur une base temporaire (~3 min)
```

### Déclarer le serveur dans Claude Code

Remplace `<dépôt>` par le chemin absolu du dépôt (par exemple
`C:/Users/moi/uam-claude`) :

```bash
claude mcp add --scope user uam \
  -e HF_HOME=<dépôt>/benchmarks/.cache/hf \
  -- uv run --directory <dépôt> --offline --frozen --extra embeddings uam-mcp

claude mcp get uam
```

- `--scope user` rend la mémoire disponible dans tous tes projets ;
  `--scope project` la limite au projet courant.
- Le nom `uam` doit précéder `-e` : l'option est variadique et avalerait le
  nom.
- `--offline --frozen` empêche `uv` de toucher au réseau : après l'étape 5,
  tout fonctionne hors connexion.
- Le mot de passe PostgreSQL est lu dans `.env` à la racine du dépôt ; il
  n'apparaît jamais dans la configuration de Claude Code.

Au démarrage, le serveur se connecte en quelques secondes et charge le modèle
en arrière-plan (20 à 90 s à froid).

## Utilisation

### 1. Importer tes sessions

```bash
uv run uam-import --dry-run    # ce qui serait importé, sans rien écrire
uv run uam-import              # import réel
```

L'import est idempotent : relancé, il ne lit que les nouvelles lignes. Il ne
crée aucun souvenir ; il prépare les épisodes (un par tour d'échange), après
filtrage des secrets. Il n'est pas automatique : relance-le quand tu veux.

### 2. Dans Claude Code

Deux outils sont disponibles :

- **`search_memory`** : recherche sémantique (français ou anglais) parmi les
  souvenirs `VERIFIED`. Options : `limit` (5 par défaut, 20 au plus),
  `memory_type`, `include_hypotheses`.
- **`save_memory`** : enregistre une leçon, un fait, une décision ou une
  procédure comme `HYPOTHESIS`. Un contenu quasi identique est fusionné au
  lieu d'être dupliqué.

Tu peux le demander explicitement, par exemple : « cherche dans la mémoire uam
comment on a réglé le mapping VARCHAR2 », ou « enregistre cette leçon dans
uam ».

Types de souvenirs : `FACT`, `PREFERENCE`, `DECISION`, `LESSON`,
`PROCEDURE`, `TECHNICAL_CONTEXT`, `TASK_CONTEXT`.

### 3. Trier les hypothèses

C'est l'étape humaine ; aucun de ces outils n'est exposé à l'agent.

Depuis le dossier du dépôt uam :

```bash
uv run uam pending                                    # ce qui attend une décision
uv run uam pending --full                             # contenu entier
uv run uam pending --json                             # tous les champs (session, dates…)
uv run uam validate <id> --method "comment vérifié"   # HYPOTHESIS -> VERIFIED
uv run uam reject <id>                                # HYPOTHESIS -> OBSOLETE
uv run uam obsolete <id>                              # VERIFIED -> OBSOLETE
```

Depuis un autre dossier (par exemple le projet sur lequel vous travaillez),
indiquez où est le dépôt avec `--directory` :

```powershell
uv run --directory C:\chemin\vers\uam uam pending
uv run --directory C:\chemin\vers\uam uam validate 4e858f92 --method "relu application.properties"
uv run --directory C:\chemin\vers\uam uam reject dd7f7c99
```

`pending` affiche un tableau : identifiant court, type, confiance, début du
contenu et source. Les commandes acceptent l'identifiant court ou tout préfixe
unique d'au moins 4 caractères ; un préfixe ambigu est refusé.

Pour ne pas retaper le chemin à chaque fois, ajoutez une fonction à votre
profil PowerShell (`notepad $PROFILE`) :

```powershell
function uam { uv run --directory C:\chemin\vers\uam uam @args }
```

Sous Linux ou macOS, l'équivalent dans `~/.bashrc` ou `~/.zshrc` :

```bash
alias uam='uv run --directory ~/chemin/vers/uam uam'
```

Ensuite, dans un nouveau terminal, `uam pending` et `uam reject <id>`
marchent depuis n'importe quel dossier.

Chaque décision enregistre qui l'a prise (`--by`, sinon `UAM_VALIDATED_BY`,
sinon le compte système), la méthode et la date. `--json` donne une sortie
pour les scripts.

Un agent qui a le droit de lancer des commandes pourrait taper ces commandes
lui-même. Pour l'en empêcher, ajoutez à `~/.claude/settings.json` :

```json
{
  "permissions": {
    "deny": [
      "Bash(uv run uam validate:*)", "Bash(uv run uam reject:*)",
      "Bash(uv run uam obsolete:*)", "Bash(uam validate:*)",
      "Bash(uam reject:*)", "Bash(uam obsolete:*)"
    ]
  }
}
```

Ajoutez les mêmes règles avec `PowerShell(...)` sous Windows et avec
`uv run --directory <dépôt> uam …` si vous lancez uam ainsi. Ce sont des
filtres par préfixe : ils arrêtent l'usage courant, pas un agent déterminé
(`specs/recette.md` §4.3).

## Configuration

Variables lues dans `.env` (à la racine du dépôt) ou dans l'environnement :

| Variable | Rôle | Défaut |
| --- | --- | --- |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Base PostgreSQL | `uam`, `uam`, à définir |
| `UAM_DB_PORT` | Port publié sur `127.0.0.1` | `5434` |
| `UAM_DATABASE_URL` | URL complète ; prime sur les variables ci-dessus | — |
| `UAM_PROJECT_ROOTS` | Dossiers de sessions, séparés par `;` (Windows) ou `:` (Linux) | `~/.claude/projects` + WSL2 |
| `UAM_WSL_DISTRO` | Distributions WSL2 à parcourir (séparées par `,`) | `Ubuntu-22.04` |
| `UAM_WINDOWS_USER` | Sous Linux/WSL2, utilisateur Windows de `/mnt/c/Users/…` | `USERNAME` ou `USER` |
| `UAM_VALIDATED_BY` | Nom enregistré par `uam validate` | compte système |
| `HF_HOME` | Cache du modèle d'embedding | cache Hugging Face par défaut |
| `UAM_LOG_LEVEL` | Niveau des logs du serveur (sur `stderr`) | `INFO` |
| `UAM_MCP_WARMUP` | `0` pour ne pas précharger le modèle au démarrage | `1` |
| `UAM_AGENT` | Nom de l'agent client du serveur MCP (`gemini`, `qoder`…), journalisé et préfixe de la provenance sans `CLAUDE_CODE_SESSION_ID` (ADR-8) | — |

La mémoire reste sur chaque machine : une nouvelle installation part d'une base
vide.

## Tests

```bash
uv run pytest              # tests unitaires et d'intégration
bash db/r1_smoke.sh        # schéma, pgvector, persistance après redémarrage
bash db/r3_smoke.sh        # import
bash db/r4_smoke.sh        # recherche et sauvegarde avec le vrai modèle
bash db/r5_smoke.sh        # validation humaine
bash db/r6_smoke.sh        # serveur MCP réel
```

Les smokes nécessitent Docker. Chacun travaille sur une base temporaire et ne
touche jamais à ta base `uam`.

## Organisation du dépôt

| Chemin | Contenu |
| --- | --- |
| `src/uam/` | Code : filtre de secrets, importateur, recherche, CLI, serveur MCP |
| `tests/` | Tests pytest |
| `db/` | Migrations SQL et scripts de smoke |
| `specs/` | Constitution (`mission.md`), roadmap, choix techniques, recette |
| `benchmarks/` | Benchmark ayant fixé le modèle et la dimension des vecteurs |
| `CONSIGNES.md` | Règles et état du projet pour reprendre le travail |

## État

V1 (phases R0 à R7) : import, filtre de secrets, recherche, validation humaine
et serveur MCP livrés ; recette détaillée dans
[`specs/recette.md`](specs/recette.md). Reste à mesurer la recherche sur des
souvenirs réels, notamment entre français et anglais.
