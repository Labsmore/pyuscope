"""
Shared token access control (ASGI middleware, covers websockets too)

The token is accepted from (first match):
-Authorization: Bearer <token> header
-?token=<token> query parameter. Also sets a cookie so a browser opened with
 http://host:port/?token=<token> keeps working (page requests, websockets)
-pyuscope_token cookie
"""

from http.cookies import SimpleCookie
from urllib.parse import parse_qs
import hmac

COOKIE_NAME = "pyuscope_token"


def token_matches(token, candidate):
    if candidate is None:
        return False
    return hmac.compare_digest(token.encode("utf-8"),
                               candidate.encode("utf-8"))


class TokenAuthMiddleware:

    def __init__(self, app, token):
        assert token
        self.app = app
        self.token = token

    def scope_tokens(self, scope):
        """
        Yields (source, candidate token)
        """
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        if auth.lower().startswith("bearer "):
            yield "header", auth[7:].strip()
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        for val in query.get("token", []):
            yield "query", val
        cookie_header = headers.get(b"cookie")
        if cookie_header:
            cookie = SimpleCookie()
            try:
                cookie.load(cookie_header.decode("latin-1"))
            except Exception:
                return
            if COOKIE_NAME in cookie:
                yield "cookie", cookie[COOKIE_NAME].value

    def check(self, scope):
        """
        Returns the matching source or None
        """
        for source, candidate in self.scope_tokens(scope):
            if token_matches(self.token, candidate):
                return source
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        source = self.check(scope)
        if source is None:
            if scope["type"] == "websocket":
                # Policy violation, before accepting
                await send({"type": "websocket.close", "code": 1008})
                return
            body = b'{"detail": "Missing or bad token. Open the page with ?token=<token>"}'
            await send({
                "type":
                "http.response.start",
                "status":
                401,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())],
            })
            await send({"type": "http.response.body", "body": body})
            return
        if source != "query" or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        cookie = f"{COOKIE_NAME}={self.token}; Path=/; HttpOnly; SameSite=Strict"

        async def send_cookie(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    (b"set-cookie", cookie.encode("latin-1"))
                ]
            await send(message)

        await self.app(scope, receive, send_cookie)
