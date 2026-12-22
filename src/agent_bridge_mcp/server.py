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
import json
import re
import subprocess
import threading
import uuid
from datetime import datetime, timezone

import uvicorn

from .adapters import Backend
from .auth import Authenticator, auth_middleware
from .config import load_config
from .notify import build_pusher
from .protocol import MARK_END, ConversationStore, last_marker, settle_reply

# in-flight background results (request_id -> {"status", "answer"/"error"});
# volatile by design — the audit journal is the durable record
_results = {}
_locks = {}
_locks_guard = threading.Lock()


def audit(state_dir: str, event: str, **kw):
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **kw}
    try:
        with open(f"{state_dir}/requests.jsonl", "a") as f:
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

    def default_client() -> str:
        from .auth import current_client
        return sanitize_client(current_client("default"))

    def background_turn(request_id, pending, client, chat_conv=None, question=""):
        """chat_conv = (conversation_id, incoming_was_end) for chat mode."""
        proc, qf, out_f = pending
        cwd = backend.work_dir(client)
        try:
            proc.wait(timeout=bg_timeout)
            answer = backend.collect(pending)[0]
            backend.finish(qf, out_f, client, cwd)
            if proc.returncode == 0 and answer:
                if chat_conv:
                    reply, out_end = settle_reply(answer)
                    if chat_conv[1] and out_end:
                        convs.upsert(chat_conv[0], client, status="ended",
                                     reason="double END (incoming+outgoing)")
                    answer = reply
                _results[request_id] = {"status": "done", "answer": answer}
                log("reply", request_id=request_id, client=client, chars=len(answer))
                if question:
                    push("chat" if chat_conv else "ask", question, answer, client,
                         chat_conv[0] if chat_conv else None)
            else:
                _results[request_id] = {"status": "error",
                                        "error": f"agent exited {proc.returncode}"}
                log("bg_error", request_id=request_id, code=proc.returncode)
        except subprocess.TimeoutExpired:
            proc.kill()
            _results[request_id] = {"status": "error",
                                    "error": f"agent still running after {bg_timeout}s — killed"}
            log("bg_timeout", request_id=request_id)
            backend.finish(qf, out_f, None, None)
        except Exception as e:
            _results[request_id] = {"status": "error", "error": f"internal: {e}"}
            log("bg_internal_error", request_id=request_id, error=str(e))
            backend.finish(qf, out_f, None, None)

    def run_locked(full_q: str, wait_seconds: int, client: str,
                   chat_conv=None, question=""):
        """Shared turn machinery for ask/chat. Returns the tool reply string."""
        with client_lock(client):  # one turn per client; clients run in parallel
            sid = backend.sessions.get(client)
            cwd = backend.work_dir(client)
            try:
                answer, pending = backend.start_turn(full_q, wait_seconds, sid, cwd)
                if pending is None:
                    if chat_conv:
                        reply, out_end = settle_reply(answer or "")
                        if chat_conv[1] and out_end:
                            convs.upsert(chat_conv[0], client, status="ended",
                                         reason="double END (incoming+outgoing)")
                        answer = reply
                    log("reply", client=client,
                        conv=chat_conv[0] if chat_conv else None, chars=len(answer or ""))
                    push("chat" if chat_conv else "ask", question, answer or "", client,
                         chat_conv[0] if chat_conv else None)
                    return answer or "(empty reply)"
                rid = uuid.uuid4().hex[:12]
                _results[rid] = {"status": "running"}
                log("async_fallback", request_id=rid, client=client,
                    conv=chat_conv[0] if chat_conv else None)
                threading.Thread(target=background_turn,
                                 args=(rid, pending, client, chat_conv, question),
                                 daemon=True).start()
                return (f"still processing (exceeded {wait_seconds}s). request_id: {rid}\n"
                        f"poll get_reply later; the result is journalled server-side.")
            except Exception as e:
                log("turn_error", client=client, error=str(e))
                return f"turn failed: {e}"

    mcp = FastMCP(cfg["server"].get("name", "agent-bridge"),
                  host=cfg["server"].get("host", "127.0.0.1"),
                  port=cfg["server"].get("port", 8090),
                  stateless_http=True, json_response=True)

    # ---------- MCP tools ----------

    @mcp.tool()
    def ask(question: str, context: str = "", wait_seconds: int = 90,
            client: str = "") -> str:
        """Ask the bridged local agent a question. It runs a real agent turn
        (tools/skills/data) and answers with verified results. Sync-waits up to
        90s; on timeout returns a request_id — poll get_reply later. Batch your
        conditions into one ask. Per-client persistent session: the client name
        defaults to the one your token maps to."""
        wait_seconds = _clamp(wait_seconds, 10, sync_limit)
        client = sanitize_client(client) if client else default_client()
        full_q = question if not context.strip() else \
            f"[context] {context.strip()}\n\n{question}"
        log("ask", client=client, chars=len(full_q))
        return run_locked(full_q, wait_seconds, client, question=full_q)

    @mcp.tool()
    def chat(message: str, conversation_id: str, wait_seconds: int = 60,
             client: str = "") -> str:
        """Lightweight chat turn in an explicit conversation (protocol v1):
        each reply ends with CONT (keep talking) or END (turn settled). A
        conversation closes only on a double END (your message carries END and
        the reply carries END) or via end(). Ended conversations reject new
        turns. For heavy work use ask instead."""
        wait_seconds = _clamp(wait_seconds, 10, chat_limit)
        client = sanitize_client(client) if client else default_client()
        ok, rec = convs.check(conversation_id, client)
        if not ok:
            return rec
        incoming_end = last_marker(message) == MARK_END
        convs.upsert(conversation_id, client)  # record active turns too: makes
        # end()/TTL/cross-client checks work for conversations still open
        log("chat_ask", client=client, conv=conversation_id, chars=len(message))
        return run_locked(message, wait_seconds, client,
                          chat_conv=(conversation_id, incoming_end), question=message)

    @mcp.tool()
    def end(conversation_id: str, client: str = "") -> str:
        """Idempotently close a chat conversation. Repeated calls return
        'already-ended' instead of an error. Either side may call it."""
        client = sanitize_client(client) if client else default_client()
        result = convs.end(conversation_id, client)
        log("end", client=client, conv=conversation_id)
        return result

    @mcp.tool()
    def get_reply(request_id: str) -> str:
        """Fetch the result of an ask/chat that returned a request_id."""
        r = _results.get(request_id)
        if r is None:
            return (f"request_id={request_id} not found (in-memory only, lost on "
                    f"restart; the full Q&A is journalled in state/requests.jsonl)")
        return json.dumps(r, ensure_ascii=False)

    def _deliver_notify(message: str, subject: str):
        with client_lock("default"):
            try:
                full_q = (f"[notification from MCP client{': ' + subject if subject else ''}] "
                          f"{message}\n(one-way notice, no reply needed — just acknowledge)")
                _answer, pending = backend.start_turn(
                    full_q, 60, backend.sessions.get("default"),
                    backend.work_dir("default"))
                if pending is not None:
                    proc, qf, out_f = pending
                    try:
                        proc.wait(timeout=bg_timeout)
                    except Exception:
                        proc.kill()
                    backend.collect(pending)
                    backend.finish(qf, out_f, "default",
                                   backend.work_dir("default"))
                log("notify_delivered", chars=len(message))
                push("notify", f"[notice] {subject or ''}".strip("[]"), message)
            except Exception as e:
                log("notify_error", error=str(e))

    @mcp.tool()
    def notify(message: str, subject: str = "") -> str:
        """One-way notification to the bridged agent (delivered as a turn in its
        bridge session; it will see and act on it next turn). Use for pings like
        'PR opened' / 'deploy done'. Returns immediately."""
        log("notify", chars=len(message))
        threading.Thread(target=_deliver_notify, args=(message, subject),
                         daemon=True).start()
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
    audit(state_dir, "server_start", pid=__import__("os").getpid())

    _mcp, app = build_server(cfg)
    app = auth_middleware(app, Authenticator(cfg["auth"]["tokens"]))
    uvicorn.run(app, host=cfg["server"].get("host", "127.0.0.1"),
                port=int(cfg["server"].get("port", 8090)), log_level="info")


if __name__ == "__main__":
    main()
