"""Local embeddings for UAM V1.

The model is ``intfloat/multilingual-e5-small`` with mean pooling, L2
normalisation and the ``query: `` / ``passage: `` prefixes. Torch and
Transformers are optional dependencies: they are imported only when an
embedder is used, so the importer and the secret filter stay lightweight.
"""
from __future__ import annotations

import math
import threading
from typing import Protocol, Sequence

EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
EMBEDDING_DIM = 384
MAX_SEQUENCE_LENGTH = 512
QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed_query(self, text: str) -> list[float]: ...

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]: ...


class E5SmallEmbedder:
    def __init__(
        self,
        model_name: str = EMBEDDING_MODEL,
        *,
        max_length: int = MAX_SEQUENCE_LENGTH,
        batch_size: int = 8,
        threads: int = 4,
    ) -> None:
        if max_length < 1:
            raise ValueError("max_length must be >= 1")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if threads < 1:
            raise ValueError("threads must be >= 1")
        self._model_name = model_name
        self._max_length = max_length
        self._batch_size = batch_size
        self._threads = threads
        self._lock = threading.Lock()
        self._torch = None
        self._tokenizer = None
        self._model = None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIM

    def embed_query(self, text: str) -> list[float]:
        return self._encode([text], QUERY_PREFIX)[0]

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._encode(texts, PASSAGE_PREFIX)

    def _ensure_model(self) -> None:
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            try:
                import torch
                from transformers import AutoModel, AutoTokenizer
            except ImportError as exc:
                raise EmbeddingError(
                    "torch and transformers are required for embeddings; "
                    "run uv sync --extra embeddings"
                ) from exc

            try:
                tokenizer = AutoTokenizer.from_pretrained(self._model_name)
                model = AutoModel.from_pretrained(self._model_name)
            except (OSError, ValueError) as exc:
                raise EmbeddingError(
                    f"cannot load embedding model {self._model_name!r} "
                    f"({type(exc).__name__}); check the local Hugging Face cache"
                ) from exc

            model.eval()
            hidden_size = int(getattr(model.config, "hidden_size", 0))
            if hidden_size != EMBEDDING_DIM:
                raise EmbeddingError(
                    f"embedding model has dimension {hidden_size}, "
                    f"expected {EMBEDDING_DIM}"
                )
            torch.set_num_threads(self._threads)
            self._torch = torch
            self._tokenizer = tokenizer
            self._model = model

    def _encode(self, texts: Sequence[str], prefix: str) -> list[list[float]]:
        self._ensure_model()
        assert self._torch is not None
        assert self._tokenizer is not None
        assert self._model is not None
        torch = self._torch

        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = [prefix + text for text in texts[start : start + self._batch_size]]
            encoded = self._tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=self._max_length,
                return_tensors="pt",
            )
            with torch.inference_mode():
                output = self._model(**encoded)
            hidden = output.last_hidden_state
            mask = encoded["attention_mask"].unsqueeze(-1).to(hidden.dtype)
            pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
            pooled = torch.nn.functional.normalize(pooled, p=2, dim=1)
            for vector in pooled.cpu().tolist():
                if len(vector) != EMBEDDING_DIM or not all(
                    math.isfinite(value) for value in vector
                ):
                    raise EmbeddingError("embedding model returned an invalid vector")
                vectors.append(vector)
        return vectors


__all__ = [
    "EMBEDDING_DIM",
    "EMBEDDING_MODEL",
    "Embedder",
    "EmbeddingError",
    "E5SmallEmbedder",
    "MAX_SEQUENCE_LENGTH",
    "PASSAGE_PREFIX",
    "QUERY_PREFIX",
]
