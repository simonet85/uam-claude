#!/usr/bin/env python
"""Capture the benchmark environment into results/env.json."""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from pathlib import Path

BENCH_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common


def collect() -> dict:
    import numpy as np
    import transformers

    try:
        import torch

        torch_version = torch.__version__
        cuda_available = torch.cuda.is_available()
    except Exception:
        torch_version = None
        cuda_available = None

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "torch": torch_version,
        "cuda_available": cuda_available,
        "transformers": transformers.__version__,
        "numpy": np.__version__,
        "hf_home": os.environ.get("HF_HOME", str(BENCH_ROOT / ".cache" / "hf")),
    }


def main() -> None:
    episodes, queries = common.load_dataset()
    payload = collect()
    payload["dataset"] = {
        "stats": common.validate_dataset(episodes, queries),
        "episodes_sha256": common.sha256_file(common.DATASET_DIR / "episodes.jsonl"),
        "queries_sha256": common.sha256_file(common.DATASET_DIR / "queries.jsonl"),
    }
    output = common.RESULTS_DIR / "env.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
