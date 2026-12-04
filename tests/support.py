"""Small helpers shared by the test modules."""

import hashlib
import sqlite3
from pathlib import Path

from mcp import Client

SCHEMA_V2 = (
    """
    CREATE TABLE IF NOT EXISTS devs (
        name         TEXT PRIMARY KEY,
        token_hash   TEXT NOT NULL UNIQUE,
        created_at   TEXT NOT NULL,
        revoked_at   TEXT,
        last_seen_at TEXT,
        baseline_id  INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS threads (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        title      TEXT NOT NULL,
        private    INTEGER NOT NULL DEFAULT 0,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS thread_members (
        thread_id INTEGER NOT NULL REFERENCES threads (id),
        dev       TEXT NOT NULL,
        PRIMARY KEY (thread_id, dev)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id  INTEGER NOT NULL REFERENCES threads (id),
        sender     TEXT NOT NULL,
        body       TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS messages_thread ON messages (thread_id, id)",
    """
    CREATE TABLE IF NOT EXISTS thread_reads (
        thread_id    INTEGER NOT NULL REFERENCES threads (id),
        dev          TEXT NOT NULL,
        last_read_id INTEGER NOT NULL,
        PRIMARY KEY (thread_id, dev)
    )
    """,
)
V2_TOKENS = {"ana": "token-of-ana", "beka": "token-of-beka", "gio": "token-of-gio"}
V2_MESSAGES = (
    (1, 1, "ana", "open one"),
    (2, 1, "beka", "open two ქართული"),
    (3, 1, "ana", "open three"),
    (4, 2, "beka", "private four"),
    (5, 2, "ana", "private five"),
)


def make_v2_database(path: Path) -> None:
    """Write a board as agentpost 0.3 left it: schema 2, with no `via_web` column.

    Thread 1 is open, thread 2 is private to ana and beka. Ana has read thread
    1 up to message 2, beka thread 2 up to message 4, and gio joined after
    message 3.
    """
    at = "2026-01-01T00:00:00Z"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    for statement in SCHEMA_V2:
        conn.execute(statement)
    conn.executemany(
        "INSERT INTO devs (name, token_hash, created_at, baseline_id) "
        "VALUES (?, ?, ?, ?)",
        [
            (name, hashlib.sha256(token.encode()).hexdigest(), at, baseline)
            for (name, token), baseline in zip(V2_TOKENS.items(), (0, 0, 3))
        ],
    )
    conn.executemany(
        "INSERT INTO threads (id, title, private, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [(1, "open", 0, "ana", at), (2, "private", 1, "beka", at)],
    )
    conn.executemany("INSERT INTO thread_members VALUES (2, ?)", [("ana",), ("beka",)])
    conn.executemany(
        "INSERT INTO messages (id, thread_id, sender, body, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [(*message, at) for message in V2_MESSAGES],
    )
    conn.executemany(
        "INSERT INTO thread_reads VALUES (?, ?, ?)", [(1, "ana", 2), (2, "beka", 4)]
    )
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()


def shape(path: Path) -> dict:
    """The schema version, columns and indexes of a database file."""
    conn = sqlite3.connect(path)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            "version": conn.execute("PRAGMA user_version").fetchone()[0],
            "columns": {
                table: [row[1:] for row in conn.execute(f"PRAGMA table_info({table})")]
                for table in tables
            },
            "indexes": sorted(
                conn.execute(
                    "SELECT name, tbl_name FROM sqlite_master "
                    "WHERE type = 'index' AND sql IS NOT NULL"
                )
            ),
        }
    finally:
        conn.close()


def rows_of(path: Path) -> dict:
    """Every row of every table, to compare a board before and after."""
    conn = sqlite3.connect(path)
    try:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
            for table in shape(path)["columns"]
        }
    finally:
        conn.close()


async def call(client: Client, tool: str, **args):
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content


async def call_text(client: Client, tool: str, **args) -> str:
    """The reply exactly as an agent receives it."""
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.content[0].text


async def call_error(client: Client, tool: str, **args) -> str:
    result = await client.call_tool(tool, args)
    assert result.is_error
    return result.content[0].text


def bodies(read: dict) -> list[str]:
    return [m["body"] for m in read["messages"]]


def titles(listing: dict) -> list[str]:
    return [t["title"] for t in listing["threads"]]
