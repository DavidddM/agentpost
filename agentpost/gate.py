"""What stands in front of the board: the token check and the path routing."""

import anyio.to_thread
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import db


class BearerAuth:
    """Let only authenticated POSTs through to the MCP app, with the dev attached.

    GET is refused because in stateless mode it would open an event stream
    that never carries a message, and a tunnel cuts such an idle stream.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        if scope["path"] == "/healthz":
            await PlainTextResponse("ok")(scope, receive, send)
            return
        header = Headers(scope=scope).get("authorization", "")
        scheme, _, token = header.partition(" ")
        token = token.strip()
        dev = None
        if scheme.lower() == "bearer" and token:
            dev = await anyio.to_thread.run_sync(db.dev_for_token, token)
        if dev is None:
            response = JSONResponse(
                {"error": "missing or invalid bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        if scope["method"] != "POST":
            response = PlainTextResponse(
                "Method Not Allowed", status_code=405, headers={"Allow": "POST"}
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["dev"] = dev
        await self.app(scope, receive, send)


class Front:
    """Send /mcp and /healthz to the token gate and every other path to the pages."""

    def __init__(self, gate: ASGIApp, pages: ASGIApp) -> None:
        self.gate = gate
        self.pages = pages

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        for_gate = path in ("/mcp", "/healthz") or path.startswith("/mcp/")
        if scope["type"] != "http" or for_gate:
            await self.gate(scope, receive, send)
        else:
            await self.pages(scope, receive, send)
