#!/usr/bin/env python
"""Embedding retrieval benchmark for UAM V1.

Parent mode spawns one child process per model so that model load time and
memory are measured in a fresh interpreter with a warm Hugging Face cache.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

BENCH_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("HF_HOME", str(BENCH_ROOT / ".cache" / "hf"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common

MODELS = {
    "e5-small": {
        "id": "intfloat/multilingual-e5-small",
        "prefix": True,
        "pooling": "mean",
        "expected_dim": 384,
    },
    "minilm": {
        "id": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "prefix": False,
        "pooling": "mean",
        "expected_dim": 384,
    },
    "bge-m3": {
        "id": "BAAI/bge-m3",
        "prefix": False,
        "pooling": "cls",
        "expected_dim": 1024,
    },
}

METRIC_NAMES = ("recall@1", "recall@3", "mrr@10", "ndcg@10")


def model_cache_dir(model_id: str) -> Path:
    return Path(os.environ["HF_HOME"]) / "hub" / ("models--" + model_id.replace("/", "--"))


def artifact_bytes(model_id: str) -> int:
    cache = model_cache_dir(model_id)
    if not cache.exists():
        return 0
    # Symlinks are disabled on this Windows host, so snapshot files hold the
    # weights directly while blobs stays empty.
    return sum(path.stat().st_size for path in cache.rglob("*") if path.is_file())


def dataset_tag(episodes_path: Path, queries_path: Path) -> str:
    return (
        common.sha256_file(episodes_path)[:12]
        + "-"
        + common.sha256_file(queries_path)[:12]
    )


def cache_path(model_key: str, tag: str, max_length: int) -> Path:
    return common.CACHE_DIR / "embeddings" / f"{model_key}-{max_length}-{tag}.npz"


def run_child(args: argparse.Namespace) -> None:
    import psutil
    import torch
    from transformers import AutoModel, AutoTokenizer

    torch.set_num_threads(args.threads)
    torch.manual_seed(0)

    config = MODELS[args.model]
    episodes, queries = common.load_dataset()
    episode_texts = [episode["text"] for episode in episodes]
    query_texts = [query["query"] for query in queries]

    def decorate(kind: str, text: str) -> str:
        if not config["prefix"]:
            return text
        return ("query: " if kind == "query" else "passage: ") + text

    warm = model_cache_dir(config["id"]).exists()
    process = psutil.Process()

    load_start = time.perf_counter()
    tokenizer = AutoTokenizer.from_pretrained(config["id"])
    model = AutoModel.from_pretrained(config["id"])
    model.eval()
    load_seconds = time.perf_counter() - load_start
    rss_after_load = process.memory_info().rss

    def encode(texts: list[str], kind: str, batch_size: int) -> np.ndarray:
        vectors = []
        for start in range(0, len(texts), batch_size):
            batch = [decorate(kind, text) for text in texts[start : start + batch_size]]
            encoded = tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=args.max_length,
                return_tensors="pt",
            )
            with torch.inference_mode():
                output = model(**encoded)
            hidden = output.last_hidden_state
            if config["pooling"] == "cls":
                pooled = hidden[:, 0]
            else:
                mask = encoded["attention_mask"].unsqueeze(-1).to(hidden.dtype)
                pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
            pooled = torch.nn.functional.normalize(pooled, p=2, dim=1)
            vectors.append(pooled.cpu().numpy().astype(np.float32))
        return np.vstack(vectors)

    def truncation_counts() -> dict:
        episode_truncated = 0
        query_truncated = 0
        for kind, texts in (("passage", episode_texts), ("query", query_texts)):
            for text in texts:
                ids = tokenizer(decorate(kind, text), add_special_tokens=True)["input_ids"]
                if len(ids) > args.max_length:
                    if kind == "passage":
                        episode_truncated += 1
                    else:
                        query_truncated += 1
        return {
            "episodes": episode_truncated,
            "queries": query_truncated,
            "episode_pct": 100.0 * episode_truncated / max(len(episode_texts), 1),
        }

    tag = dataset_tag(common.DATASET_DIR / "episodes.jsonl", common.DATASET_DIR / "queries.jsonl")
    cached = cache_path(args.model, tag, args.max_length)
    encode_corpus_seconds = 0.0
    embedding_source = "computed"
    if cached.exists() and not args.no_cache:
        payload = np.load(cached)
        episode_embeddings = payload["episode_emb"]
        query_embeddings = payload["query_emb"]
        embedding_source = "cache"
    else:
        encode_start = time.perf_counter()
        episode_embeddings = encode(episode_texts, "passage", args.batch_size)
        encode_corpus_seconds = time.perf_counter() - encode_start
        query_embeddings = encode(query_texts, "query", args.batch_size)
        cached.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            cached,
            episode_emb=episode_embeddings,
            query_emb=query_embeddings,
            meta=np.array(
                json.dumps(
                    {
                        "model": args.model,
                        "model_id": config["id"],
                        "max_length": args.max_length,
                        "prefix": config["prefix"],
                        "pooling": config["pooling"],
                        "dataset_tag": tag,
                    }
                )
            ),
        )

    episode_embeddings = common.l2_normalize(episode_embeddings.astype(np.float32))
    query_embeddings = common.l2_normalize(query_embeddings.astype(np.float32))

    encode(  # warmup
        query_texts[: min(5, len(query_texts))],
        "query",
        1,
    )
    latencies_ms = []
    for text in query_texts:
        started = time.perf_counter()
        encode([text], "query", 1)
        latencies_ms.append((time.perf_counter() - started) * 1000.0)

    rss_after_encode = process.memory_info().rss

    scores = query_embeddings @ episode_embeddings.T
    episode_ids = [episode["id"] for episode in episodes]
    per_query = []
    for index, query in enumerate(queries):
        metrics = common.ranking_metrics(scores[index], episode_ids, query["relevant"])
        per_query.append(
            {
                "id": query["id"],
                "stratum": query["stratum"],
                "topic": query["topic"],
                **metrics,
            }
        )

    def summarize(rows: list[dict]) -> dict:
        summary = common.aggregate_metrics(rows, METRIC_NAMES)
        found = [row for row in rows if row["best_gold_rank"] is not None]
        summary["gold_in_top10_rate"] = {
            "mean": len(found) / max(len(rows), 1),
            "n": len(rows),
        }
        if found:
            summary["best_gold_rank"] = common.bootstrap_ci(
                [float(row["best_gold_rank"]) for row in found]
            )
        return summary

    by_stratum = {
        stratum: summarize([row for row in per_query if row["stratum"] == stratum])
        for stratum in common.STRATA
    }

    result = {
        "model": args.model,
        "model_id": config["id"],
        "dim": int(episode_embeddings.shape[1]),
        "max_length": args.max_length,
        "threads": args.threads,
        "batch_size": args.batch_size,
        "hf_cache_warm": warm,
        "artifact_bytes": artifact_bytes(config["id"]),
        "load_time_s": load_seconds,
        "encode_corpus_s": encode_corpus_seconds,
        "embedding_source": embedding_source,
        "truncation": truncation_counts(),
        "rss_after_load_mb": rss_after_load / (1024 * 1024),
        "rss_after_encode_mb": rss_after_encode / (1024 * 1024),
        "latency_ms": {
            "mean": float(np.mean(latencies_ms)),
            "p50": float(np.percentile(latencies_ms, 50)),
            "p95": float(np.percentile(latencies_ms, 95)),
        },
        "metrics": {"overall": summarize(per_query), "by_stratum": by_stratum},
        "per_query": per_query,
    }
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()


def tfidf_baseline(episodes: list[dict], queries: list[dict]) -> dict:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.preprocessing import normalize

    vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, lowercase=True)
    episode_matrix = vectorizer.fit_transform([episode["text"] for episode in episodes])
    query_matrix = vectorizer.transform([query["query"] for query in queries])
    episode_matrix = normalize(episode_matrix)
    query_matrix = normalize(query_matrix)
    scores = (query_matrix @ episode_matrix.T).toarray()
    episode_ids = [episode["id"] for episode in episodes]

    per_query = []
    hard_negative_above_gold = 0
    graded_queries = 0
    for index, query in enumerate(queries):
        row = common.ranking_metrics(scores[index], episode_ids, query["relevant"])
        order = np.argsort(-scores[index])
        ranks = {episode_ids[position]: rank + 1 for rank, position in enumerate(order)}
        gold = [episode_id for episode_id, grade in query["relevant"].items() if grade >= 2]
        hard_negatives = [episode_id for episode_id, grade in query["relevant"].items() if grade == 1]
        gold_rank = min(ranks[episode_id] for episode_id in gold)
        if hard_negatives:
            graded_queries += 1
            hard_rank = min(ranks[episode_id] for episode_id in hard_negatives)
            if hard_rank < gold_rank:
                hard_negative_above_gold += 1
        per_query.append(
            {
                "id": query["id"],
                "stratum": query["stratum"],
                **row,
            }
        )
    summary = {
        "overall": common.aggregate_metrics(per_query, METRIC_NAMES),
        "by_stratum": {
            stratum: common.aggregate_metrics(
                [row for row in per_query if row["stratum"] == stratum], METRIC_NAMES
            )
            for stratum in common.STRATA
        },
        "per_query": per_query,
        "difficulty_audit": {
            "queries_with_hard_negatives": graded_queries,
            "hard_negative_ranked_above_gold": hard_negative_above_gold,
            "rate": hard_negative_above_gold / max(graded_queries, 1),
        },
    }
    return summary


def collect_env() -> dict:
    import transformers

    return {
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "torch": __import__("torch").__version__,
        "transformers": transformers.__version__,
        "numpy": np.__version__,
        "hf_home": os.environ.get("HF_HOME"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=sorted(MODELS), help=argparse.SUPPRESS)
    parser.add_argument("--models", default="e5-small,minilm")
    parser.add_argument("--include-bge-m3", action="store_true")
    parser.add_argument("--max-length", type=int, default=512)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--out", default=str(common.RESULTS_DIR / "retrieval.json"))
    args = parser.parse_args()

    if args.child:
        run_child(args)
        return

    selected = [name.strip() for name in args.models.split(",") if name.strip()]
    if args.include_bge_m3 and "bge-m3" not in selected:
        selected.append("bge-m3")

    episodes, queries = common.load_dataset()
    stats = common.validate_dataset(episodes, queries)
    dataset_hashes = {
        "episodes_sha256": common.sha256_file(common.DATASET_DIR / "episodes.jsonl"),
        "queries_sha256": common.sha256_file(common.DATASET_DIR / "queries.jsonl"),
    }

    results: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "env": collect_env(),
        "dataset": {"stats": stats, **dataset_hashes},
        "models": {},
    }

    for model_key in selected:
        print(f"[retrieval] {model_key}: starting child process", flush=True)
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--child",
            "--model",
            model_key,
            "--max-length",
            str(args.max_length),
            "--threads",
            str(args.threads),
            "--batch-size",
            str(args.batch_size),
        ]
        if args.no_cache:
            command.append("--no-cache")
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=os.environ.copy(),
        )
        stdout, _ = process.communicate()
        if process.returncode != 0:
            results["models"][model_key] = {
                "model": model_key,
                "status": "failed",
                "error": (stdout or "")[-2000:],
            }
            print(f"[retrieval] {model_key}: FAILED (exit {process.returncode})", flush=True)
            continue
        payload = json.loads(stdout)
        payload["status"] = "ok"
        results["models"][model_key] = payload
        overall = payload["metrics"]["overall"]
        print(
            "[retrieval] {model}: R@1={r1:.3f} R@3={r3:.3f} MRR@10={mrr:.3f} "
            "p95={p95:.1f} ms load={load:.2f} s dim={dim}".format(
                model=model_key,
                r1=overall["recall@1"]["mean"],
                r3=overall["recall@3"]["mean"],
                mrr=overall["mrr@10"]["mean"],
                p95=payload["latency_ms"]["p95"],
                load=payload["load_time_s"],
                dim=payload["dim"],
            ),
            flush=True,
        )

    print("[retrieval] tf-idf baseline", flush=True)
    try:
        results["tfidf_baseline"] = tfidf_baseline(episodes, queries)
    except Exception as exc:  # pragma: no cover - optional dependency
        results["tfidf_baseline"] = {"status": "failed", "error": repr(exc)}
        print(f"[retrieval] tf-idf baseline failed: {exc!r}", flush=True)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[retrieval] wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
