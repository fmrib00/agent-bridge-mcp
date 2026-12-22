"""Optional owner-visibility push (e.g. Telegram DM) after each Q&A turn.

Best-effort by design: push failures are logged by the caller's audit() and
never block a reply. Configure under `notify:` in config.yaml:

  notify:
    telegram:
      chat_id: "123456789"
      token_env: TELEGRAM_BOT_TOKEN   # env var holding the bot token
"""
import json
import threading
import urllib.request


class TelegramPusher:
    def __init__(self, cfg: dict):
        self.chat_id = str(cfg["chat_id"])
        self.token = _read_env_var(cfg.get("token_env", ""))
        self.api = cfg.get("api_url", "https://api.telegram.org/bot{token}/sendMessage")

    def push(self, kind: str, question: str, answer: str,
             client: str = "default", conv: str | None = None) -> str | None:
        """Returns None on success, error string on failure."""
        head = f"agent-bridge · {kind} · {client}" + (f" · {conv}" if conv else "")
        body = f"{head}\n\n? {question[:400]}\n\n> {answer[:2500]}"
        if len(body) > 3900:
            body = body[:3900] + "\n…"
        try:
            req = urllib.request.Request(
                self.api.format(token=self.token),
                data=json.dumps({"chat_id": self.chat_id, "text": body}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=20)
            return None
        except Exception as e:
            return str(e)


def _read_env_var(name: str) -> str | None:
    if not name:
        return None
    import os
    return os.environ.get(name)


def build_pusher(notify_cfg: dict | None):
    """Returns a fire-and-forget push(kind, question, answer, client, conv) or None."""
    if not notify_cfg or "telegram" not in notify_cfg:
        return None
    pusher = TelegramPusher(notify_cfg["telegram"])

    def push_async(kind, question, answer, client="default", conv=None,
                   audit=None):
        def run():
            err = pusher.push(kind, question, answer, client, conv)
            if err and audit:
                audit("push_error", kind=kind, client=client, error=err)
        threading.Thread(target=run, daemon=True).start()
    return push_async
