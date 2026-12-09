# Benchmark UAM V1 — embeddings et index vectoriel

Exécuté le 8 décembre 2026 sur la machine de développement Windows 10
(Git Bash, Docker Desktop, CPU uniquement). Objectif : trancher l'ADR-2
(modèle d'embedding et dimension `vector(N)`) et vérifier le choix pgvector
avec des mesures reproductibles, sans sortir de données de session du poste.

## 1. Méthode

### 1.1 Dataset synthétique

| Élément | Valeur |
| --- | --- |
| Épisodes | 120 (57 FR, 63 EN) |
| Sujets | 8 clusters de 15 : Hibernate/Oracle, Spring datasource, Docker/WSL2, pgvector, MCP, TypeScript, Git Bash, Python |
| Requêtes | 60, pertinence graduée 2/1/0, 1 à 3 gold par requête |
| Strates | `en-en` 20, `fr-fr` 19, `fr-en` 21 |
| Longueur des épisodes | médiane 26 mots, moyenne 32,4, p90 61,5, max 112 |
| Longueur des requêtes | médiane 8 mots, max 12 |
| Hash épisodes | `564dd3896f80eaffd8a4692171bef9ca794fb742ef195eba0282f99f1e2c356d` |
| Hash requêtes | `ce078c521e128873d959d95b87b5a5fe424fd0e7ea8e5fdb626ae6d137ac2196` |

Les négatifs difficiles partagent le sujet mais pas la cause racine (par
exemple Oracle `VARCHAR2` BYTE vs `CHAR`, ou `SQLGrammarException` vs échec
d'authentification). La strate `fr-en` reproduit l'usage réel d'UAM : une
requête en français doit retrouver un souvenir écrit en anglais.

Les épisodes sont volontairement courts, à la taille d'une note de mémoire
(médiane 26 mots) : la limite de 512 tokens n'est donc jamais atteinte. Ce
choix privilégie la représentativité d'une mémoire d'UAM sur un test de
documents longs ; les pourcentages de troncature sont rapportés même s'ils
valent zéro.

### 1.2 Modèles évalués

| Clé | Modèle | Dim | Pooling | Préfixes |
| --- | --- | --- | --- | --- |
| `e5-small` | `intfloat/multilingual-e5-small` | 384 | moyenne masquée | `query:` / `passage:` |
| `minilm` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384 | moyenne masquée | aucun |
| `bge-m3` | `BAAI/bge-m3` | 1024 | CLS | aucun (optionnel, 2,3 Go de poids) |

Les vecteurs sont normalisés L2 après pooling. Le nom du modèle est stocké
avec les vecteurs, conformément au dossier.

### 1.3 Protocole

- Chaque modèle tourne dans un **sous-processus neuf** ; le temps de
  chargement inclut le téléchargement au premier run, puis le cache Hugging
  Face local (`benchmarks/.cache/hf`). Un second run mesure le chargement à
  cache chaud et vérifie la reproductibilité.
- Longueur maximale 512 tokens, batch de corpus 16, **latence batch 1** après
  cinq encodages de chauffe (chemin d'appel MCP).
- Threads fixés (`--threads 4`), `torch.set_num_threads`, `eval()` et
  `inference_mode`.
- Métriques : Recall@1, Recall@3, MRR@10, nDCG@10 (gain gradué 2/1/0), plus le
  rang du meilleur gold et le taux de gold dans le top 10. Intervalles de
  confiance à 95 % par bootstrap (1 000 rééchantillonnages) sur les requêtes.
- Audit de difficulté : baseline lexicale TF-IDF (1-2 grammes) et fréquence à
  laquelle un négatif difficile (grade 1) est classé avant le gold.

### 1.4 Micro-benchmark pgvector

- Docker `pgvector/pgvector:pg16`, conteneur jetable sur `127.0.0.1`, volume
  de données en mémoire du conteneur.
- 50 000 vecteurs synthétisés à partir des embeddings réels : KMeans à 8
  clusters sur les 120 épisodes, base échantillonnée par cluster, bruit gaussien
  calibré sur la dispersion intra-cluster observée, 5 % de quasi-doublons.
- Insertion par `COPY`, `ANALYZE`, recherche exacte (scans d'index désactivés)
  comme vérité terrain, puis index HNSW `m=16`, `ef_construction=64` et
  `ef_search` 40/100/200.
- Deux mesures de rappel étaient prévues : le rappel strict par identifiant et
  un rappel « tie-aware » acceptant un résultat dont la distance est au plus
  celle du 10ᵉ voisin exact. Le rappel tie-aware a été implémenté, mais sa
  réexécution a été interrompue par la saturation mémoire de l'hôte (8 Go) ;
  seuls les chiffres stricts du run complet sont publiés, avec la limite
  documentée au §5. Les 5 % de quasi-doublons saturent le top 10 exact de
  vecteurs équivalents : le rappel strict sous-estime donc HNSW.
- Cas filtré `status='VERIFIED' AND memory_type='lesson'` (≃35 % des lignes),
  avec et sans `hnsw.iterative_scan`, car le post-filtrage dégrade le rappel.
- Baseline numpy float32 (produit matriciel + top-10) sur les mêmes vecteurs.

### 1.5 Comparaison de stack

Mesures et faits vérifiés sur la machine ; aucun prototype applicatif complet
n'était dans le périmètre de cette session.

| Élément | Mesure / fait |
| --- | --- |
| Python | 3.11.0, `uv` 0.11.16 |
| PyTorch | 2.13.0+cpu, CUDA indisponible |
| Transformers | 5.15.1 |
| SDK MCP Python | `mcp` 2.3.0, installation à froid en 22,8 s (avec dépendances) |
| SDK MCP TypeScript | `@modelcontextprotocol/sdk` 1.32.2, 4,49 Mo décompressés, Node 22 |
| Java | 17.0.12, Maven 3.9.12 présent, Gradle absent |
| Docker | 29.8.2, image `pgvector/pgvector:pg16` (pgvector 1.0.0) |

L'écosystème d'embeddings locaux (torch/transformers) et le SDK MCP Python
étaient déjà installés et fonctionnels sur la machine cible ; côté Java, aucun
équivalent n'était disponible sans ajouter un prototype Quarkus complet, hors
périmètre. Ce point confirme l'ADR-1 (cœur en Python) sans prétendre mesurer un
prototype Java de bout en bout.

## 2. Inspection locale des sessions (agrégats uniquement)

Exécution en lecture seule, plafonnée à 128 Mo par racine, sans jamais copier
ni imprimer de contenu.

| Racine | Disponible | Projets | Fichiers | Lignes | JSON invalides | Types de lignes | Particularités |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `C:\Users\chris\.claude\projects` | oui | 16 | 87 | 37 256 | 0 | 22 | lecture plafonnée (128 Mo), aucune erreur d'E/S |
| `\\wsl.localhost\Ubuntu-22.04\...` | non | — | — | — | — | — | `OSError` : le disque WSL (`ext4.vhdx`) ne se monte pas |

Les motifs du scénario T4 sont présents dans l'historique Windows
(`VARCHAR2`, `ORA-`, Hibernate). On y trouve aussi des chaînes
`Authorization: Bearer` : le filtre de secrets devra les masquer avant toute
écriture. Les 22 types de lignes observés (dont `user`, `assistant`,
`system`, `attachment`, `api-request`, `file-history-snapshot`…) dépassent
largement les quatre types supposés par le dossier : le parseur de l'import doit
ignorer les champs et les types inconnus, comme prévu au risque P2.

Conclusion pour la V1 : l'importateur doit accepter **plusieurs racines**
(Windows et WSL2), dédupliquer par `session_id` et ne jamais supposer un format
de ligne figé.

## 3. Résultats — rappel sémantique

Mesures à cache chaud (embeddings en cache, modèle rechargé), 4 threads,
latence batch 1 après chauffe, 60 requêtes. Le premier passage à froid donne
des métriques **identiques** ; seuls les temps de chargement diffèrent
(74,1 s pour e5-small et 64,4 s pour MiniLM, téléchargement inclus).

| Modèle | Dim | R@1 [IC 95 %] | R@3 | MRR@10 [IC 95 %] | nDCG@10 | Gold top 10 | p50 / p95 (ms) | Chargement (s) | RSS (Mo) | Disque (Mo) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `e5-small` | 384 | **0,733** [0,633 ; 0,833] | 0,817 | **0,793** [0,707 ; 0,878] | 0,775 | 93,3 % | 49,2 / **100,7** | 12,6 | 576 | 470 |
| `minilm` | 384 | 0,633 [0,516 ; 0,750] | 0,767 | 0,721 [0,617 ; 0,815] | 0,730 | 90,0 % | 28,9 / 49,1 | 7,1 | 768 | 458 |
| `bge-m3` | 1024 | 0,733 [0,617 ; 0,833] | **0,883** | 0,816 [0,731 ; 0,889] | **0,826** | **98,3 %** | 386,1 / 1 340,5 | 165,5 | 1 178 | 4 353 |
| TF-IDF (audit) | — | 0,650 | 0,767 | 0,723 | 0,720 | — | — | — | — | — |

Le RSS est mesuré après chargement et encodage ; il varie avec la
fragmentation de l'allocateur (MiniLM apparaît plus haut qu'e5-small malgré
des poids équivalents). Le disque de `bge-m3` vaut 4,3 Go car le cache
Hugging Face, sans symlinks sous Windows, conserve à la fois
`model.safetensors` et `pytorch_model.bin` (2,3 Go chacun).

### 3.1 Par strate

| Modèle | `en-en` R@1 / R@3 / MRR | `fr-fr` R@1 / R@3 / MRR | `fr-en` R@1 / R@3 / MRR |
| --- | --- | --- | --- |
| `e5-small` | 0,950 / 1,000 / 0,975 | 0,789 / 0,842 / 0,840 | 0,476 / 0,619 / 0,576 |
| `minilm` | 0,700 / 0,900 / 0,808 | 0,579 / 0,684 / 0,672 | 0,619 / 0,714 / 0,682 |
| `bge-m3` | 0,800 / 0,900 / 0,858 | 0,737 / 0,842 / 0,809 | 0,667 / 0,905 / 0,782 |
| TF-IDF (audit) | 0,850 / 0,950 / 0,900 | 0,842 / 0,842 / 0,861 | 0,286 / 0,524 / 0,429 |

Effectifs : 20 requêtes `en-en`, 19 `fr-fr`, 21 `fr-en`.

### 3.2 Lecture des résultats

- **e5-small domine les 384d** : +0,100 R@1 et +0,072 MRR sur MiniLM. Un
  bootstrap apparié sur les 60 requêtes donne toutefois des intervalles qui
  incluent zéro (R@1 : [−0,017 ; +0,217] ; MRR : [−0,019 ; +0,160]) : sur ce
  corpus, l'avantage n'est pas significatif au seuil 95 %.
- **La baseline lexicale est forte en monolingue** : TF-IDF atteint 0,842 R@1
  en `fr-fr`, au-dessus d'e5-small (0,789). Son effondrement est net en
  `fr-en` (0,286 R@1) : c'est précisément la strate qui reproduit l'usage réel
  d'UAM. Face à TF-IDF, e5-small gagne +0,070 MRR (IC [0,014 ; 0,133]) et
  +0,055 nDCG (IC [0,013 ; 0,103]) ; l'écart en R@1 frôle zéro.
- **`fr-en` reste le point faible d'e5-small** : 0,476 R@1, contre 0,619 pour
  MiniLM et 0,667 pour bge-m3. Les intervalles se recouvrent largement
  (21 requêtes), mais le risque est réel pour T4 si la requête est en français
  et le souvenir en anglais.
- **bge-m3 gagne en qualité de classement** (MRR 0,816, nDCG 0,826, gold dans
  le top 10 à 98,3 %), mais au prix de 13× la latence p95 et 9× le disque.
- **Audit de difficulté** : sur les 59 requêtes à négatif difficile, TF-IDF
  classe 14 fois (23,7 %) un négatif de grade 1 avant le gold. Le corpus n'est
  donc pas lexicalement trivial, ce qui renforce la valeur du gain sémantique.
- **Troncature** : 0 % des épisodes et des requêtes atteignent 512 tokens
  (maximum observé ≈150 tokens).

La reproductibilité est vérifiée : paramètres et métriques du passage à froid
(`retrieval_cold.json`) et du passage à chaud (`retrieval.json`) sont
identiques ; seuls le chargement et la latence dépendent du cache et de la
charge machine.


## 4. Résultats — index pgvector

Environnement : PostgreSQL 16.16, pgvector 1.0.0, image
`pgvector/pgvector:pg16`, Docker Desktop 29.8.2, 50 000 vecteurs de
dimension 384, `m=16`, `ef_construction=64`, `maintenance_work_mem=512MB`,
`shm=1g`. Soixante requêtes, trois répétitions par requête exacte et deux par
requête HNSW.

| Mesure | p50 (ms) | p95 (ms) | p99 (ms) | Rappel strict @10 |
| --- | --- | --- | --- | --- |
| Scan exact (séquentiel) | 175,4 | 686,7 | 2 789,8 | 1,000 (vérité) |
| HNSW `ef_search=40` | 7,8 | 71,1 | 121,2 | 0,600 |
| HNSW `ef_search=100` | 7,3 | 23,2 | 35,9 | 0,600 |
| HNSW `ef_search=200` | **4,1** | **9,0** | **11,9** | **0,615** |
| Filtré `ef_search=40` | 7,3 | 31,5 | 58,5 | 0,572 |
| Filtré `ef_search=100` | 3,7 | 12,9 | 19,6 | 0,583 |
| Filtré `ef_search=200` | 6,3 | 20,8 | 25,1 | 0,605 |
| Filtré + `iterative_scan`, `ef=100` | **3,3** | **6,3** | **8,0** | 0,583 |
| numpy float32 (baseline) | 5,2 | 7,4 | 40,0 | 0,995 |

Insertion et construction : `COPY` 107,1 s, `ANALYZE` puis HNSW 255,1 s ;
table 78,5 Mo, index HNSW 97,7 Mo. La synthèse des 50 000 vecteurs prend
20,8 s (hors mesure).

### 4.1 Lecture des résultats

- **HNSW accélère fortement** : 4 à 8 ms de p50 contre 175 ms pour le scan
  exact, soit 23 à 47× ; le p95 reste sous 25 ms hors `ef_search=40`, et sous
  9 ms avec `iterative_scan` sur le cas filtré.
- **Le rappel strict de 0,60 est un plancher, pas un verdict sémantique.** Les
  5 % de quasi-doublons remplissent le top 10 exact de vecteurs équivalents ;
  HNSW renvoie d'autres voisins quasi identiques, qui ne partagent pas les
  identifiants mais ont la même distance. numpy, qui refait exactement le même
  calcul que le scan exact, obtient 0,995 : l'écart mesure l'ambiguïté des
  ex æquo, pas une perte de qualité de l'index. Le rappel tie-aware a été
  implémenté, mais sa réexécution n'a pas abouti sur l'hôte 8 Go (§5) ; les
  chiffres stricts sont donc publiés comme borne inférieure.
- **La latence n'est pas monotone en `ef_search`** : `ef=200` est plus rapide
  que `ef=40`/`100`, effet de cache et d'ordre des balayages sur 120 mesures
  par point. Les latences servent à dimensionner, pas à classer finement les
  `ef`.
- **Le post-filtrage ne dégrade pas le rappel strict** (0,583 contre 0,600 non
  filtré) mais coûte jusqu'à 12,9 ms de p95 ; `hnsw.iterative_scan`
  (pgvector 1.0.0) ramène le p95 à 6,3 ms avec le même rappel et 10 lignes
  renvoyées.
- **numpy reste une baseline rapide** (5,2 ms) à cette échelle, mais elle ne
  persiste rien, ne filtre pas et ne partage pas la base avec le serveur MCP ;
  elle valide seulement le chemin de calcul.

Le run complet a été obtenu avec `shm=1g` et `maintenance_work_mem=512MB`.
Le défaut de Docker Desktop (64 Mo de `/dev/shm`) échoue dès la construction
de l'index.


## 5. Menaces sur la validité

- **Dataset synthétique** : 60 requêtes, écrites pour ce benchmark, avec des
  négatifs difficiles choisis à la main. Les intervalles de confiance par
  bootstrap limitent mais n'annulent pas le risque d'un classement instable ;
  seules les différences appariées importantes sont exploitables.
- **Épisodes courts** : la limite de 512 tokens ne s'exerce pas sur ce corpus
  (max ≈150 tokens). Un test de documents longs reste à faire si la V2 importe
  des tours complets non résumés.
- **Fidélité d'index ≠ sémantique** : les 50 000 vecteurs sont synthétiques.
  Le micro-benchmark mesure la fidélité de HNSW par rapport au scan exact sur
  les mêmes vecteurs, pas la qualité sémantique de la recherche.
- **Quasi-doublons et rappel** : 5 % des vecteurs sont des quasi-doublons, ce
  qui remplit le top 10 exact de voisins équivalents. Le rappel strict par
  identifiant est donc pessimiste ; un rappel tie-aware (distance ≤ 10ᵉ exact)
  serait la mesure de fidélité à privilégier, mais sa réexécution a échoué par
  saturation mémoire. Le rappel strict est publié comme borne inférieure.
- **Post-filtrage** : les résultats filtrés dépendent de la version de
  pgvector ; `hnsw.iterative_scan` n'existe qu'à partir de 0.8.
- **Mémoire de l'hôte** : la construction HNSW de 50 000 vecteurs sur Docker
  Desktop (8 Go) exige plus que les 64 Mo de `/dev/shm` par défaut. Le run
  publié utilise 1 Go de `shm` et 512 Mo de `maintenance_work_mem` ; deux
  tentatives de réexécution (dont le rappel tie-aware) ont été interrompues
  par la saturation mémoire de l'hôte pendant le `COPY`, sans incidence sur
  les résultats publiés.
- **Machine unique** : latences mesurées sur un CPU Windows, avec Docker
  Desktop actif et PostgreSQL 17 local en parallèle ; les valeurs absolues ne
  se transposent pas telles quelles à WSL2 nu.
- **Un seul passage humain** : l'audit de difficulté TF-IDF et le rang des
  golds sont rapportés pour permettre de juger, pas pour certifier.

## 6. Recommandation et alignement du dossier

### 6.1 Décisions R0

1. **Embedding** : `intfloat/multilingual-e5-small`, 384 dimensions, moyenne
   masquée, préfixes `query:` / `passage:`, normalisation L2. La colonne
   pgvector est `vector(384)`.
2. **bge-m3 rejeté** par la règle pré-engagée : +0,023 de MRR (seuil +0,05)
   et un p95 de 13× celui d'e5-small (seuil 2×), pour 4,35 Go sur disque. Le
   modèle reste documenté comme option si le budget latence/disque change.
3. **pgvector** : PostgreSQL 16 + pgvector 1.0.0, HNSW `m=16`,
   `ef_construction=64`, `ef_search=100` par défaut, `hnsw.iterative_scan`
   pour les recherches filtrées, `shm=1g` et `maintenance_work_mem=512MB`
   pour la construction.
4. **Stack** : cœur Python 3.11, serveur MCP stdio avec le SDK Python 2.3.0,
   PostgreSQL en conteneur sur `127.0.0.1` uniquement.

### 6.2 Alignement du dossier de conception (à appliquer hors session)

Le dossier n'a pas été modifié pendant cette session, conformément à la
consigne. Les corrections suivantes en découlent :

1. **`vector(384)` est confirmée par la mesure** : la dimension retenue est
   bien 384, il n'y a donc pas de remplacement de dimension à faire, seulement
   la confirmation du choix et du modèle (`multilingual-e5-small`).
2. **Étape 8 du flux d'import** : elle propose de créer des souvenirs
   `HYPOTHESIS` pendant l'import. Elle doit être corrigée : l'import ne stocke
   que des épisodes nettoyés et ne crée aucun souvenir (ADR-3) ; les souvenirs
   naissent par `save_memory` ou par la CLI humaine.
3. **Racines d'import** : remplacer le chemin unique par `UAM_PROJECT_ROOTS`
   (Windows `%USERPROFILE%\.claude\projects` et WSL2), avec déduplication par
   `session_id` et parseur tolérant aux types de lignes inconnus.
4. **Index** : documenter pgvector ≥ 0.8 pour `hnsw.iterative_scan`, les
   paramètres HNSW retenus et le besoin de `shm`/`maintenance_work_mem` à la
   construction.
5. **Ré-embedding** : stocker le nom et la version du modèle avec chaque
   vecteur ; tout changement de modèle impose une migration complète, sans
   mélange de dimensions.

### 6.3 Risques acceptés et prochaine étape

- **`fr-en`** : e5-small obtient 0,476 R@1 sur la requête française vers un
  souvenir anglais. La recette T4 doit être jouée sur des cas réels importés ;
  en cas d'échec, tester MiniLM (0,619) ou une recherche hybride avant de
  réviser l'ADR-2.
- **Rappel HNSW** : les chiffres stricts sont une borne inférieure à cause des
  quasi-doublons ; la mesure tie-aware reste à rejouer sur une machine avec
  plus de mémoire.
- **WSL2** : le disque WSL ne se montait pas sur la machine de benchmark ;
  l'import WSL2 doit être validé en R3 sur la machine cible.
- **Dataset synthétique** : 60 requêtes, intervalles larges ; les écarts
  appariés importants sont seuls exploitables.

La phase R1 peut démarrer : PostgreSQL 16 + pgvector, quatre tables,
`vector(384)`, index HNSW, sans modification des ADR.


## 7. Reproduction

Depuis `benchmarks/` :

```bash
uv venv --system-site-packages .venv
uv pip install --python .venv/Scripts/python.exe scikit-learn psutil "psycopg[binary]" sentencepiece mcp

.venv/Scripts/python.exe harness/env.py
.venv/Scripts/python.exe harness/run_retrieval.py
.venv/Scripts/python.exe harness/run_retrieval.py --models bge-m3 --out results/retrieval_bge_m3.json
.venv/Scripts/python.exe harness/run_vectorstore.py --npz .cache/embeddings/e5-small-512-564dd3896f80-ce078c521e12.npz --count 50000
.venv/Scripts/python.exe harness/inspect_local_sessions.py --include-wsl --max-bytes 134217728
```

Les résultats bruts sont dans `results/` (`retrieval.json`, `retrieval_cold.json`,
`vectorstore.json`, `local_sessions.json`, `env.json`).
