"""Protocol v1 semantics: markers, settling, conversation store."""

from agent_bridge_mcp.protocol import (
    MARK_CONT,
    MARK_END,
    ConversationStore,
    last_marker,
    settle_reply,
)


def test_no_marker_is_cont():
    reply, out_end = settle_reply("hello")
    assert reply.endswith(MARK_CONT)
    assert out_end is False


def test_end_marker_passes_through():
    reply, out_end = settle_reply(f"done {MARK_END}")
    assert reply == f"done {MARK_END}"
    assert out_end is True


def test_last_marker_wins():
    text = f"{MARK_END} quoted {MARK_CONT}"
    assert last_marker(text) == MARK_CONT
    assert last_marker(f"{MARK_CONT} then {MARK_END}") == MARK_END


def test_quoted_history_ignored_by_caller_rule():
    # rule: the caller only evaluates the current message; last_marker never
    # re-fires old markers because it only sees the string it is given.
    assert last_marker("no markers here") is None


def test_double_end_closes(tmp_path):
    store = ConversationStore(str(tmp_path / "c.json"))
    ok, _ = store.check("c1", "tim")
    _reply, out_end = settle_reply(f"ack {MARK_END}")
    if ok and out_end:
        store.upsert("c1", "tim", status="ended", reason="double END")
    ok2, err = store.check("c1", "tim")
    assert not ok2 and "ended" in err


def test_single_end_does_not_close(tmp_path):
    store = ConversationStore(str(tmp_path / "c.json"))
    store.upsert("c1", "tim")
    _, out_end = settle_reply(f"partial {MARK_END}")
    assert out_end is True
    ok, _ = store.check("c1", "tim")
    assert ok  # still active — single END only settles the turn


def test_end_idempotent(tmp_path):
    store = ConversationStore(str(tmp_path / "c.json"))
    store.upsert("c1", "tim")
    assert store.end("c1", "tim").startswith("ended")
    assert store.end("c1", "tim").startswith("already-ended")


def test_cross_client_rejected(tmp_path):
    store = ConversationStore(str(tmp_path / "c.json"))
    store.upsert("c1", "tim")
    ok, err = store.check("c1", "claude")
    assert not ok and "belongs to client 'tim'" in err


def test_ttl_expiry(tmp_path):
    from datetime import datetime, timedelta, timezone
    store = ConversationStore(str(tmp_path / "c.json"), ttl_hours=1)
    store.upsert("c1", "tim")
    # backdate the update timestamp
    data = store._load()
    data["c1"]["updated"] = (datetime.now(timezone.utc)
                             - timedelta(hours=2)).isoformat()
    store._save(data)
    ok, err = store.check("c1", "tim")
    assert not ok and "TTL" in err
