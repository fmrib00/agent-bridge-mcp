"""Server behaviour through the MCP tools, against tests/fake_hermes.py."""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

import pytest

from agent_bridge_mcp import server
from agent_bridge_mcp.auth import _auth_client
from agent_bridge_mcp.config import DEFAULTS, _merge
from agent_bridge_mcp.protocol import MARK_END

FAKE = str(Path(__file__).with_name("fake_hermes.py"))


@pytest.fixture()
def call(tmp_path, monkeypatch):
    """call(who, tool, **args) -> tool reply, as the client a token maps to."""
    monkeypatch.chdir(tmp_path)  # default ./state and ./work: relative paths
    monkeypatch.setattr(server, "_clamp", lambda val, lo, hi: val)  # allow short waits
    db = str(tmp_path / "hermes.db")
    mcp, _app = server.build_server(_merge(DEFAULTS, {"backend": {
        "command": sys.executable, "base_args": [FAKE, db], "format_args": [],
        "state_db": db}}))

    async def _call(who, tool, /, **args):
        token = _auth_client.set(who)
        try:
            result = await mcp.call_tool(tool, args)
        finally:
            _auth_client.reset(token)
        content = result[0] if isinstance(result, tuple) else result
        return content[0].text
    return _call


def field(name, reply):
    return re.search(rf"{name}=(\S+)", reply).group(1)


def request_id(reply):
    return re.search(r"request_id: (\w+)", reply).group(1)


async def poll(call, client, rid):
    for _ in range(100):
        r = json.loads(await call(client, "get_reply", request_id=rid))
        if r["status"] != "running":
            return r
        await asyncio.sleep(0.05)
    raise AssertionError("turn never finished")


def journal():
    return [json.loads(line) for line in Path("state/requests.jsonl").read_text(
        encoding="utf-8").splitlines()]


def test_fast_turns_resume_the_same_session(call):
    async def run():
        first = await call("alice", "ask", question="one")
        second = await call("alice", "ask", question="two")
        other = await call("bob", "ask", question="three")
        assert field("sid", first) == field("sid", second) != field("sid", other)
    asyncio.run(run())


def test_clients_run_in_parallel_and_loop_stays_free(call):
    async def run():
        slow = asyncio.create_task(call("alice", "ask", question="sleep=2"))
        await asyncio.sleep(0.1)
        t0 = time.monotonic()
        await call("bob", "ask", question="quick")
        assert time.monotonic() - t0 < 1.5
        assert not slow.done()
        await slow
    asyncio.run(run())


def test_one_turn_per_client_even_after_async_fallback(call):
    async def run():
        rid = request_id(await call("alice", "ask", question="sleep=1", wait_seconds=0))
        second = await call("alice", "ask", question="two")
        first = await poll(call, "alice", rid)
        assert float(field("start", second)) >= float(field("stop", first["answer"]))
        assert field("sid", second) == field("sid", first["answer"])
    asyncio.run(run())


def test_client_argument_cannot_impersonate(call):
    async def run():
        for tool, args in (("ask", {"question": "q"}), ("end", {"conversation_id": "c"}),
                           ("chat", {"message": "m", "conversation_id": "c"})):
            assert "rejected" in await call("alice", tool, client="bob", **args)
        assert "sid=" in await call("alice", "ask", question="q", client="alice")
    asyncio.run(run())


def test_other_client_cannot_end_or_read(call):
    async def run():
        await call("alice", "chat", message="hi", conversation_id="c1")
        assert "belongs to client 'alice'" in await call("bob", "end", conversation_id="c1")
        assert "sid=" in await call("alice", "chat", message="hi", conversation_id="c1")

        rid = request_id(await call("alice", "ask", question="sleep=0.5", wait_seconds=0))
        assert "not found" in await call("bob", "get_reply", request_id=rid)
        assert (await poll(call, "alice", rid))["status"] == "done"
    asyncio.run(run())


def test_journal_holds_full_question_and_answer(call):
    async def run():
        rid = request_id(await call("alice", "ask", question="你好 sleep=0.5", wait_seconds=0))
        answer = (await poll(call, "alice", rid))["answer"]
        entries = {e["event"]: e for e in journal() if e.get("request_id") == rid}
        assert entries["ask"]["question"] == "你好 sleep=0.5"
        assert entries["reply"]["answer"] == answer
    asyncio.run(run())
    assert Path("state/requests.jsonl").stat().st_mode & 0o077 == 0


def test_failed_agent_is_reported(call):
    assert "agent exited 3" in asyncio.run(call("alice", "ask", question="exit=3"))


def test_double_end_on_async_path_rejects_queued_turn(call):
    async def run():
        # the fake echoes the question, so its reply carries END as well
        rid = request_id(await call("alice", "chat", message=f"sleep=0.5 {MARK_END}",
                                    conversation_id="c1", wait_seconds=0))
        assert "is ended" in await call("alice", "chat", message="late", conversation_id="c1")
        assert (await poll(call, "alice", rid))["status"] == "done"
    asyncio.run(run())


def test_notify_reaches_the_callers_session(call):
    async def run():
        sid = field("sid", await call("alice", "ask", question="one"))
        await call("alice", "notify", message="deployed", subject="ci")
        for _ in range(100):
            replies = [e for e in journal() if e["event"] == "reply"]
            if len(replies) == 2:
                break
            await asyncio.sleep(0.05)
        assert "deployed" in replies[1]["answer"]
        assert field("sid", replies[1]["answer"]) == sid
    asyncio.run(run())
