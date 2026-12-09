from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "dataset"
RESULTS_DIR = ROOT / "results"
CACHE_DIR = ROOT / ".cache"

STRATA = ("en-en", "fr-fr", "fr-en")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_jsonl(path: Path) -> list[dict]:
    records = []
    with path.open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path.name}:{number}: invalid JSON: {exc}") from exc
    return records


def load_dataset() -> tuple[list[dict], list[dict]]:
    episodes = load_jsonl(DATASET_DIR / "episodes.jsonl")
    queries = load_jsonl(DATASET_DIR / "queries.jsonl")
    validate_dataset(episodes, queries)
    return episodes, queries


def validate_dataset(episodes: list[dict], queries: list[dict]) -> dict:
    errors: list[str] = []
    episode_ids = [ep.get("id") for ep in episodes]
    if len(episode_ids) != len(set(episode_ids)):
        errors.append("duplicate episode ids")
    known = set(episode_ids)
    for ep in episodes:
        for field in ("id", "topic", "lang", "text"):
            if not ep.get(field):
                errors.append(f"episode {ep.get('id')}: missing {field}")
        if ep.get("lang") not in {"fr", "en"}:
            errors.append(f"episode {ep.get('id')}: invalid lang {ep.get('lang')}")

    query_ids = [q.get("id") for q in queries]
    if len(query_ids) != len(set(query_ids)):
        errors.append("duplicate query ids")
    for query in queries:
        qid = query.get("id")
        stratum = query.get("stratum")
        if stratum not in STRATA:
            errors.append(f"query {qid}: invalid stratum {stratum}")
        expected_lang = "en" if stratum == "en-en" else "fr"
        if query.get("lang") != expected_lang:
            errors.append(f"query {qid}: lang does not match stratum")
        relevant = query.get("relevant") or {}
        if not relevant:
            errors.append(f"query {qid}: no relevant episodes")
        if not any(grade >= 2 for grade in relevant.values()):
            errors.append(f"query {qid}: no grade-2 gold")
        for episode_id, grade in relevant.items():
            if episode_id not in known:
                errors.append(f"query {qid}: unknown episode {episode_id}")
            if grade not in (0, 1, 2):
                errors.append(f"query {qid}: invalid grade {grade}")

    if errors:
        raise SystemExit("dataset validation failed:\n" + "\n".join(errors))

    strata = {stratum: sum(1 for q in queries if q["stratum"] == stratum) for stratum in STRATA}
    topics = {}
    for ep in episodes:
        topics.setdefault(ep["topic"], {"episodes": 0, "fr": 0, "en": 0})
        topics[ep["topic"]]["episodes"] += 1
        topics[ep["topic"]][ep["lang"]] += 1
    return {
        "episodes": len(episodes),
        "queries": len(queries),
        "strata": strata,
        "topics": topics,
        "episode_langs": {
            "fr": sum(1 for ep in episodes if ep["lang"] == "fr"),
            "en": sum(1 for ep in episodes if ep["lang"] == "en"),
        },
    }


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    return matrix / np.clip(norms, 1e-12, None)


def ranking_metrics(
    scores: np.ndarray,
    episode_ids: list[str],
    relevant: dict[str, int],
    recall_ks: tuple[int, ...] = (1, 3),
    mrr_k: int = 10,
    ndcg_k: int = 10,
) -> dict:
    depth = max(max(recall_ks), mrr_k, ndcg_k)
    order = np.argsort(-scores)[:depth]
    ranked = [episode_ids[index] for index in order]
    gains = [relevant.get(episode_id, 0) for episode_id in ranked]

    metrics: dict[str, float] = {}
    for k in recall_ks:
        metrics[f"recall@{k}"] = 1.0 if any(grade >= 2 for grade in gains[:k]) else 0.0

    reciprocal = 0.0
    for rank, grade in enumerate(gains[:mrr_k], start=1):
        if grade >= 2:
            reciprocal = 1.0 / rank
            break
    metrics[f"mrr@{mrr_k}"] = reciprocal

    dcg = sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(gains[:ndcg_k], start=1))
    ideal_grades = sorted((g for g in relevant.values() if g > 0), reverse=True)[:ndcg_k]
    idcg = sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(ideal_grades, start=1))
    metrics[f"ndcg@{ndcg_k}"] = dcg / idcg if idcg > 0 else 0.0

    metrics["best_gold_rank"] = next(
        (rank for rank, grade in enumerate(gains, start=1) if grade >= 2), None
    )
    return metrics


def bootstrap_ci(values: list[float], samples: int = 1000, seed: int = 0) -> dict:
    array = np.asarray(values, dtype=float)
    if array.size == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0}
    rng = np.random.default_rng(seed)
    means = np.empty(samples, dtype=float)
    for index in range(samples):
        means[index] = rng.choice(array, size=array.size, replace=True).mean()
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {"mean": float(array.mean()), "lo": float(lo), "hi": float(hi), "n": int(array.size)}


def aggregate_metrics(per_query: list[dict], values: list[str]) -> dict:
    return {
        value: bootstrap_ci([row[value] for row in per_query])
        for value in values
        if all(row.get(value) is not None for row in per_query)
    }
