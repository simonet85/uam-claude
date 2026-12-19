"""Local MCP server for UAM V1 (stdio transport).

Only two tools are exposed: ``search_memory`` and ``save_memory``. Validation,
rejection and obsolescence stay a human CLI action (ADR-4) and have no MCP
counterpart. ``stdout`` carries JSON-RPC only; every log goes to ``stderr``.

Arguments are checked against strict JSON schemas (no extra properties)
before reaching :class:`~uam.memory.MemoryService`, which applies the secret
filter before any embedding or write (ADR-7). Error messages never echo the
submitted values, so a secret refused by the filter is not sent back either.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

import anyio
import jsonschema
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from .embeddings import EmbeddingError
from .memory import (
    HYPOTHESIS,
    MEMORY_TYPES,
    SEARCH_DEFAULT_LIMIT,
    SEARCH_MAX_LIMIT,
    MemoryHit,
    MemoryService,
    MemoryValidationError,
    SaveOutcome,
)
from .memory_store import MemoryRecord, MemoryStoreError
from .secrets import SecretRejectedError

logger = logging.getLogger(__name__)

SERVER_NAME = "uam"
SERVER_VERSION = "0.1.0"
MAX_QUERY_CHARS = 2_000
MAX_CONTENT_CHARS = 8_000
MAX_SOURCE_CHARS = 500

AGENT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")

HYPOTHESIS_LABEL = "HYPOTHESIS (unverified: a lead to check, not a fact)"
VERIFIED_LABEL = "VERIFIED"

INSTRUCTIONS = (
    "UAM is a local memory built from past agent sessions, shared by every "
    "coding agent on this machine. "
    "search_memory returns human-VERIFIED memories by default; hypotheses are "
    "only returned when include_hypotheses is true and are labelled as "
    "unverified leads. save_memory always records a HYPOTHESIS: only a human "
    "can validate it, outside MCP, with `uam validate`. Never save secrets; "
    "they are redacted or the content is refused."
)

_MEMORY_TYPE_ENUM = sorted(MEMORY_TYPES)

SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_QUERY_CHARS,
            "description": "What to look for, in French or English.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": SEARCH_MAX_LIMIT,
            "default": SEARCH_DEFAULT_LIMIT,
            "description": f"Maximum number of results (default {SEARCH_DEFAULT_LIMIT}).",
        },
        "include_hypotheses": {
            "type": "boolean",
            "default": False,
            "description": (
                "Also return unverified HYPOTHESIS memories, labelled as such. "
                "OBSOLETE memories are never returned."
            ),
        },
        "memory_type": {
            "description": "Restrict the search to one or several memory types.",
            "oneOf": [
                {"type": "string", "enum": _MEMORY_TYPE_ENUM},
                {
                    "type": "array",
                    "items": {"type": "string", "enum": _MEMORY_TYPE_ENUM},
                    "minItems": 1,
                    "uniqueItems": True,
                },
            ],
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}

SAVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_CONTENT_CHARS,
            "description": (
                "One durable, self-contained lesson, fact, decision or "
                "procedure. Observable facts only; no secrets."
            ),
        },
        "memory_type": {
            "type": "string",
            "enum": _MEMORY_TYPE_ENUM,
            "description": "Kind of memory.",
        },
        "source_session_id": {
            "type": "string",
            "maxLength": MAX_SOURCE_CHARS,
            "description": "Agent session the memory comes from.",
        },
        "source_reference": {
            "type": "string",
            "maxLength": MAX_SOURCE_CHARS,
            "description": "Where it can be checked: file:line, command, URL.",
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Self-assessed confidence between 0 and 1.",
        },
    },
    "required": ["content", "memory_type"],
    "additionalProperties": False,
}

TOOLS: tuple[types.Tool, ...] = (
    types.Tool(
        name="search_memory",
        title="Search UAM memory",
        description=(
            "Semantic search over memories distilled from past sessions. "
            "Returns VERIFIED memories by default; set include_hypotheses to "
            "also get unverified leads, which are labelled and must be "
            "checked before being relied on."
        ),
        input_schema=SEARCH_SCHEMA,
        annotations=types.ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name="save_memory",
        title="Propose a UAM memory",
        description=(
            "Record a durable memory as a HYPOTHESIS. It stays unverified "
            "until a human validates it outside MCP. Secrets are redacted, "
            "or the content is refused when it holds too many. A "
            "near-identical memory is merged instead of duplicated."
        ),
        input_schema=SAVE_SCHEMA,
        annotations=types.ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
)

_VALIDATORS = {
    "search_memory": jsonschema.Draft202012Validator(SEARCH_SCHEMA),
    "save_memory": jsonschema.Draft202012Validator(SAVE_SCHEMA),
}


class ToolArgumentError(ValueError):
    pass


def _describe_schema_error(error: jsonschema.ValidationError) -> str:
    """Explain a schema violation without echoing the submitted value."""
    location = "/".join(str(part) for part in error.absolute_path) or "arguments"
    validator = error.validator
    if validator == "additionalProperties":
        allowed = sorted(error.schema.get("properties", {}))
        return (
            f"{location}: unexpected property; allowed properties are "
            f"{', '.join(allowed)}"
        )
    if validator == "required":
        missing = [
            name for name in error.validator_value if name not in error.instance
        ]
        return f"{location}: missing required property {', '.join(missing)}"
    if validator == "enum":
        return f"{location}: must be one of {', '.join(map(str, error.validator_value))}"
    if validator == "oneOf" and location == "memory_type":
        return (
            "memory_type: must be one of "
            f"{', '.join(_MEMORY_TYPE_ENUM)}, or a non-empty list of them"
        )
    if validator in {"minLength", "maxLength", "minimum", "maximum", "minItems"}:
        return f"{location}: violates {validator}={error.validator_value}"
    if validator == "type":
        return f"{location}: must be of type {error.validator_value}"
    return f"{location}: violates the {validator} constraint"


def check_arguments(tool: str, arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    validator = _VALIDATORS.get(tool)
    if validator is None:
        raise ToolArgumentError(f"unknown tool {tool!r}")
    payload = dict(arguments or {})
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        raise ToolArgumentError(_describe_schema_error(errors[0]))
    return payload


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _memory_payload(record: MemoryRecord) -> dict[str, Any]:
    verified = record.status != HYPOTHESIS
    return {
        "id": record.id,
        "content": record.content,
        "memory_type": record.memory_type,
        "status": record.status,
        "label": VERIFIED_LABEL if verified else HYPOTHESIS_LABEL,
        "verified": verified,
        "confidence": record.confidence,
        "source_session_id": record.source_session_id,
        "source_reference": record.source_reference,
        "created_at": _iso(record.created_at),
        "validated_by": record.validated_by,
        "verification_method": record.verification_method,
        "validated_at": _iso(record.validated_at),
    }


def search_payload(
    hits: Sequence[MemoryHit], *, include_hypotheses: bool
) -> dict[str, Any]:
    results = []
    for hit in hits:
        item = _memory_payload(hit.record)
        item["score"] = round(hit.score, 6)
        results.append(item)
    payload: dict[str, Any] = {
        "include_hypotheses": include_hypotheses,
        "count": len(results),
        "results": results,
    }
    if any(not item["verified"] for item in results):
        payload["notice"] = (
            "Results labelled HYPOTHESIS are unverified leads: check them "
            "against the source before relying on them."
        )
    return payload


def save_payload(outcome: SaveOutcome) -> dict[str, Any]:
    record = outcome.record
    payload = _memory_payload(record)
    payload["created"] = outcome.created
    payload["merged"] = not outcome.created
    payload["redacted"] = "[REDACTED:" in record.content
    payload["next_step"] = (
        f"A human must review it with `uam pending`, then `uam validate "
        f"{record.id}` or `uam reject {record.id}`; it is not returned by "
        "default searches until then."
    )
    return payload


def _result(payload: Mapping[str, Any]) -> types.CallToolResult:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=dict(payload),
    )


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        is_error=True,
    )


class MemoryBackend:
    """Lazily opens the store and embedder, and serialises access to them.

    The PostgreSQL connection is opened on the first tool call, so the
    server can list its tools even while the database is down. A store error
    drops the connection and the next attempt reconnects; a search retries
    once at once (T11: container restart), a save never does.
    """

    def __init__(self, factory: Callable[[], tuple[MemoryService, Callable[[], None]]]) -> None:
        self._factory = factory
        self._service: MemoryService | None = None
        self._close: Callable[[], None] | None = None
        self._lock = threading.Lock()

    def run(
        self, action: Callable[[MemoryService], Any], *, retry: bool = False
    ) -> Any:
        """Run ``action``; with ``retry``, reconnect once after a store error.

        Only read-only actions may retry: a write cut during its commit
        cannot be replayed safely.
        """
        with self._lock:
            attempts = 2 if retry else 1
            for attempt in range(1, attempts + 1):
                if self._service is None:
                    self._service, self._close = self._factory()
                try:
                    return action(self._service)
                except MemoryStoreError as exc:
                    self._reset()
                    if attempt == attempts:
                        raise
                    logger.warning("memory store error, reconnecting once: %s", exc)
            raise AssertionError("unreachable")  # pragma: no cover

    def _reset(self) -> None:
        close, self._service, self._close = self._close, None, None
        if close is not None:
            try:
                close()
            except Exception:  # pragma: no cover - best effort on a broken link
                logger.debug("closing the memory store failed", exc_info=True)

    def close(self) -> None:
        with self._lock:
            self._reset()


def parse_agent(value: str | None) -> str | None:
    """Return the ``UAM_AGENT`` name, or None when unset or malformed."""
    name = (value or "").strip().lower()
    if not name:
        return None
    if not AGENT_NAME.fullmatch(name):
        logger.warning("UAM_AGENT ignored: expected a short name such as gemini or qoder")
        return None
    return name


def client_session_id(env: Mapping[str, str], agent: str | None) -> str | None:
    """``CLAUDE_CODE_SESSION_ID``, unless another agent launched this server.

    An agent started from a Claude Code session (by a script or the harness)
    can inherit that variable; its memories must not be filed under the
    parent Claude session (ADR-8).
    """
    session_id = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip() or None
    if session_id and agent not in (None, "claude"):
        logger.info("CLAUDE_CODE_SESSION_ID ignored: the client is %s, not Claude Code", agent)
        return None
    return session_id


def provenance(
    session_id: str | None, agent: str | None, claimed: str | None
) -> str | None:
    """Provenance of a saved memory (ADR-8).

    The client's own session id (``CLAUDE_CODE_SESSION_ID``) is kept as is, so
    memories keep linking to the imported Claude Code JSONL. Without it, an
    agent named by ``UAM_AGENT`` prefixes the session it claims: the prefix
    comes from the harness that launched the server, not from the model.
    """
    if session_id:
        return session_id
    if agent is None:
        return claimed
    claimed = (claimed or "").strip()
    if claimed.startswith(f"{agent}:"):
        claimed = claimed[len(agent) + 1 :]
    return f"{agent}:{claimed or 'unknown'}"[:MAX_SOURCE_CHARS]


def _call_tool(
    backend: MemoryBackend,
    name: str,
    arguments: dict[str, Any],
    session_id: str | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    if name == "search_memory":
        include = bool(arguments.get("include_hypotheses", False))
        hits = backend.run(
            lambda service: service.search_memory(
                arguments["query"],
                limit=arguments.get("limit", SEARCH_DEFAULT_LIMIT),
                include_hypotheses=include,
                memory_type=arguments.get("memory_type"),
            ),
            retry=True,
        )
        return search_payload(hits, include_hypotheses=include)

    outcome = backend.run(
        lambda service: service.save_memory(
            arguments["content"],
            arguments["memory_type"],
            # The client's session id beats the agent's claim, which it
            # cannot verify and may invent (principle 3: keep the source).
            source_session_id=provenance(
                session_id, agent, arguments.get("source_session_id")
            ),
            source_reference=arguments.get("source_reference"),
            confidence=arguments.get("confidence"),
        )
    )
    return save_payload(outcome)


def build_server(
    backend: MemoryBackend,
    *,
    session_id: str | None = None,
    agent: str | None = None,
) -> Server[Any]:
    """Build the MCP server.

    ``session_id`` is the Claude Code session that launched this server
    (``CLAUDE_CODE_SESSION_ID``); it becomes the provenance of every memory
    saved through it, so the memory links back to the imported JSONL.
    ``agent`` is the client agent named by ``UAM_AGENT`` (ADR-8): every agent
    has the same two tools as Claude Code, and its name goes into the logs
    and the provenance.
    """
    who = agent or "client"

    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=list(TOOLS))

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        name = params.name
        try:
            arguments = check_arguments(name, params.arguments)
            payload = await anyio.to_thread.run_sync(
                _call_tool, backend, name, arguments, session_id, agent
            )
        except (ToolArgumentError, MemoryValidationError) as exc:
            return _error(f"{name}: invalid arguments: {exc}")
        except SecretRejectedError as exc:
            logger.warning("%s refused by the secret filter (agent=%s): %s", name, who, exc)
            return _error(
                f"{name}: content refused, it holds too many secrets ({exc}). "
                "Rewrite it without credentials."
            )
        except EmbeddingError as exc:
            logger.error("%s: embedding unavailable: %s", name, exc)
            return _error(f"{name}: local embedding model unavailable: {exc}")
        except MemoryStoreError as exc:
            logger.error("%s: memory store unavailable: %s", name, exc)
            return _error(f"{name}: memory database unavailable: {exc}")
        logger.info("%s ok (agent=%s)", name, who)
        return _result(payload)

    return Server(
        SERVER_NAME,
        version=SERVER_VERSION,
        title="UAM local memory",
        instructions=INSTRUCTIONS,
        get_tool_input_schema=lambda name: _VALIDATORS[name].schema
        if name in _VALIDATORS
        else None,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def _postgres_factory() -> tuple[MemoryService, Callable[[], None]]:
    from .config import ConfigError, load_database_settings
    from .embeddings import E5SmallEmbedder
    from .memory_store import PostgresMemoryStore

    try:
        settings = load_database_settings()
    except ConfigError as exc:
        raise MemoryStoreError(f"invalid database configuration: {exc}") from exc
    store = PostgresMemoryStore(settings)
    return MemoryService(store, _shared_embedder(E5SmallEmbedder)), store.close


_EMBEDDER: Any = None
_EMBEDDER_LOCK = threading.Lock()


def _shared_embedder(factory: Callable[[], Any]) -> Any:
    # The model is kept across reconnections: loading it costs seconds.
    global _EMBEDDER
    with _EMBEDDER_LOCK:
        if _EMBEDDER is None:
            _EMBEDDER = factory()
        return _EMBEDDER


def _warm_up_embedder() -> None:
    """Load torch and the model while the client initialises.

    Importing torch and loading e5-small takes tens of seconds on a cold
    start; without this the agent's first tool call would wait for it.
    """
    from .embeddings import E5SmallEmbedder

    try:
        _shared_embedder(E5SmallEmbedder).embed_query("warm-up")
        logger.info("embedding model loaded")
    except Exception as exc:  # reported again, per call, if it persists
        logger.warning("embedding warm-up failed: %s", exc)


async def serve_stdio(
    backend: MemoryBackend,
    warm_up: Callable[[], None] | None = None,
    session_id: str | None = None,
    agent: str | None = None,
) -> None:
    server = build_server(backend, session_id=session_id, agent=agent)
    sys.stdout.flush()
    try:
        async with stdio_server() as (read_stream, write_stream):
            # The SDK diverts fd 1, but a print() would sit in sys.stdout's
            # buffer and reach the wire once fd 1 is restored at exit. Send
            # Python-level stdout to stderr for the whole session instead.
            with contextlib.redirect_stdout(sys.stderr):
                if warm_up is not None:
                    threading.Thread(
                        target=warm_up, name="uam-warm-up", daemon=True
                    ).start()
                await server.run(
                    read_stream, write_stream, server.create_initialization_options()
                )
    finally:
        backend.close()


def main(argv: Sequence[str] | None = None) -> int:
    del argv  # no options: configuration comes from .env and the environment
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("UAM_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # T8/T12: the model must come from the local cache, never the network.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

    from .config import load_project_env

    load_project_env()
    logger.info("uam MCP server starting on stdio")
    warm_up = None if os.environ.get("UAM_MCP_WARMUP") == "0" else _warm_up_embedder
    agent = parse_agent(os.environ.get("UAM_AGENT"))
    session_id = client_session_id(os.environ, agent)
    logger.info("client agent: %s", agent or "unnamed")
    if session_id is None:
        logger.info(
            "no CLAUDE_CODE_SESSION_ID: provenance is %s",
            f"{agent}:<session>" if agent else "the agent's source_session_id",
        )
    anyio.run(
        serve_stdio, MemoryBackend(_postgres_factory), warm_up, session_id, agent
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
