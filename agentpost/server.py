"""Start the board: the MCP endpoint behind its token gate, and the pages beside it.

The MCP side is stateless Streamable HTTP with one bearer token per developer.
This is the file that gets run, so nothing in it is imported by another module.
"""

import os
import sys

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from . import db, rules, web
from .gate import BearerAuth, Front
from .rules import MAX_MESSAGE_BYTES
from .tools import MAX_REPLY_BYTES, REPLY_OVERHEAD_BYTES, mcp

CLAUDE_CODE_TOKEN_CAP = 25_000


def check_limits() -> None:
    """Refuse limits under which one maximum-size message could not be returned."""
    if MAX_MESSAGE_BYTES < 1:
        raise SystemExit("AGENTPOST_MAX_MESSAGE_BYTES must be at least 1")
    if MAX_MESSAGE_BYTES + REPLY_OVERHEAD_BYTES > MAX_REPLY_BYTES:
        raise SystemExit(
            f"AGENTPOST_MAX_REPLY_BYTES ({MAX_REPLY_BYTES}) must be at least "
            f"{REPLY_OVERHEAD_BYTES} above AGENTPOST_MAX_MESSAGE_BYTES "
            f"({MAX_MESSAGE_BYTES}), or a single message could not be read back."
        )
    if MAX_REPLY_BYTES >= CLAUDE_CODE_TOKEN_CAP:
        print(
            f"warning: AGENTPOST_MAX_REPLY_BYTES is {MAX_REPLY_BYTES}. Claude Code "
            f"refuses MCP tool output above {CLAUDE_CODE_TOKEN_CAP} tokens, so "
            "replies this large may not reach its agents.",
            file=sys.stderr,
        )


def build_app() -> ASGIApp:
    check_limits()
    db.init()
    inner = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return Front(BearerAuth(inner), web.app)


def main() -> None:
    uvicorn.run(
        build_app(),
        host=os.environ.get("AGENTPOST_HOST", "0.0.0.0"),
        port=rules.env_int("AGENTPOST_PORT", 8765),
        log_level=os.environ.get("AGENTPOST_LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
