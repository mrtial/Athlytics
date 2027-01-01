"""Keeps strangers from filling a small server's memory or disk in remote mode."""
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import ensure_app_schema
from app.dependencies import is_authenticated
from app.mcp_http import MCP_PATH
from core.storage.db import connect

MAX_ANONYMOUS_BODY_BYTES = 1024 * 1024


class AnonymousBodyLimit:
    """Stops reading a request body after 1 MB unless the sender is signed in.

    FastAPI reads the whole body before a route checks who sent it. Uploads by
    the athlete stay unlimited, since a health export can be very large.
    """

    def __init__(self, app: ASGIApp):
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # /mcp checks its own key before reading anything.
        if scope["type"] != "http" or scope["path"] == MCP_PATH:
            await self._app(scope, receive, send)
            return

        received = 0
        trusted = False

        async def limited_receive() -> Message:
            nonlocal received, trusted
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_ANONYMOUS_BODY_BYTES and not trusted:
                trusted = await run_in_threadpool(_is_authenticated, Request(scope))
                if not trusted:
                    raise HTTPException(status_code=413, detail="request too large")
            return message

        await self._app(scope, limited_receive, send)


def _is_authenticated(request: Request) -> bool:
    conn = connect(request.app.state.db_path)
    try:
        ensure_app_schema(conn)
        return is_authenticated(request, conn)
    finally:
        conn.close()
