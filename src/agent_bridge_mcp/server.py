"""agent-bridge-mcp — expose a local CLI agent as a remote MCP server.

Tools (5): ask / chat / end / get_reply / notify
  ask(question, context, wait_seconds, client)   full agent turn (tools/skills);
      sync-waits up to sync_wait_limit, on timeout returns a request_id and the
      turn continues in the background (poll via get_reply)
  chat(message, conversation_id, ...)            lightweight turn in an explicit
      conversation; replies carry the CONT/END protocol (see PROTOCOL.md)
  end(conversation_id)                           idempotent conversation close
  get_reply(request_id)                          fetch a background turn result
  notify(message, subject)                       one-way delivery into the agent's
      bridge session (queued; the agent sees it next turn)

Auth: in-app Bearer tokens, each mapped to a client identity (auth.tokens).
Clients get isolated persistent sessions (session id + work dir per client).
"""
import argparse
import asyncio
import json
import os
import re
import threading
import uuid
from concurrent.futures import Future
from datetime import datetime, timezone

import uvicorn

from .adapters import Backend
from .auth import Authenticator, auth_middleware, current_client
from .config import load_config
from .notify import build_pusher
from .protocol import MARK_END, ConversationStore, last_marker, settle_reply

# turns that outlived their sync window: request_id -> (client, Future of
# {"status", "answer"/"error"}); volatile by design — the audit journal is the
# durable record
_results = {}
_locks = {}
_locks_guard = threading.Lock()
_audit_lock = threading.Lock()


def audit(state_dir: str, event: str, **kw):
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **kw}
    try:
        # owner-only: the journal holds full questions and answers
        with _audit_lock, open(f"{state_dir}/requests.jsonl", "a", encoding="utf-8",
                               opener=lambda p, fl: os.open(p, fl, 0o600)) as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def client_lock(client: str) -> threading.Lock:
    with _locks_guard:
        if client not in _locks:
            _locks[client] = threading.Lock()
        return _locks[client]


def sanitize_client(name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]", "", name or "")[:32]
    return name or "default"


def _clamp(val, lo, hi) -> int:
    return min(max(int(val), lo), hi)


def build_server(cfg: dict):
    from mcp.server.fastmcp import FastMCP

    state_dir = cfg["paths"]["state_dir"]
    backend = Backend(cfg["backend"], state_dir, cfg["paths"]["work_dir"])
    convs = ConversationStore(f"{state_dir}/conversations.json",
                              cfg.get("conversation_ttl_hours", 0))
    push = build_pusher(cfg.get("notify")) or (lambda *a, **k: None)
    sync_limit = _clamp(cfg["backend"].get("sync_wait_limit", 90), 10, 600)
    chat_limit = _clamp(cfg["backend"].get("chat_wait_limit", 60), 10, 600)
    bg_timeout = cfg["backend"].get("bg_timeout", 1200)

    def log(event, **kw):
        audit(state_dir, event, **kw)

    def resolve_client(requested: str = "") -> tuple[str, str | None]:
        """Returns (client, error). Identity comes from the token only; the
        `client` argument may repeat it but never select somebody else."""
        me = sanitize_client(current_client("default"))
        if requested and sanitize_client(requested) != me:
            return me, (f"client '{sanitize_client(requested)}' rejected: your token "
                        f"maps to '{me}'. Omit the client argument.")
        return me, None

    def run_turn(rid: str, client: str, kind: str, full_q: str, chat_conv=None) -> dict:
        """Run one agent turn to completion (worker thread). Returns the
        get_reply record. chat_conv = (conversation_id, incoming_was_end)."""
        conv = chat_conv[0] if chat_conv else None
        try:
            with client_lock(client):  # one turn per client; clients run in parallel
                if conv:  # it may have been closed while this turn was queued
                    ok, err = convs.open_turn(conv, client)
                    if not ok:
                        log("rejected", request_id=rid, client=client, conv=conv, error=err)
                        return {"status": "error", "error": err}
                answer, code = backend.run_turn(full_q, client, bg_timeout)
                if code != 0:
                    err = (f"agent still running after {bg_timeout}s — killed"
                           if code is None else f"agent exited {code}")
                    log("turn_error", request_id=rid, client=client, conv=conv, error=err)
                    return {"status": "error", "error": err}
                if chat_conv:
                    answer, out_end = settle_reply(answer)
                    if chat_conv[1] and out_end:
                        convs.upsert(conv, client, status="ended",
                                     reason="double END (incoming+outgoing)")
                log("reply", request_id=rid, client=client, conv=conv,
                    chars=len(answer), answer=answer)
            push(kind, full_q, answer, client, conv)
            return {"status": "done", "answer": answer}
        except Exception as e:
            log("turn_error", request_id=rid, client=client, conv=conv, error=str(e))
            return {"status": "error", "error": f"internal: {e}"}

    def start_turn(rid: str, *args) -> Future:
        fut = Future()
        threading.Thread(target=lambda: fut.set_result(run_turn(rid, *args)),
                         daemon=True).start()
        return fut

    async def wait_turn(rid: str, fut: Future, client: str, wait_seconds: int, conv=None) -> str:
        """Sync-wait without blocking the event loop; on timeout hand out the
        request_id while the turn carries on in its worker thread."""
        done, _ = await asyncio.wait({asyncio.wrap_future(fut)}, timeout=wait_seconds)
        if done:
            r = fut.result()
            if r["status"] == "error":
                return f"turn failed: {r['error']}"
            return r["answer"] or "(empty reply)"
        _results[rid] = (client, fut)
        log("async_fallback", request_id=rid, client=client, conv=conv)
        return (f"still processing (exceeded {wait_seconds}s). request_id: {rid}\n"
                f"poll get_reply later; the result is journalled server-side.")

    mcp = FastMCP(cfg["server"].get("name", "agent-bridge"),
                  host=cfg["server"].get("host", "127.0.0.1"),
                  port=cfg["server"].get("port", 8090),
                  stateless_http=True, json_response=True)

    # ---------- MCP tools ----------

    @mcp.tool()
    async def ask(question: str, context: str = "", wait_seconds: int = 90,
                  client: str = "") -> str:
        """Ask the bridged local agent a question. It runs a real agent turn
        (tools/skills/data) and answers with verified results. Sync-waits up to
        90s; on timeout returns a request_id — poll get_reply later. Batch your
        conditions into one ask. Per-client persistent session: the client is
        the one your token maps to (naming another one is rejected)."""
        wait_seconds = _clamp(wait_seconds, 10, sync_limit)
        client, err = resolve_client(client)
        if err:
            return err
        full_q = question if not context.strip() else \
            f"[context] {context.strip()}\n\n{question}"
        rid = uuid.uuid4().hex[:12]
        log("ask", request_id=rid, client=client, chars=len(full_q), question=full_q)
        fut = start_turn(rid, client, "ask", full_q)
        return await wait_turn(rid, fut, client, wait_seconds)

    @mcp.tool()
    async def chat(message: str, conversation_id: str, wait_seconds: int = 60,
                   client: str = "") -> str:
        """Lightweight chat turn in an explicit conversation (protocol v1):
        each reply ends with CONT (keep talking) or END (turn settled). A
        conversation closes only on a double END (your message carries END and
        the reply carries END) or via end(). Ended conversations reject new
        turns. For heavy work use ask instead."""
        wait_seconds = _clamp(wait_seconds, 10, chat_limit)
        client, err = resolve_client(client)
        if err:
            return err
        # recorded as active from the first turn on: makes end()/TTL/cross-client
        # checks work for conversations still open
        ok, err = convs.open_turn(conversation_id, client)
        if not ok:
            return err
        incoming_end = last_marker(message) == MARK_END
        rid = uuid.uuid4().hex[:12]
        log("chat_ask", request_id=rid, client=client, conv=conversation_id,
            chars=len(message), question=message)
        fut = start_turn(rid, client, "chat", message, (conversation_id, incoming_end))
        return await wait_turn(rid, fut, client, wait_seconds, conversation_id)

    @mcp.tool()
    def end(conversation_id: str, client: str = "") -> str:
        """Idempotently close a chat conversation. Repeated calls return
        'already-ended' instead of an error. Only the client that owns the
        conversation may close it."""
        client, err = resolve_client(client)
        if err:
            return err
        result = convs.end(conversation_id, client)
        log("end", client=client, conv=conversation_id)
        return result

    @mcp.tool()
    def get_reply(request_id: str) -> str:
        """Fetch the result of an ask/chat that returned a request_id."""
        client, _ = resolve_client()
        owner, fut = _results.get(request_id, (None, None))
        if owner != client:  # someone else's request looks like an unknown one
            return (f"request_id={request_id} not found (in-memory only, lost on "
                    f"restart; the full Q&A is journalled in state/requests.jsonl)")
        r = fut.result() if fut.done() else {"status": "running"}
        return json.dumps(r, ensure_ascii=False)

    @mcp.tool()
    def notify(message: str, subject: str = "") -> str:
        """One-way notification to the bridged agent (delivered as a turn in its
        bridge session; it will see and act on it next turn). Use for pings like
        'PR opened' / 'deploy done'. Returns immediately."""
        client, _ = resolve_client()
        rid = uuid.uuid4().hex[:12]
        log("notify", request_id=rid, client=client, chars=len(message),
            subject=subject, question=message)
        start_turn(rid, client, "notify",
                   f"[notification from MCP client{': ' + subject if subject else ''}] "
                   f"{message}\n(one-way notice, no reply needed — just acknowledge)")
        return "notification queued for delivery to the agent's bridge session."

    app = mcp.streamable_http_app()
    return mcp, app


def main():
    parser = argparse.ArgumentParser(
        prog="agent-bridge-mcp",
        description="Expose a local CLI agent as a remote Streamable-HTTP MCP server.")
    parser.add_argument("--config", help="path to config.yaml "
                        "(default: $AGENT_BRIDGE_CONFIG or ./config.yaml)")
    args = parser.parse_args()

    cfg = load_config(args.config)
    state_dir = cfg["paths"]["state_dir"]
    audit(state_dir, "server_start", pid=os.getpid())

    _mcp, app = build_server(cfg)
    app = auth_middleware(app, Authenticator(cfg["auth"]["tokens"]))
    uvicorn.run(app, host=cfg["server"].get("host", "127.0.0.1"),
                port=int(cfg["server"].get("port", 8090)), log_level="info")


if __name__ == "__main__":
    main()
