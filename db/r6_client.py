"""Test MCP client for db/r6_smoke.sh.

Launches ``python -m uam.mcp_server`` over stdio with the initialize
handshake, then runs one phase:

- ``save``: lists the tools, saves the Hibernate memory, prints its id.
- ``hidden ID``: a default search does not return the hypothesis ID.
- ``found ID``: a default search returns ID as VERIFIED in the top 3 (T4, T6).
- ``refused``: content with too many secrets is refused without echo (T10).
"""
from __future__ import annotations

import json
import os
import sys

import anyio
from mcp import Client, StdioServerParameters

HIBERNATE = (
    "Avec Hibernate sur Oracle, les String sont mappees en VARCHAR2 ; "
    "declarer la longueur explicitement evite ORA-12899."
)
QUERY = "Hibernate Oracle VARCHAR2 mapping"
DISTRACTORS = (
    ("Docker Desktop needs shm_size 1gb for pgvector HNSW builds", "TECHNICAL_CONTEXT"),
    ("Redis serves as a shared cache for the session store", "DECISION"),
    ("Python 3.11 is required for the embedding runtime", "FACT"),
)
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


def fail(message: str) -> None:
    print(f"[r6-client] {message}", file=sys.stderr)
    raise SystemExit(1)


def _text(result) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def run(phase: str, memory_id: str | None) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "uam.mcp_server"],
        env=dict(os.environ),
    )
    async with Client(params, mode="legacy", read_timeout_seconds=300) as client:
        if client.server_info is None or client.server_info.name != "uam":
            fail("unexpected serverInfo")
        tools = {tool.name for tool in (await client.list_tools()).tools}
        if tools != {"search_memory", "save_memory"}:
            fail(f"unexpected tools: {sorted(tools)}")

        if phase == "save":
            saved = await client.call_tool(
                "save_memory",
                {
                    "content": HIBERNATE,
                    "memory_type": "TECHNICAL_CONTEXT",
                    "source_session_id": "r6-smoke-session",
                    "source_reference": "db/r6_smoke.sh",
                    "confidence": 0.9,
                },
            )
            if saved.is_error:
                fail(f"save_memory failed: {_text(saved)}")
            payload = saved.structured_content
            if payload["status"] != "HYPOTHESIS" or not payload["created"]:
                fail(f"save_memory did not create a hypothesis: {payload}")
            for content, kind in DISTRACTORS:
                other = await client.call_tool(
                    "save_memory", {"content": content, "memory_type": kind}
                )
                if other.is_error:
                    fail(f"save_memory failed: {_text(other)}")
                print(f"distractor {other.structured_content['id']}")
            again = await client.call_tool(
                "save_memory",
                {"content": HIBERNATE, "memory_type": "TECHNICAL_CONTEXT"},
            )
            if again.is_error or not again.structured_content["merged"]:
                fail("a duplicate save was not merged")
            print(f"saved {payload['id']}")
            return

        if phase == "refused":
            refused = await client.call_tool(
                "save_memory", {"content": TOO_MANY_SECRETS, "memory_type": "LESSON"}
            )
            text = _text(refused)
            if not refused.is_error:
                fail("content with four secrets was accepted")
            if any(secret in text for secret in SECRETS):
                fail("the refusal echoed a secret")
            status = await client.call_tool(
                "save_memory",
                {"content": "x", "memory_type": "FACT", "status": "VERIFIED"},
            )
            if not status.is_error:
                fail("save_memory accepted a status argument")
            print("refused ok")
            return

        result = await client.call_tool("search_memory", {"query": QUERY})
        if result.is_error:
            fail(f"search_memory failed: {_text(result)}")
        hits = result.structured_content["results"]
        ids = [hit["id"] for hit in hits]
        if any(hit["status"] != "VERIFIED" for hit in hits):
            fail("default search returned a non-VERIFIED memory")
        if phase == "hidden":
            if memory_id in ids:
                fail("default search returned the hypothesis")
            labelled = await client.call_tool(
                "search_memory", {"query": QUERY, "include_hypotheses": True}
            )
            items = {hit["id"]: hit for hit in labelled.structured_content["results"]}
            if memory_id not in items or items[memory_id]["verified"]:
                fail("include_hypotheses did not return a labelled hypothesis")
            print("hidden ok")
        elif phase == "found":
            if memory_id not in ids[:3]:
                fail(f"validated memory not in top 3: {json.dumps(ids)}")
            print(f"found rank {ids.index(memory_id) + 1}")
        elif phase == "gone":
            labelled = await client.call_tool(
                "search_memory", {"query": QUERY, "include_hypotheses": True}
            )
            all_ids = [hit["id"] for hit in labelled.structured_content["results"]]
            if memory_id in ids or memory_id in all_ids:
                fail("an OBSOLETE memory was returned")
            print("gone ok")
        else:
            fail(f"unknown phase {phase}")


def main() -> None:
    if len(sys.argv) < 2:
        fail("usage: r6_client.py save|refused|hidden ID|found ID|gone ID")
    phase = sys.argv[1]
    memory_id = sys.argv[2] if len(sys.argv) > 2 else None
    anyio.run(run, phase, memory_id)


if __name__ == "__main__":
    main()
