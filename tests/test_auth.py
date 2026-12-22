"""In-app Bearer auth: token -> client mapping + ASGI middleware."""
import asyncio

import pytest

from agent_bridge_mcp.auth import Authenticator, auth_middleware, current_client


def test_valid_token_maps_client():
    a = Authenticator({"tok-tim": "tim", "tok-claude": "claude"})
    assert a.check("Bearer tok-tim") == "tim"
    assert a.check("Bearer tok-claude") == "claude"


def test_invalid_missing_malformed():
    a = Authenticator({"tok": "x"})
    assert a.check("Bearer wrong") is None
    assert a.check(None) is None
    assert a.check("") is None
    assert a.check("tok") is None            # missing Bearer scheme
    assert a.check("Basic tok") is None


def test_empty_token_map_rejected():
    with pytest.raises(ValueError):
        Authenticator({})


def _receive():
    async def receive():
        return {"type": "http.request", "body": b""}
    return receive


def test_middleware_binds_client_and_rejects_bad_tokens():
    captured = {}

    async def ok_app(scope, receive, send):
        captured["client"] = current_client("fallback")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def send_collect(msg):
        if msg["type"] == "http.response.start":
            captured["status"] = msg["status"]

    app = auth_middleware(ok_app, Authenticator({"tok": "tim"}))

    # missing auth -> 401, app never runs
    captured.clear()
    asyncio.run(app({"type": "http", "headers": []}, _receive(), send_collect))
    assert captured["status"] == 401
    assert "client" not in captured

    # valid auth -> passes through with the mapped client bound
    captured.clear()
    captured["status"] = None
    scope_ok = {"type": "http", "headers": [(b"authorization", b"Bearer tok")]}
    asyncio.run(app(scope_ok, _receive(), send_collect))
    assert captured["status"] == 200
    assert captured["client"] == "tim"
