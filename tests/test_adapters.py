"""Backend adapter against the fake CLI (examples/dummy-agent.sh) — the tests
never touch a real agent: the bridge must be agent-agnostic."""
from pathlib import Path

import pytest

from agent_bridge_mcp.adapters import Backend, build_parser, hermes_text_parser

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture()
def dummy_backend(tmp_path):
    return Backend({
        "command": "bash",
        "base_args": [str(REPO / "examples" / "dummy-agent.sh")],
        "query_args": ["--query-file", "{query_file}"],
        "cwd_args": ["--in", "{cwd}"],
        "resume_args": ["--resume", "{session_id}"],
        "answer_parser": "hermes_text",
        "session_strategy": "none",
    }, str(tmp_path / "state"), str(tmp_path / "work"))


def test_hermes_text_parser_extracts_body():
    raw = "▮ some intro\n☤ Hermes\nthe actual answer\n──────────\ntail noise"
    assert hermes_text_parser(raw) == "the actual answer"


def test_parser_passthrough_without_banner():
    assert hermes_text_parser("plain output") == "plain output"


def test_regex_parser_last_match():
    parse = build_parser({"answer_regex": r"^value=(\d+)$"})
    assert parse("value=1\nvalue=42") == "42"


def test_dummy_turn_runs_and_parses(dummy_backend, tmp_path):
    cwd = dummy_backend.work_dir("tester")
    answer, pending = dummy_backend.start_turn("what is 2+2", 20, None, cwd)
    assert pending is None
    assert "answer-to: what is 2+2" in answer


def test_per_client_work_dirs_isolated(dummy_backend):
    cwd_a = dummy_backend.work_dir("client-a")
    cwd_b = dummy_backend.work_dir("client-b")
    assert cwd_a != cwd_b
    Path(cwd_a, "marker.txt").write_text("a")
    assert not Path(cwd_b, "marker.txt").exists()


def test_timeout_returns_pending(dummy_backend):
    slow = Backend({
        "command": "sleep", "base_args": ["30"], "query_args": [],
        "cwd_args": [], "answer_parser": "hermes_text",
        "session_strategy": "none",
    }, dummy_backend.sessions.dir.parent, dummy_backend.work_base)
    answer, pending = slow.start_turn("q", 1, None, str(tmp_path_cwd(dummy_backend)))
    assert answer is None and pending is not None
    proc, qf, out_f = pending
    proc.kill()
    slow.finish(qf, out_f, None, None)


def tmp_path_cwd(backend):
    return backend.work_dir("slow")


def test_unknown_parser_rejected():
    with pytest.raises(ValueError):
        build_parser({"answer_parser": "nope"})
