"""Backend adapters: run turns of a local CLI agent as subprocesses.

A backend is fully config-driven:
  command + arg templates ({query_file}/{cwd}/{session_id} placeholders)
  + an output parser (built-in `hermes_text` or a custom `answer_regex`)
  + a session strategy (`hermes_state_db` = resume persistent sessions by
    looking up the agent's state DB per client cwd; `none` = stateless turns).
"""
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

# ---------- output parsers ----------

def hermes_text_parser(raw: str) -> str:
    """Extract the answer body from `hermes chat --format text` stdout:
    everything after the last '☤ Hermes' banner and before the next
    separator line (ASCII dashes or U+2500 box lines)."""
    if not raw:
        return ""
    raw = re.sub(r"\r", "", raw)
    m = None
    for m in re.finditer(r"^☤ Hermes\s*$", raw, flags=re.M):
        pass
    if m:
        tail = raw[m.end():]
        cut = re.search(r"^\s*[-─]{10,}\s*$", tail, flags=re.M)
        body = tail[:cut.start()] if cut else tail
    else:
        body = raw
    return body.split("Resume this session with:")[0].strip()


def regex_parser(pattern: str):
    """Custom parser: last match wins; group 1 if present, else whole match."""
    compiled = re.compile(pattern, re.M)

    def parse(raw: str) -> str:
        if not raw:
            return ""
        m = None
        for m in compiled.finditer(raw):
            pass
        if not m:
            return raw.strip()
        return (m.group(1) if m.groups() else m.group(0)).strip()
    return parse


def build_parser(cfg):
    if "answer_regex" in cfg:
        return regex_parser(cfg["answer_regex"])
    name = cfg.get("answer_parser", "hermes_text")
    if name == "hermes_text":
        return hermes_text_parser
    raise ValueError(f"unknown answer_parser: {name}")


# ---------- session store ----------

class SessionStore:
    """Per-client persistent session ids, kept in <state_dir>/sessions/<client>.txt."""

    def __init__(self, state_dir: str, strategy: str, state_db: str | None):
        self.dir = Path(state_dir) / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.strategy = strategy
        self.state_db = os.path.expanduser(state_db or "")
        self.legacy_path = Path(state_dir) / "bridge_session.txt"

    def _path(self, client: str) -> Path:
        return self.dir / f"{client}.txt"

    def get(self, client: str) -> str | None:
        try:
            sid = self._path(client).read_text().strip()
            return sid or None
        except OSError:
            return None

    def _store(self, client: str, sid: str):
        self._path(client).write_text(sid)

    def resolve_after_run(self, client: str, cwd: str) -> str | None:
        """Persist the session id created by a finished turn (strategy-dependent)."""
        if self.strategy == "none":
            return None
        if self.strategy == "hermes_state_db":
            try:
                con = sqlite3.connect(f"file:{self.state_db}?mode=ro", uri=True)
                row = con.execute(
                    "SELECT id FROM sessions WHERE cwd=? ORDER BY started_at DESC LIMIT 1",
                    (cwd,)).fetchone()
                con.close()
                if row:
                    self._store(client, row[0])
                    return row[0]
            except Exception:
                pass
            return None
        raise ValueError(f"unknown session_strategy: {self.strategy}")

    def adopt_legacy_shared(self, client: str) -> str | None:
        """Migration helper: inherit a pre-per-client shared session id."""
        sid = self.get(client)
        if sid:
            return sid
        try:
            sid = self.legacy_path.read_text().strip()
            if sid:
                self._store(client, sid)
                return sid
        except OSError:
            pass
        return None


# ---------- backend ----------

class Backend:
    def __init__(self, cfg: dict, state_dir: str, work_dir: str):
        self.cfg = cfg
        self.command = self._resolve(cfg["command"])
        self.parse = build_parser(cfg)
        self.sessions = SessionStore(state_dir, cfg.get("session_strategy", "none"),
                                     cfg.get("state_db"))
        self.work_base = Path(work_dir)
        self.work_base.mkdir(parents=True, exist_ok=True)
        Path(state_dir).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _resolve(path_or_bin: str) -> str:
        """Anchor a relative path to the server's startup cwd (the subprocess
        later runs with cwd=<client work dir> and would otherwise lose it)."""
        p = Path(path_or_bin)
        if os.sep in path_or_bin and not p.is_absolute() and p.exists():
            return str(p.resolve())
        return path_or_bin

    def work_dir(self, client: str) -> str:
        p = self.work_base / client
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def _cmd(self, query_file: str, cwd: str, session_id: str | None) -> list:
        def sub(tmpl):
            resolved = self._resolve(tmpl.format(query_file=query_file, cwd=cwd,
                                                 session_id=session_id or ""))
            return resolved
        cmd = [self.command] + [sub(a) for a in self.cfg.get("base_args", [])]
        cmd += [sub(a) for a in self.cfg.get("query_args", [])]
        cmd += [sub(a) for a in self.cfg.get("cwd_args", [])]
        fmt = self.cfg.get("format_args")
        if fmt:
            cmd += [sub(a) for a in fmt]
        if session_id and self.cfg.get("session_strategy") != "none":
            resume = self.cfg.get("resume_args")
            if resume:
                cmd += [sub(a) for a in resume]
        return cmd

    def start_turn(self, question: str, wait_seconds: int, session_id: str | None,
                   cwd: str):
        """Start a one-shot agent turn. Returns (answer, None) on completion in
        wait_seconds, else (None, pending) — caller decides sync vs background."""
        state_dir = self.sessions.dir.parent
        qf = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         dir=state_dir)
        qf.write(question)
        qf.close()
        out_f = tempfile.NamedTemporaryFile("w", suffix=".out", delete=False,
                                            dir=state_dir)
        out_f.close()
        cmd = self._cmd(qf.name, cwd, session_id)
        proc = subprocess.Popen(cmd, stdout=open(out_f.name, "wb"),
                                stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, cwd=cwd)
        try:
            proc.wait(timeout=wait_seconds)
            answer = self.parse(Path(out_f.name).read_bytes().decode("utf-8", "replace"))
            self.finish(qf.name, out_f.name, client=None, cwd=cwd)
            return answer, None
        except subprocess.TimeoutExpired:
            return None, (proc, qf.name, out_f.name)
        except Exception:
            self.finish(qf.name, out_f.name, client=None, cwd=cwd)
            raise

    def collect(self, pending) -> tuple[str, int]:
        """Read out a finished background process started by start_turn."""
        proc, qf, out_f = pending
        answer = self.parse(Path(out_f).read_bytes().decode("utf-8", "replace"))
        return answer, proc.returncode

    def finish(self, qf, out_f, client: str | None, cwd: str | None):
        """Persist the session id (first run) and clean temp files."""
        try:
            if client and cwd:
                self.sessions.resolve_after_run(client, cwd)
        except Exception:
            pass
        for p in (qf, out_f):
            try:
                os.unlink(p)
            except OSError:
                pass
