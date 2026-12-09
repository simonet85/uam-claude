#!/usr/bin/env python
"""pgvector index-fidelity micro-benchmark on synthetic UAM-like vectors.

Starts Docker Desktop if needed, runs a disposable pgvector/pgvector:pg16
container, inserts N cluster-derived vectors, and compares exact scan,
HNSW (ef_search sweep), filtered HNSW and a numpy float32 baseline.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BENCH_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common

CONTAINER = "uam-bench-pg"
IMAGE = "pgvector/pgvector:pg16"
PORT = 55432
PASSWORD = "uam_bench_local"
DATABASE = "uam_bench"


def run(command: list[str], timeout: float = 600, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=check,
    )


def docker_ready() -> bool:
    try:
        return run(["docker", "info"], timeout=15, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def start_docker_desktop(timeout: float = 300) -> tuple[bool, str]:
    if docker_ready():
        return True, "docker daemon already running"
    candidates = [
        Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Docker" / "Docker Desktop.exe",
    ]
    launched = None
    for candidate in candidates:
        if candidate.exists():
            subprocess.Popen([str(candidate)], close_fds=True)
            launched = str(candidate)
            break
    if launched is None:
        return False, "Docker Desktop executable not found"

    started = time.time()
    while time.time() - started < timeout:
        if docker_ready():
            return True, f"started Docker Desktop ({launched}) in {time.time() - started:.0f}s"
        time.sleep(5)
    return False, f"Docker daemon not ready after {timeout:.0f}s (launched {launched})"


def wait_for_postgres(conninfo: str, timeout: float = 180) -> bool:
    import psycopg

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with psycopg.connect(conninfo, connect_timeout=3):
                return True
        except Exception:
            time.sleep(2)
    return False


def vector_literal(vector) -> str:
    return "[" + ",".join(f"{value:.6f}" for value in vector) + "]"


def synthesize(episode_emb, count: int, seed: int = 0):
    import numpy as np
    from sklearn.cluster import KMeans

    rng = np.random.default_rng(seed)
    dim = episode_emb.shape[1]
    n_clusters = min(8, len(episode_emb))
    labels = KMeans(n_clusters=n_clusters, n_init=5, random_state=0).fit_predict(episode_emb)

    scales = {}
    members = {}
    for cluster in range(n_clusters):
        indices = np.where(labels == cluster)[0]
        members[cluster] = indices if len(indices) else np.arange(len(episode_emb))
        subset = episode_emb[members[cluster]]
        spread = float(np.mean(np.std(subset, axis=0))) if len(subset) > 1 else 0.05
        scales[cluster] = max(spread * 0.35, 0.01)
    probabilities = np.array([len(members[c]) for c in range(n_clusters)], dtype=float)
    probabilities /= probabilities.sum()

    vectors = np.empty((count, dim), dtype=np.float32)
    for index in range(count):
        cluster = int(rng.choice(n_clusters, p=probabilities))
        base = episode_emb[int(rng.choice(members[cluster]))]
        scale = scales[cluster] * (0.01 if rng.random() < 0.05 else 1.0)
        vectors[index] = base + rng.normal(0.0, scale, size=dim).astype(np.float32)
    return common.l2_normalize(vectors)


def latency_summary(values: list[float]) -> dict:
    import numpy as np

    if not values:
        return {"p50": None, "p95": None, "p99": None, "mean": None, "n": 0}
    return {
        "p50": float(np.percentile(values, 50)),
        "p95": float(np.percentile(values, 95)),
        "p99": float(np.percentile(values, 99)),
        "mean": float(np.mean(values)),
        "n": len(values),
    }


def timed_query(cur, sql: str, params, repeats: int = 3) -> tuple[list[tuple], list[float]]:
    latencies = []
    first_rows = None
    for _ in range(repeats):
        started = time.perf_counter()
        cur.execute(sql, params)
        rows = cur.fetchall()
        latencies.append((time.perf_counter() - started) * 1000.0)
        if first_rows is None:
            first_rows = rows
    return first_rows, latencies


def recall_at_k(found: list[int], expected: list[int], k: int = 10) -> float:
    if not expected:
        return 0.0
    return len(set(found[:k]) & set(expected[:k])) / min(k, len(expected))


def tie_aware_recall(
    approx: list[tuple[int, float]], exact: list[tuple[int, float]], k: int = 10
) -> tuple[float, float]:
    """Recall that tolerates equivalent near-duplicate vectors.

    The exact scan's k-th distance is the acceptance threshold, so an
    approximate result counts as correct when it is as close as the exact
    k-th neighbour even if its id differs because of a tie.
    """
    if not exact:
        return 0.0, 0.0
    k_eff = min(k, len(exact))
    threshold = exact[k_eff - 1][1]
    hits = sum(1 for _, distance in approx[:k] if distance <= threshold + 1e-6)
    return hits / k_eff, (1.0 if hits >= k_eff else 0.0)



def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=50000)
    parser.add_argument("--npz", help="embeddings cache produced by run_retrieval.py")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--skip-docker-start", action="store_true")
    parser.add_argument("--out", default=str(common.RESULTS_DIR / "vectorstore.json"))
    args = parser.parse_args()

    output_path = Path(args.out)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    result: dict = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "status": "skipped"}

    try:
        import numpy as np
        import psycopg
    except Exception as exc:
        result["reason"] = f"missing dependency: {exc!r}"
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        return

    cache_candidates = sorted((common.CACHE_DIR / "embeddings").glob("*.npz"))
    npz_path = Path(args.npz) if args.npz else (cache_candidates[-1] if cache_candidates else None)
    if npz_path is None or not npz_path.exists():
        result["reason"] = "no embeddings cache; run run_retrieval.py first"
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        return

    payload = np.load(npz_path)
    episode_emb = common.l2_normalize(payload["episode_emb"].astype(np.float32))
    query_emb = common.l2_normalize(payload["query_emb"].astype(np.float32))
    if episode_emb.shape[1] != query_emb.shape[1]:
        result["reason"] = "episode/query dimension mismatch in cache"
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        return
    dim = int(episode_emb.shape[1])

    if args.skip_docker_start:
        ready, docker_note = docker_ready(), "docker start skipped by flag"
    else:
        ready, docker_note = start_docker_desktop()
    result["docker"] = {"ready": ready, "note": docker_note}
    if not ready:
        result["reason"] = docker_note
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        return

    print(f"[vectorstore] synthesizing {args.count} vectors (dim={dim})", flush=True)
    started = time.perf_counter()
    vectors = synthesize(episode_emb, args.count)
    synthesis_seconds = time.perf_counter() - started
    rng = np.random.default_rng(7)
    statuses = rng.choice(["VERIFIED", "HYPOTHESIS", "OBSOLETE"], size=args.count, p=[0.7, 0.2, 0.1])
    memory_types = rng.choice(["lesson", "procedure", "fact"], size=args.count, p=[0.5, 0.3, 0.2])

    conninfo = (
        f"host=127.0.0.1 port={args.port} user=postgres password={PASSWORD} dbname={DATABASE}"
    )
    pull_seconds = None
    try:
        run(["docker", "rm", "-f", CONTAINER], check=False, timeout=30)
        pull_start = time.perf_counter()
        run(["docker", "pull", IMAGE], timeout=900)
        pull_seconds = time.perf_counter() - pull_start
        run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                CONTAINER,
                "--shm-size=1g",
                "-e",
                f"POSTGRES_PASSWORD={PASSWORD}",
                "-e",
                f"POSTGRES_DB={DATABASE}",
                "-p",
                f"127.0.0.1:{args.port}:5432",
                IMAGE,
            ],
            timeout=120,
        )
        if not wait_for_postgres(conninfo):
            raise RuntimeError("Postgres did not become ready")
    except Exception as exc:
        result["reason"] = f"docker container failed: {exc!r}"
        run(["docker", "rm", "-f", CONTAINER], check=False, timeout=30)
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        return

    try:
        with psycopg.connect(conninfo, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
                cur.execute("SELECT version()")
                pg_version = cur.fetchone()[0]
                cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                pgvector_version = cur.fetchone()[0]
                cur.execute("SET maintenance_work_mem = '512MB'")
                cur.execute(
                    f"CREATE TABLE bench_items (id bigserial PRIMARY KEY, status text NOT NULL, "
                    f"memory_type text NOT NULL, embedding vector({dim}) NOT NULL)"
                )

                print("[vectorstore] loading rows via COPY", flush=True)
                load_start = time.perf_counter()
                with cur.copy(
                    "COPY bench_items (status, memory_type, embedding) FROM STDIN"
                ) as copy:
                    for index in range(args.count):
                        copy.write_row(
                            (
                                str(statuses[index]),
                                str(memory_types[index]),
                                vector_literal(vectors[index]),
                            )
                        )
                load_seconds = time.perf_counter() - load_start
                cur.execute("ANALYZE bench_items")
                cur.execute("SELECT pg_relation_size('bench_items')")
                table_bytes = cur.fetchone()[0]

                queries = query_emb[: min(60, len(query_emb))]
                for query in queries:
                    cur.execute(
                        "SELECT id FROM bench_items ORDER BY embedding <=> %s::vector LIMIT 10",
                        (vector_literal(query),),
                    )
                cur.execute("SET enable_indexscan = off")
                cur.execute("SET enable_bitmapscan = off")

                exact_latencies = []
                exact_results = []
                for query in queries:
                    rows, latency = timed_query(
                        cur,
                        "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                        "ORDER BY distance LIMIT 10",
                        (vector_literal(query),),
                        repeats=3,
                    )
                    exact_results.append([(int(row[0]), float(row[1])) for row in rows])
                    exact_latencies.extend(latency)

                filtered_exact_results = []
                for query in queries:
                    rows, _ = timed_query(
                        cur,
                        "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                        "WHERE status = 'VERIFIED' AND memory_type = 'lesson' "
                        "ORDER BY distance LIMIT 10",
                        (vector_literal(query),),
                        repeats=1,
                    )
                    filtered_exact_results.append(
                        [(int(row[0]), float(row[1])) for row in rows]
                    )

                cur.execute("SET enable_indexscan = on")
                cur.execute("SET enable_bitmapscan = on")
                print("[vectorstore] building HNSW index", flush=True)
                index_start = time.perf_counter()
                cur.execute(
                    "CREATE INDEX bench_items_hnsw ON bench_items USING hnsw (embedding vector_cosine_ops) "
                    "WITH (m = 16, ef_construction = 64)"
                )
                index_seconds = time.perf_counter() - index_start
                cur.execute("SELECT pg_relation_size('bench_items_hnsw')")
                index_bytes = cur.fetchone()[0]

                hnsw = {}
                hnsw_filtered = {}
                for ef in (40, 100, 200):
                    cur.execute(f"SET hnsw.ef_search = {ef}")
                    for query in queries[:5]:
                        cur.execute(
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                        )
                        cur.fetchall()
                    latencies = []
                    recalls = []
                    tie_recalls = []
                    all_within = []
                    for index, query in enumerate(queries):
                        rows, latency = timed_query(
                            cur,
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                            repeats=2,
                        )
                        approx = [(int(row[0]), float(row[1])) for row in rows]
                        latencies.extend(latency)
                        recalls.append(
                            recall_at_k([row[0] for row in approx], [r[0] for r in exact_results[index]])
                        )
                        tie, complete = tie_aware_recall(approx, exact_results[index])
                        tie_recalls.append(tie)
                        all_within.append(complete)
                    hnsw[str(ef)] = {
                        "latency_ms": latency_summary(latencies),
                        "recall@10": float(np.mean(recalls)),
                        "recall@10_tie_aware": float(np.mean(tie_recalls)),
                        "queries_all_10_within_exact_10th": float(np.mean(all_within)),
                    }

                    for query in queries[:5]:
                        cur.execute(
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "WHERE status = 'VERIFIED' AND memory_type = 'lesson' "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                        )
                        cur.fetchall()
                    filtered_latencies = []
                    filtered_recalls = []
                    filtered_tie_recalls = []
                    filtered_all_within = []
                    filtered_sizes = []
                    for index, query in enumerate(queries):
                        rows, latency = timed_query(
                            cur,
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "WHERE status = 'VERIFIED' AND memory_type = 'lesson' "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                            repeats=2,
                        )
                        approx = [(int(row[0]), float(row[1])) for row in rows]
                        filtered_latencies.extend(latency)
                        filtered_recalls.append(
                            recall_at_k([row[0] for row in approx], [r[0] for r in filtered_exact_results[index]])
                        )
                        tie, complete = tie_aware_recall(approx, filtered_exact_results[index])
                        filtered_tie_recalls.append(tie)
                        filtered_all_within.append(complete)
                        filtered_sizes.append(len(rows))
                    hnsw_filtered[str(ef)] = {
                        "latency_ms": latency_summary(filtered_latencies),
                        "recall@10": float(np.mean(filtered_recalls)),
                        "recall@10_tie_aware": float(np.mean(filtered_tie_recalls)),
                        "queries_all_10_within_exact_10th": float(np.mean(filtered_all_within)),
                        "avg_rows_returned": float(np.mean(filtered_sizes)),
                    }

                iterative = {"supported": False}
                try:
                    cur.execute("SET hnsw.iterative_scan = 'relaxed_order'")
                    iterative["supported"] = True
                    cur.execute("SET hnsw.ef_search = 100")
                    for query in queries[:5]:
                        cur.execute(
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "WHERE status = 'VERIFIED' AND memory_type = 'lesson' "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                        )
                        cur.fetchall()
                    latencies = []
                    recalls = []
                    tie_recalls = []
                    all_within = []
                    sizes = []
                    for index, query in enumerate(queries):
                        rows, latency = timed_query(
                            cur,
                            "SELECT id, embedding <=> %s::vector AS distance FROM bench_items "
                            "WHERE status = 'VERIFIED' AND memory_type = 'lesson' "
                            "ORDER BY distance LIMIT 10",
                            (vector_literal(query),),
                            repeats=2,
                        )
                        approx = [(int(row[0]), float(row[1])) for row in rows]
                        latencies.extend(latency)
                        recalls.append(
                            recall_at_k([row[0] for row in approx], [r[0] for r in filtered_exact_results[index]])
                        )
                        tie, complete = tie_aware_recall(approx, filtered_exact_results[index])
                        tie_recalls.append(tie)
                        all_within.append(complete)
                        sizes.append(len(rows))
                    iterative.update(
                        {
                            "ef_search": 100,
                            "latency_ms": latency_summary(latencies),
                            "recall@10": float(np.mean(recalls)),
                            "recall@10_tie_aware": float(np.mean(tie_recalls)),
                            "queries_all_10_within_exact_10th": float(np.mean(all_within)),
                            "avg_rows_returned": float(np.mean(sizes)),
                        }
                    )
                except Exception as exc:
                    iterative["error"] = repr(exc)

                numpy_latencies = []
                numpy_recalls = []
                numpy_tie_recalls = []
                matrix = vectors
                for index, query in enumerate(queries):
                    started_query = time.perf_counter()
                    similarities = matrix @ query
                    top = np.argpartition(-similarities, 10)[:10]
                    top = top[np.argsort(-similarities[top])]
                    numpy_latencies.append((time.perf_counter() - started_query) * 1000.0)
                    approx = [
                        (int(position) + 1, float(1.0 - similarities[position])) for position in top
                    ]
                    numpy_recalls.append(
                        recall_at_k(
                            [row[0] for row in approx],
                            [r[0] for r in exact_results[index]],
                        )
                    )
                    tie, _ = tie_aware_recall(approx, exact_results[index])
                    numpy_tie_recalls.append(tie)

                result.update(
                    {
                        "status": "ok",
                        "pg_version": pg_version,
                        "pgvector_version": pgvector_version,
                        "image": IMAGE,
                        "dim": dim,
                        "n": args.count,
                        "filtered_subset": {
                            "status": "VERIFIED",
                            "memory_type": "lesson",
                        },
                        "timings_s": {
                            "synthesis": synthesis_seconds,
                            "docker_pull": pull_seconds,
                            "copy_load": load_seconds,
                            "hnsw_build": index_seconds,
                        },
                        "sizes_bytes": {"table": table_bytes, "hnsw_index": index_bytes},
                        "exact": {
                            "latency_ms": latency_summary(exact_latencies),
                            "note": "sequential scan, index scans disabled",
                        },
                        "hnsw": hnsw,
                        "hnsw_filtered": hnsw_filtered,
                        "hnsw_filtered_iterative": iterative,
                        "numpy_float32": {
                            "latency_ms": latency_summary(numpy_latencies),
                            "recall@10": float(np.mean(numpy_recalls)),
                            "recall@10_tie_aware": float(np.mean(numpy_tie_recalls)),
                        },
                        "config": {
                            "m": 16,
                            "ef_construction": 64,
                            "maintenance_work_mem": "512MB",
                        },
                    }
                )
    except Exception as exc:
        result["reason"] = f"benchmark failed: {exc!r}"
    finally:
        run(["docker", "rm", "-f", CONTAINER], check=False, timeout=30)

    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
