"""Stdio UAM MCP server backed by in-memory fakes (used by test_mcp_server).

The fake embedder prints to stdout on purpose: the stdio transport must keep
that stray output off the JSON-RPC channel.
"""
from __future__ import annotations

import logging
import sys

import anyio

from test_memory import FakeMemoryStore, KeywordEmbedder
from uam.memory import MemoryService
from uam.mcp_server import MemoryBackend, serve_stdio


class NoisyEmbedder(KeywordEmbedder):
    def embed_query(self, text: str) -> list[float]:
        print("stray print from embed_query")
        return super().embed_query(text)


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    store = FakeMemoryStore()
    service = MemoryService(store, NoisyEmbedder())
    verified = service.save_memory(
        "Hibernate mappe les colonnes VARCHAR2 sur Oracle", "TECHNICAL_CONTEXT"
    )
    store.set_status(verified.record.id, "VERIFIED")
    logging.getLogger("fake").info("fake UAM server ready")
    anyio.run(serve_stdio, MemoryBackend(lambda: (service, lambda: None)))


if __name__ == "__main__":
    main()
