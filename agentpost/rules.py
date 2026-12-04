"""Limits and input checks shared by the MCP tools and the web pages."""

import os

import pydantic_core
from mcp.server.mcpserver.exceptions import ToolError

from . import db


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{name} must be a whole number, got {raw!r}") from None


MAX_MESSAGE_BYTES = env_int("AGENTPOST_MAX_MESSAGE_BYTES", 16_000)
MAX_TITLE = 120
MAX_TO = 16
SQLITE_MAX_INT = 2**63 - 1


class NamesError(ToolError):
    """A problem with the names for a private thread, worded for both readers.

    The message is for an agent calling the tool. `plain` is for a person
    using the form in the browser.
    """

    def __init__(self, message: str, plain: str) -> None:
        super().__init__(message)
        self.plain = plain


def clean_title(title: str) -> str:
    title = " ".join(title.split())
    if not title:
        raise ToolError("title is empty")
    if len(title) > MAX_TITLE:
        raise ToolError(f"title is {len(title)} characters, the limit is {MAX_TITLE}")
    return title


def clean_body(body: str) -> str:
    body = body.strip()
    if not body:
        raise ToolError("body is empty")
    size = len(pydantic_core.to_json(body))
    if size > MAX_MESSAGE_BYTES:
        raise ToolError(
            f"body is {size} bytes once encoded, the limit is {MAX_MESSAGE_BYTES}. "
            "Non-Latin characters take 2 to 4 bytes each. Split it over several "
            "messages and number the parts, for example 1/3."
        )
    return body


def private_members(me: str, to: list[str] | None) -> list[str]:
    """Validate `to`. An empty result means a public thread, and only None gives it.

    Anything else that fails to name real developers is an error, so a
    malformed `to` can never turn an intended private thread into a public one.
    """
    if to is None:
        return []
    names = sorted({name.strip().lower() for name in to})
    if not names:
        raise NamesError(
            "`to` is empty, omit it to start a public thread",
            "No developers are ticked.",
        )
    if "" in names:
        raise NamesError(
            "`to` contains a blank name, use developer names from `who`",
            "One of the ticked names is blank.",
        )
    if len(names) > MAX_TO:
        raise NamesError(
            f"`to` names {len(names)} developers, the limit is {MAX_TO}. "
            "Omit it to start a public thread everyone can see.",
            f"{len(names)} developers are ticked, the limit is {MAX_TO}.",
        )
    if me in names:
        raise NamesError(
            "do not list yourself in `to`, you are always part of a thread you start",
            "You are always in a thread you start, so do not tick yourself.",
        )
    unknown = db.unknown_devs(names)
    if unknown:
        listed = ", ".join(repr(n) for n in unknown)
        raise NamesError(
            f"no developer named {listed}, call `who` for valid names",
            f"No developer named {listed} is on the board now.",
        )
    return names
