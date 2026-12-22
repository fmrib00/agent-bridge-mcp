"""Config loading: YAML file + ${VAR} environment expansion.

Config file resolution order:
  1. --config CLI argument
  2. AGENT_BRIDGE_CONFIG env var
  3. ./config.yaml (cwd)
"""
import os
import re

import yaml

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand(value):
    """Recursively expand ${VAR} from the environment; unset vars are an error."""
    if isinstance(value, str):
        def sub(m):
            var = m.group(1)
            val = os.environ.get(var)
            if val is None:
                raise ValueError(
                    f"environment variable {var} referenced in config is not set")
            return val
        return _ENV_RE.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


DEFAULTS = {
    "server": {"name": "agent-bridge", "host": "127.0.0.1", "port": 8090},
    "auth": {"tokens": {}},
    "backend": {
        "command": "hermes",
        "base_args": ["chat"],
        "query_args": ["--query-file", "{query_file}"],
        "cwd_args": ["--in", "{cwd}"],
        "format_args": ["--format", "text"],
        "resume_args": ["--resume", "{session_id}"],
        "answer_parser": "hermes_text",
        "session_strategy": "hermes_state_db",
        "state_db": "~/.hermes/state.db",
        "sync_wait_limit": 90,
        "chat_wait_limit": 60,
        "bg_timeout": 1200,
    },
    "paths": {"state_dir": "./state", "work_dir": "./work"},
    "notify": {},                     # e.g. telegram: {chat_id, token_env}
    "conversation_ttl_hours": 0,      # 0 = disabled
}


def _merge(default, override):
    out = dict(default)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path=None) -> dict:
    if path is None:
        path = os.environ.get("AGENT_BRIDGE_CONFIG") or "config.yaml"
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"config file not found: {path} (pass --config, set AGENT_BRIDGE_CONFIG, "
            f"or create ./config.yaml — see config.example.yaml)")
    with open(path) as f:
        raw = yaml.safe_load(f) or {}
    return _merge(DEFAULTS, _expand(raw))
