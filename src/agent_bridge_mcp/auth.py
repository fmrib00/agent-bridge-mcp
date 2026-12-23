"""In-app Bearer authentication with token -> client-name mapping.

Unlike a plain shared token, each token maps to a client identity. The mapped
name is the client for all tool calls on that connection (a `client` tool
argument naming anyone else is rejected), which is what drives per-client session
isolation — mirroring what an nginx `map` used to do in deployments that
authenticated at the reverse proxy.
"""
import contextvars
import hmac

# set by the ASGI auth middleware on every request
_auth_client: contextvars.ContextVar[str] = contextvars.ContextVar("auth_client")


def current_client(fallback: str = "default") -> str:
    """Client identity authenticated for this request (or fallback outside HTTP)."""
    return _auth_client.get(fallback)


class Authenticator:
    def __init__(self, token_map: dict[str, str]):
        if not token_map:
            raise ValueError("auth.tokens is empty — add at least one "
                             "'<token>: <client-name>' entry (tokens support ${ENV_VAR})")
        self._token_map = {
            str(token): str(name) for token, name in token_map.items()}

    def check(self, authorization_header: str | None):
        """Return the mapped client name, or None if unauthorized."""
        if not authorization_header:
            return None
        parts = authorization_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        token = parts[1].strip()
        for cand, name in self._token_map.items():
            if hmac.compare_digest(cand, token):
                return name
        return None


async def _unauthorized_response(send):
    body = b'{"error":"unauthorized"}'
    headers = [(b"content-type", b"application/json"),
               (b"content-length", str(len(body)).encode()),
               (b"www-authenticate", b"Bearer")]
    await send({"type": "http.response.start", "status": 401, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def auth_middleware(app, auth: Authenticator):
    """ASGI middleware: verify Bearer on every HTTP request and bind the client."""
    async def middleware(scope, receive, send):
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        client = auth.check(headers.get(b"authorization", b"").decode("latin-1"))
        if client is None:
            await _unauthorized_response(send)
            return
        token = _auth_client.set(client)
        try:
            await app(scope, receive, send)
        finally:
            _auth_client.reset(token)
    return middleware
