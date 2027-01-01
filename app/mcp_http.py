"""Serves the MCP tools over HTTPS in remote mode, behind an API key."""
import hmac

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

MCP_PATH = "/mcp"


class ApiKeyGuard:
    """Refuses any request without the key before the MCP library sees it."""

    def __init__(self, app: ASGIApp, api_key: str):
        self._app = app
        self._api_key = api_key.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._has_key(Headers(scope=scope)):
            await self._app(scope, receive, send)
            return
        response = JSONResponse(
            {"error": "Missing or wrong API key"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)

    def _has_key(self, headers: Headers) -> bool:
        scheme, _, token = headers.get("authorization", "").partition(" ")
        presented = [headers.get("x-api-key", "")]
        if scheme.lower() == "bearer":
            presented.append(token.strip())
        # Compared as bytes: compare_digest raises on non-ASCII text.
        return any([hmac.compare_digest(key.encode(), self._api_key) for key in presented])


def build_mcp_route(api_key: str) -> tuple[Route, StreamableHTTPSessionManager]:
    """Returns the /mcp route, and the session manager whose run() must wrap
    the app's lifetime.

    The library's own app isn't mounted, because that would skip its startup
    and redirect /mcp to /mcp/. Its route is reused behind the key check. Only
    POST is allowed: a GET would open a stream that never ends.
    """
    # Imported here so a local install doesn't load the MCP tools.
    from mcp_server.server import mcp

    library_app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        json_response=True,
        stateless_http=True,
        # Protects servers that have no login, by only accepting localhost
        # addresses. The API key does that job here.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    endpoint = next(route.endpoint for route in library_app.routes if getattr(route, "path", None) == MCP_PATH)
    return Route(MCP_PATH, endpoint=ApiKeyGuard(endpoint, api_key), methods=["POST"]), mcp.session_manager
