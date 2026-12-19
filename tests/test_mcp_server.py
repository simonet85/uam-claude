from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from test_memory import HIBERNATE, HIBERNATE_QUERY, FakeMemoryStore, KeywordEmbedder
from uam.memory import MemoryService
from uam.memory_store import MemoryStoreError
from uam.mcp_server import (
    HYPOTHESIS_LABEL,
    MemoryBackend,
    build_server,
    client_session_id,
    parse_agent,
    provenance,
)

TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent / "src"

SECRETS = (
    "Hunter2!",
    "faketoken0123456789abcdef",
    "AKIAIOSFODNN7EXAMPLE",
    "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
)
TOO_MANY_SECRETS = "\n".join(
    [
        "password=Hunter2!",
        "Authorization: Bearer faketoken0123456789abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
    ]
)


class Harness:
    def __init__(self) -> None:
        self.store = FakeMemoryStore()
        self.embedder = KeywordEmbedder()
        self.service = MemoryService(self.store, self.embedder)
        self.opened = 0
        self.closed = 0
        self.backend = MemoryBackend(self._open)
        self.server = build_server(self.backend)

    def _open(self):
        self.opened += 1
        return self.service, self._close

    def _close(self) -> None:
        self.closed += 1

    def verified(self, content: str, kind: str = "TECHNICAL_CONTEXT") -> str:
        outcome = self.service.save_memory(content, kind)
        self.store.set_status(outcome.record.id, "VERIFIED")
        return outcome.record.id

    def call(self, name: str, arguments: dict[str, Any] | None = None):
        async def scenario():
            async with Client(self.server) as client:
                return await client.call_tool(name, arguments)

        return anyio.run(scenario)


def _text(result) -> str:
    return "\n".join(block.text for block in result.content)


def test_lists_exactly_the_two_memory_tools_with_strict_schemas() -> None:
    harness = Harness()

    async def scenario():
        async with Client(harness.server) as client:
            return await client.list_tools()

    tools = {tool.name: tool for tool in anyio.run(scenario).tools}

    assert set(tools) == {"search_memory", "save_memory"}
    for tool in tools.values():
        assert tool.input_schema["additionalProperties"] is False
    assert tools["search_memory"].input_schema["required"] == ["query"]
    assert tools["save_memory"].input_schema["required"] == [
        "content",
        "memory_type",
    ]
    # ADR-4: the agent cannot pick a status, so it cannot validate itself.
    assert "status" not in tools["save_memory"].input_schema["properties"]
    assert tools["search_memory"].annotations.read_only_hint is True
    # Listing tools must not touch the database (it may be down).
    assert harness.opened == 0


def test_search_returns_only_verified_by_default() -> None:
    harness = Harness()
    verified_id = harness.verified(HIBERNATE)
    harness.service.save_memory("Hibernate Oracle hypothese", "LESSON")

    result = harness.call("search_memory", {"query": HIBERNATE_QUERY})

    assert result.is_error is False
    payload = result.structured_content
    assert [item["id"] for item in payload["results"]] == [verified_id]
    assert payload["results"][0]["status"] == "VERIFIED"
    assert payload["results"][0]["verified"] is True
    assert "notice" not in payload
    assert json.loads(_text(result)) == payload


def test_search_labels_hypotheses_when_asked() -> None:
    harness = Harness()
    harness.verified(HIBERNATE)
    hypothesis = harness.service.save_memory("Hibernate Oracle hypothese", "LESSON")

    result = harness.call(
        "search_memory", {"query": HIBERNATE_QUERY, "include_hypotheses": True}
    )

    payload = result.structured_content
    by_id = {item["id"]: item for item in payload["results"]}
    item = by_id[hypothesis.record.id]
    assert item["status"] == "HYPOTHESIS"
    assert item["label"] == HYPOTHESIS_LABEL
    assert item["verified"] is False
    assert "unverified" in payload["notice"]


def test_search_never_returns_obsolete() -> None:
    harness = Harness()
    obsolete_id = harness.verified(HIBERNATE)
    harness.store.set_status(obsolete_id, "OBSOLETE")

    result = harness.call(
        "search_memory", {"query": HIBERNATE_QUERY, "include_hypotheses": True}
    )

    assert result.structured_content["results"] == []


def test_search_filters_by_type_and_limit() -> None:
    harness = Harness()
    harness.verified("Hibernate Oracle fact", "FACT")
    lesson_id = harness.verified("Hibernate Oracle lesson", "LESSON")

    result = harness.call(
        "search_memory",
        {"query": HIBERNATE_QUERY, "memory_type": ["LESSON"], "limit": 1},
    )

    assert [i["id"] for i in result.structured_content["results"]] == [lesson_id]


def test_saved_memory_is_a_hypothesis_until_a_human_validates_it() -> None:
    harness = Harness()

    saved = harness.call(
        "save_memory",
        {
            "content": HIBERNATE,
            "memory_type": "TECHNICAL_CONTEXT",
            "source_session_id": "session-1",
            "source_reference": "src/dao.py:42",
            "confidence": 0.8,
        },
    )

    assert saved.is_error is False
    payload = saved.structured_content
    assert payload["status"] == "HYPOTHESIS"
    assert payload["created"] is True
    assert "uam validate" in payload["next_step"]
    memory_id = payload["id"]

    before = harness.call("search_memory", {"query": HIBERNATE_QUERY})
    assert before.structured_content["results"] == []

    # T6: the human validation (outside MCP) makes it visible to MCP search.
    harness.store.set_status(memory_id, "VERIFIED")
    after = harness.call("search_memory", {"query": HIBERNATE_QUERY})
    assert [i["id"] for i in after.structured_content["results"]] == [memory_id]


def test_save_merges_near_duplicate() -> None:
    harness = Harness()
    first = harness.call(
        "save_memory", {"content": HIBERNATE, "memory_type": "TECHNICAL_CONTEXT"}
    )
    second = harness.call(
        "save_memory", {"content": HIBERNATE, "memory_type": "TECHNICAL_CONTEXT"}
    )

    assert second.structured_content["merged"] is True
    assert second.structured_content["id"] == first.structured_content["id"]
    assert len(harness.store.records) == 1


def test_save_redacts_a_secret() -> None:
    harness = Harness()

    result = harness.call(
        "save_memory",
        {
            "content": "Hibernate password=Hunter2! sur Oracle",
            "memory_type": "TECHNICAL_CONTEXT",
        },
    )

    assert result.is_error is False
    assert result.structured_content["redacted"] is True
    assert "Hunter2!" not in _text(result)
    assert all("Hunter2!" not in r.content for r in harness.store.records.values())
    assert all("Hunter2!" not in p for p in harness.embedder.passages)


def test_save_refuses_too_many_secrets_without_echoing_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness()

    with caplog.at_level("DEBUG"):
        result = harness.call(
            "save_memory", {"content": TOO_MANY_SECRETS, "memory_type": "LESSON"}
        )

    assert result.is_error is True
    assert "refused" in _text(result)
    assert harness.store.records == {}
    assert harness.embedder.passages == []
    for secret in SECRETS:
        assert secret not in _text(result)
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("save_memory", {"content": HIBERNATE, "memory_type": "FACT", "status": "VERIFIED"}, "unexpected property"),
        ("save_memory", {"content": HIBERNATE}, "missing required property memory_type"),
        ("save_memory", {"content": HIBERNATE, "memory_type": "NOPE"}, "must be one of"),
        ("save_memory", {"content": "", "memory_type": "FACT"}, "minLength"),
        ("save_memory", {"content": HIBERNATE, "memory_type": "FACT", "confidence": 2}, "maximum"),
        ("search_memory", {"query": "x", "limit": 21}, "maximum"),
        ("search_memory", {"query": "x", "limit": "5"}, "type"),
        ("search_memory", {"query": "x", "memory_type": []}, "memory_type"),
        ("search_memory", {}, "missing required property query"),
        ("search_memory", {"query": "x", "validate": True}, "unexpected property"),
        ("search_memory", {"query": "   "}, "query must not be empty"),
        ("validate_memory", {"id": "x"}, "unknown tool"),
    ],
)
def test_invalid_arguments_are_tool_errors(
    name: str, arguments: dict[str, Any], expected: str
) -> None:
    harness = Harness()

    result = harness.call(name, arguments)

    assert result.is_error is True
    assert expected in _text(result)
    assert harness.store.records == {}


def test_schema_errors_do_not_echo_the_value() -> None:
    harness = Harness()

    result = harness.call(
        "save_memory", {"content": "AKIAIOSFODNN7EXAMPLE", "memory_type": "SECRET"}
    )

    assert result.is_error is True
    assert "AKIAIOSFODNN7EXAMPLE" not in _text(result)


def _fail_first(harness: Harness, method: str, failures: int) -> dict[str, int]:
    original = getattr(harness.store, method)
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= failures:
            raise MemoryStoreError("connection lost")
        return original(*args, **kwargs)

    setattr(harness.store, method, flaky)
    return calls


def test_search_reconnects_once_transparently() -> None:
    # T11: a container restart breaks the connection; search is read-only,
    # so the server reconnects and retries once without surfacing an error.
    harness = Harness()
    harness.verified(HIBERNATE)
    _fail_first(harness, "search", failures=1)

    result = harness.call("search_memory", {"query": HIBERNATE_QUERY})

    assert result.is_error is False
    assert result.structured_content["count"] == 1
    assert harness.opened == 2
    assert harness.closed == 1


def test_search_reports_a_persistent_store_failure() -> None:
    harness = Harness()
    harness.verified(HIBERNATE)
    _fail_first(harness, "search", failures=2)

    failed = harness.call("search_memory", {"query": HIBERNATE_QUERY})
    recovered = harness.call("search_memory", {"query": HIBERNATE_QUERY})

    assert failed.is_error is True
    assert "memory database unavailable" in _text(failed)
    assert recovered.is_error is False
    assert recovered.structured_content["count"] == 1


def test_save_is_never_retried_after_a_store_failure() -> None:
    harness = Harness()
    calls = _fail_first(harness, "save", failures=1)

    failed = harness.call(
        "save_memory", {"content": HIBERNATE, "memory_type": "TECHNICAL_CONTEXT"}
    )

    assert failed.is_error is True
    assert calls["n"] == 1
    assert harness.store.records == {}


def test_unavailable_database_is_reported_per_call() -> None:
    def broken():
        raise MemoryStoreError("cannot connect to PostgreSQL (127.0.0.1:5434/uam)")

    server = build_server(MemoryBackend(broken))

    async def scenario():
        async with Client(server) as client:
            tools = await client.list_tools()
            result = await client.call_tool("search_memory", {"query": "x"})
            return tools, result

    tools, result = anyio.run(scenario)

    assert len(tools.tools) == 2
    assert result.is_error is True
    assert "cannot connect" in _text(result)


def _rpc(method: str, request_id: int | None, params: dict | None = None) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return json.dumps(message)


class StdioSession:
    """Talk to a stdio server like a real client: stdin stays open."""

    def __init__(self, command: list[str], env: dict[str, str]) -> None:
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.raw_stdout: list[bytes] = []
        self.raw_stderr: list[bytes] = []
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()

    def _pump_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.raw_stdout.append(line)
            self.lines.put(line)

    def _pump_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.raw_stderr.append(line)

    def send(self, message: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(message.encode("utf-8") + b"\n")
        self.process.stdin.flush()

    def request(self, message: str, request_id: int) -> dict[str, Any]:
        self.send(message)
        while True:
            line = self.lines.get(timeout=60)
            if not line.strip():
                continue
            decoded = json.loads(line)  # any stray text on stdout fails here
            assert decoded.get("jsonrpc") == "2.0"
            if decoded.get("id") == request_id:
                return decoded

    def close(self) -> tuple[str, str]:
        assert self.process.stdin is not None
        self.process.stdin.close()
        self.process.wait(timeout=30)
        time.sleep(0.2)  # let the pump threads drain the pipes
        stdout = b"".join(self.raw_stdout).decode("utf-8", errors="replace")
        stderr = b"".join(self.raw_stderr).decode("utf-8", errors="replace")
        return stdout, stderr


def test_stdio_stdout_is_pure_json_rpc() -> None:
    """initialize, tools/list, then tool calls over a real stdio process."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(SRC_DIR), str(TESTS_DIR)])
    env["PYTHONIOENCODING"] = "utf-8"
    session = StdioSession([sys.executable, str(TESTS_DIR / "mcp_fake_server.py")], env)
    try:
        initialized = session.request(
            _rpc(
                "initialize",
                1,
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "uam-test", "version": "0"},
                },
            ),
            1,
        )
        session.send(_rpc("notifications/initialized", None))
        listed = session.request(_rpc("tools/list", 2), 2)
        search = session.request(
            _rpc(
                "tools/call",
                3,
                {"name": "search_memory", "arguments": {"query": HIBERNATE_QUERY}},
            ),
            3,
        )
        refused = session.request(
            _rpc(
                "tools/call",
                4,
                {
                    "name": "save_memory",
                    "arguments": {"content": TOO_MANY_SECRETS, "memory_type": "LESSON"},
                },
            ),
            4,
        )
    finally:
        stdout, stderr = session.close()

    for line in stdout.splitlines():
        if line.strip():
            assert json.loads(line)["jsonrpc"] == "2.0"

    assert initialized["result"]["serverInfo"]["name"] == "uam"
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert names == {"search_memory", "save_memory"}

    result = search["result"]
    assert result.get("isError", False) is False
    results = result["structuredContent"]["results"]
    assert results and results[0]["status"] == "VERIFIED"

    assert refused["result"]["isError"] is True
    for secret in SECRETS:
        assert secret not in stdout
        assert secret not in stderr

    assert "stray print from embed_query" not in stdout
    assert "stray print from embed_query" in stderr
    assert "fake UAM server ready" in stderr


def test_client_session_id_is_the_provenance_of_saved_memories() -> None:
    # Claude Code passes CLAUDE_CODE_SESSION_ID to the servers it launches;
    # the agent itself does not know it and may invent one.
    harness = Harness()
    harness.server = build_server(harness.backend, session_id="claude-session-1")

    saved = harness.call(
        "save_memory",
        {
            "content": HIBERNATE,
            "memory_type": "TECHNICAL_CONTEXT",
            "source_session_id": "invented-by-agent",
        },
    )

    assert saved.structured_content["source_session_id"] == "claude-session-1"


def test_agent_session_id_is_kept_without_client_session() -> None:
    harness = Harness()

    saved = harness.call(
        "save_memory",
        {"content": HIBERNATE, "memory_type": "FACT", "source_session_id": "s-42"},
    )

    assert saved.structured_content["source_session_id"] == "s-42"


# ADR-8: other agents have the same rights as Claude Code; UAM_AGENT names them.


def test_other_agents_get_the_same_two_tools() -> None:
    harness = Harness()
    harness.server = build_server(harness.backend, agent="gemini")

    async def scenario():
        async with Client(harness.server) as client:
            return await client.list_tools()

    names = sorted(tool.name for tool in anyio.run(scenario).tools)
    assert names == ["save_memory", "search_memory"]


def test_named_agent_can_save_and_read_hypotheses() -> None:
    harness = Harness()
    harness.server = build_server(harness.backend, agent="qoder")

    saved = harness.call(
        "save_memory",
        {"content": HIBERNATE, "memory_type": "FACT", "source_session_id": "q-7"},
    )
    assert not saved.is_error
    assert saved.structured_content["status"] == "HYPOTHESIS"
    assert saved.structured_content["source_session_id"] == "qoder:q-7"

    found = harness.call(
        "search_memory", {"query": HIBERNATE_QUERY, "include_hypotheses": True}
    )
    assert found.structured_content["count"] == 1


def test_agent_prefix_is_not_doubled_and_defaults_to_unknown() -> None:
    assert provenance(None, "gemini", "gemini:abc") == "gemini:abc"
    assert provenance(None, "gemini", None) == "gemini:unknown"
    assert provenance(None, "gemini", "  ") == "gemini:unknown"
    assert len(provenance(None, "gemini", "x" * 600)) == 500


def test_claude_session_id_stays_unprefixed() -> None:
    # Claude Code memories must keep linking to the imported JSONL.
    assert provenance("claude-session-1", "claude", "other") == "claude-session-1"
    assert provenance(None, None, "s-42") == "s-42"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("gemini", "gemini"), (" Qoder ", "qoder"), ("codex_2", "codex_2"),
     ("", None), (None, None), ("bad name", None), ("x" * 40, None), ("../a", None)],
)
def test_parse_agent(raw, expected) -> None:
    assert parse_agent(raw) == expected


def test_inherited_claude_session_is_ignored_for_another_agent() -> None:
    env = {"CLAUDE_CODE_SESSION_ID": "parent-claude"}
    assert client_session_id(env, "qoder") is None
    assert client_session_id(env, "claude") == "parent-claude"
    assert client_session_id(env, None) == "parent-claude"
    assert client_session_id({}, "qoder") is None
