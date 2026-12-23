"""⟦CONT⟧/⟦END⟧ conversation protocol + conversation store (protocol v1).

Semantics (see PROTOCOL.md):
  - markers are optional; a reply without any marker is treated as CONT
  - multiple markers in one reply: the LAST occurrence wins
  - markers inside quoted history are ignored (only the current message counts)
  - closing requires a CONSECUTIVE DOUBLE END: incoming END and outgoing END in
    the same turn. A single END on either side only settles the current turn.
  - the end tool is idempotent ("already-ended" instead of an error)
  - optional idle TTL archives active conversations after N hours of silence
"""
import json
import threading
from datetime import datetime, timedelta, timezone

MARK_CONT = "⟦CONT⟧"
MARK_END = "⟦END⟧"


def last_marker(text: str):
    """Protocol v1 rule 2+3: return the last-occurring marker in this message."""
    ic = text.rfind(MARK_CONT)
    ie = text.rfind(MARK_END)
    if ie < 0 and ic < 0:
        return None
    return MARK_END if ie > ic else MARK_CONT


def settle_reply(reply: str) -> tuple[str, bool]:
    """Apply rule 1 to a raw reply. Returns (reply, outgoing_was_end)."""
    if last_marker(reply) is None:
        reply = reply.rstrip() + "\n" + MARK_CONT
    return reply, last_marker(reply) == MARK_END


class ConversationStore:
    """JSON-file-backed conversation registry (thread-safe)."""

    def __init__(self, path: str, ttl_hours: float = 0):
        self.path = path
        self.ttl_hours = ttl_hours
        self._lock = threading.RLock()

    # -- internals ---------------------------------------------------------

    def _load(self) -> dict:
        try:
            with open(self.path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self, convs: dict):
        try:
            with open(self.path, "w") as f:
                json.dump(convs, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    @staticmethod
    def _expired(rec: dict, ttl_hours: float) -> bool:
        if ttl_hours <= 0 or rec.get("status") != "active":
            return False
        updated = rec.get("updated")
        if not updated:
            return False
        try:
            t = datetime.fromisoformat(updated)
        except ValueError:
            return False
        return datetime.now(timezone.utc) - t > timedelta(hours=ttl_hours)

    # -- API ---------------------------------------------------------------

    def check(self, conversation_id: str, client: str):
        """Returns (ok, record_or_error). ok=False => error string."""
        with self._lock:
            convs = self._load()
            rec = convs.get(conversation_id)
            if rec is None:
                return True, None  # new conversation
            if self._expired(rec, self.ttl_hours):
                rec["status"] = "ended"
                rec["ended_reason"] = "idle TTL"
                rec["ended"] = datetime.now(timezone.utc).isoformat()
                convs[conversation_id] = rec
                self._save(convs)
            if rec.get("status") == "ended":
                return False, (f"conversation {conversation_id} is ended "
                               f"({rec.get('ended_reason', 'ended')}). "
                               f"Use a new conversation_id to continue.")
            if rec.get("client") != client:
                return False, (f"conversation {conversation_id} belongs to client "
                               f"'{rec.get('client')}' and cannot be reused across clients.")
            return True, rec

    def open_turn(self, conversation_id: str, client: str):
        """check() and mark active in one step, so a close happening in between
        cannot be undone. Returns (ok, record_or_error) like check()."""
        with self._lock:
            ok, rec = self.check(conversation_id, client)
            if ok:
                self.upsert(conversation_id, client)
            return ok, rec

    def upsert(self, conversation_id: str, client: str, status="active", reason=None):
        with self._lock:
            convs = self._load()
            rec = convs.get(conversation_id, {
                "client": client,
                "created": datetime.now(timezone.utc).isoformat(),
            })
            rec["status"] = status
            rec["updated"] = datetime.now(timezone.utc).isoformat()
            if reason:
                rec["ended_reason"] = reason
                rec["ended"] = rec["updated"]
            rec["client"] = client
            convs[conversation_id] = rec
            self._save(convs)

    def end(self, conversation_id: str, client: str, reason="end tool"):
        """Idempotent close. Returns 'ended' | 'already-ended' | not-found msg."""
        with self._lock:
            convs = self._load()
            rec = convs.get(conversation_id)
            if rec is None:
                return (f"conversation {conversation_id} not found (never created "
                        f"via chat, or server state was cleared)")
            if rec.get("client") != client:
                return (f"conversation {conversation_id} belongs to client "
                        f"'{rec.get('client')}' and cannot be ended by another client.")
            if rec.get("status") == "ended":
                return f"already-ended: {conversation_id}"
            rec["status"] = "ended"
            rec["ended_reason"] = reason
            rec["ended"] = datetime.now(timezone.utc).isoformat()
            convs[conversation_id] = rec
            self._save(convs)
        return f"ended: {conversation_id}"
