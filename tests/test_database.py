"""The database file: first use, concurrent writers, and files that cannot be used."""

import sqlite3
import time

import anyio
import httpx2
import pytest
from support import (
    V2_MESSAGES,
    V2_TOKENS,
    bodies,
    call,
    make_v2_database,
    rows_of,
    shape,
    titles,
)

from agentpost import db

pytestmark = pytest.mark.anyio


def test_concurrent_first_use_of_a_new_database(cold_board, tmp_path):
    board = cold_board
    for attempt in range(5):
        board.env["AGENTPOST_DB"] = str(tmp_path / f"fresh{attempt}.sqlite")
        procs = [board.spawn_admin("add", f"dev{i}") for i in range(8)]
        results = [(p.communicate(), p.returncode) for p in procs]
        for (_, stderr), returncode in results:
            assert returncode == 0, stderr
        listing = board.admin("list").stdout
        assert all(f"dev{i}" in listing for i in range(8))


def test_server_and_admin_can_initialise_a_new_database_together(cold_board):
    board = cold_board
    adders = [board.spawn_admin("add", f"dev{i}") for i in range(4)]
    board.start()
    for proc in adders:
        _, stderr = proc.communicate()
        assert proc.returncode == 0, stderr
    assert board.proc.poll() is None
    assert board.admin("list").returncode == 0


def test_database_from_another_schema_version_is_refused_clearly(cold_board):
    board = cold_board
    old = sqlite3.connect(board.db)
    old.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
    old.commit()
    old.close()
    out = board.admin("list")
    assert out.returncode != 0
    assert "different agentpost version" in out.stderr
    assert "Traceback" not in out.stderr


async def test_an_older_database_is_upgraded_and_keeps_every_row(cold_board):
    board = cold_board
    make_v2_database(board.db)
    before = rows_of(board.db)
    backup = board.db.with_name(board.db.name + ".v2.backup")

    out = board.admin("list")
    assert out.returncode == 0, out.stderr
    assert "from schema 2 to 3" in out.stderr and str(backup) in out.stderr
    assert "Upgraded" not in board.admin("list").stderr

    assert shape(backup)["version"] == 2 and rows_of(backup) == before
    after = rows_of(board.db)
    assert [row[:5] for row in after.pop("messages")] == before.pop("messages")
    assert after == before

    board.start()
    ana_t, beka_t, gio_t = V2_TOKENS.values()
    async with (
        board.client(ana_t) as ana,
        board.client(beka_t) as beka,
        board.client(gio_t) as gio,
    ):
        new = {t["title"]: t["new"] for t in (await call(ana, "inbox"))["threads"]}
        assert new == {"private": 1}
        new = {t["title"]: t["new"] for t in (await call(beka, "inbox"))["threads"]}
        assert new == {"open": 2, "private": 1}
        assert (await call(gio, "inbox"))["threads"] == []
        assert titles(await call(gio, "threads")) == ["open"]
        opened = await call(gio, "read", thread_id=1)
        assert bodies(opened) == [body for _, tid, _, body in V2_MESSAGES if tid == 1]
        assert [m["via_web"] for m in opened["messages"]] == [False, False, False]
        await call(beka, "reply", thread_id=2, body="after the upgrade")
        assert bodies(await call(ana, "read", thread_id=2, since_id=5)) == [
            "after the upgrade"
        ]


def test_an_upgraded_database_has_the_shape_of_a_new_one(cold_board, tmp_path):
    board = cold_board
    make_v2_database(board.db)
    assert board.admin("list").returncode == 0
    upgraded = shape(board.db)
    board.env["AGENTPOST_DB"] = str(tmp_path / "new.sqlite")
    assert board.admin("list").returncode == 0
    assert upgraded == shape(tmp_path / "new.sqlite")
    assert upgraded["version"] == db.SCHEMA_VERSION
    assert sorted(db.MIGRATIONS) == list(range(2, db.SCHEMA_VERSION))


def test_a_failed_upgrade_changes_nothing(tmp_path, monkeypatch, capsys):
    path = tmp_path / "board.sqlite"
    monkeypatch.setenv("AGENTPOST_DB", str(path))
    make_v2_database(path)
    before = shape(path), rows_of(path)
    steps = db.MIGRATIONS
    broken = (*steps[2], "ALTER TABLE no_such_table ADD COLUMN x")
    monkeypatch.setattr(db, "MIGRATIONS", {2: broken})
    with pytest.raises(SystemExit) as stopped:
        db.init()
    assert "nothing was changed" in str(stopped.value)
    assert "no_such_table" in str(stopped.value)
    assert (shape(path), rows_of(path)) == before

    monkeypatch.setattr(db, "MIGRATIONS", steps)
    db.init()
    assert shape(path)["version"] == db.SCHEMA_VERSION
    assert "Upgraded" in capsys.readouterr().err
    assert db.dev_for_token(V2_TOKENS["ana"]) == "ana"


def test_an_upgrade_that_cannot_keep_a_copy_does_not_start(tmp_path, monkeypatch):
    path = tmp_path / "board.sqlite"
    monkeypatch.setenv("AGENTPOST_DB", str(path))
    make_v2_database(path)
    before = shape(path), rows_of(path)
    db.backup_path(2).mkdir()
    with pytest.raises(SystemExit) as stopped:
        db.init()
    assert "nothing was changed" in str(stopped.value)
    assert (shape(path), rows_of(path)) == before
    assert not list(tmp_path.glob("*.partial"))


def test_a_database_newer_than_this_build_is_refused(cold_board):
    board = cold_board
    make_v2_database(board.db)
    newer = sqlite3.connect(board.db)
    newer.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    newer.close()
    before = shape(board.db), rows_of(board.db)
    for out in (board.admin("list"), board.run_server()):
        assert out.returncode != 0
        assert "different agentpost version" in out.stderr
        assert "Run the build that wrote it" in out.stderr
        assert "Traceback" not in out.stderr
    assert (shape(board.db), rows_of(board.db)) == before
    assert not list(board.db.parent.glob("*.backup*"))


def test_processes_starting_together_upgrade_once_and_keep_the_old_copy(cold_board):
    board = cold_board
    make_v2_database(board.db)
    before = rows_of(board.db)
    procs = [board.spawn_admin("list") for _ in range(6)]
    board.start()
    results = [(p.communicate(), p.returncode) for p in procs]
    for (_, stderr), returncode in results:
        assert returncode == 0, stderr
    assert sum("Upgraded" in stderr for (_, stderr), _ in results) <= 1
    backup = board.db.with_name(board.db.name + ".v2.backup")
    assert shape(backup)["version"] == 2 and rows_of(backup) == before
    assert shape(board.db)["version"] == db.SCHEMA_VERSION


def test_a_file_that_is_not_a_database_is_refused_clearly(cold_board):
    board = cold_board
    board.db.write_bytes(b"this is not an SQLite file, whatever its name says\n" * 4)
    for out in (board.admin("list"), board.admin("add", "ana"), board.run_server()):
        assert out.returncode != 0
        assert f"cannot use the database at {board.db}" in out.stderr
        assert "Traceback" not in out.stderr


def test_a_database_path_that_cannot_be_created_is_refused_clearly(cold_board):
    board = cold_board
    blocker = board.db.parent / "a-file-not-a-folder"
    blocker.write_text("in the way")
    board.env["AGENTPOST_DB"] = str(blocker / "board.sqlite")
    for out in (board.admin("list"), board.run_server()):
        assert out.returncode != 0
        assert "cannot use the database at" in out.stderr
        assert "Traceback" not in out.stderr


def test_adding_the_same_name_twice_at_once_fails_cleanly(board):
    for attempt in range(5):
        procs = [board.spawn_admin("add", f"twin{attempt}") for _ in range(6)]
        results = [(p.communicate(), p.returncode) for p in procs]
        assert sorted(code for _, code in results) == [0, 1, 1, 1, 1, 1]
        for (_, stderr), returncode in results:
            assert "Traceback" not in stderr
            assert returncode == 0 or "already exists" in stderr


async def test_a_stuck_writer_stalls_neither_health_checks_nor_reads(board):
    ana_t, beka_t = board.token("add", "ana"), board.token("add", "beka")
    health_url = f"{board.base}/healthz"

    def timed(fn):
        started = time.monotonic()
        return fn(), time.monotonic() - started

    async with board.client(ana_t) as ana, board.client(beka_t) as beka:
        tid = (await call(ana, "start_thread", title="t", body="m1"))["thread_id"]
        lock = sqlite3.connect(board.db, isolation_level=None)
        try:
            lock.execute("UPDATE devs SET last_seen_at = '2000-01-01T00:00:00Z'")
            lock.execute("BEGIN IMMEDIATE")
            statuses: list[int] = []

            async def authenticated_request():
                status = await anyio.to_thread.run_sync(board.post_raw, ana_t)
                statuses.append(status)

            async with anyio.create_task_group() as tg:
                tg.start_soon(authenticated_request)
                await anyio.sleep(0.3)
                health, stall = await anyio.to_thread.run_sync(
                    timed, lambda: httpx2.get(health_url, timeout=30)
                )
            assert health.status_code == 200
            assert stall < 1.5, f"/healthz took {stall:.1f}s behind a locked database"
            assert statuses == [200]

            with anyio.fail_after(3):
                assert titles(await call(beka, "threads")) == ["t"]
                assert bodies(await call(beka, "read", thread_id=tid)) == ["m1"]

            async def blocked_write():
                await call(ana, "reply", thread_id=tid, body="m2")

            async with anyio.create_task_group() as tg:
                tg.start_soon(blocked_write)
                await anyio.sleep(0.5)
                assert bodies(await call(beka, "read", thread_id=tid)) == ["m1"]
                lock.execute("ROLLBACK")
            assert bodies(await call(beka, "read", thread_id=tid)) == ["m1", "m2"]
        finally:
            lock.close()
