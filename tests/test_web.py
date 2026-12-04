"""The browser pages, driven over HTTP the way a browser would."""

import sqlite3

import httpx2
import pytest
from support import bodies, call, titles

from agentpost import web

pytestmark = pytest.mark.anyio

HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(2)>\"'&"
MARKUP_THAT_MUST_NOT_APPEAR = ("<script>alert", "<img", "onerror=alert(2)>")
WEB_TAG = '<span class="tag web">web</span>'
AGENT_TAG = '<span class="tag">agent</span>'


OPENED: list[httpx2.Client] = []


@pytest.fixture(autouse=True)
def close_browsers():
    yield
    while OPENED:
        OPENED.pop().close()


def browser(board, token: str | None = None, **headers: str) -> httpx2.Client:
    """A browser on one of the board's own pages, signed in if given a token."""
    client = httpx2.Client(
        base_url=board.base,
        cookies={web.COOKIE: token} if token else None,
        headers={"Origin": board.base, **headers},
    )
    OPENED.append(client)
    return client


def start(client: httpx2.Client, title: str, body: str, *to: str) -> int:
    """Start a thread from the new-thread form and return its id."""
    form = {"title": title, "body": body, "to": list(to)}
    response = client.post("/threads/new", data=form)
    assert response.status_code == 303, response.text
    return int(response.headers["location"].rsplit("/", 1)[1])


def shown(page: str) -> int:
    return page.count('<article class="message"')


def test_a_visitor_who_is_not_signed_in_sees_only_the_sign_in_page(board):
    ana = browser(board, board.token("add", "ana"))
    tid = start(ana, "t", "m1")
    for visitor in (browser(board), browser(board, "not-a-token")):
        assert visitor.get("/").headers["location"] == "/login"
        for path in ("/threads/new", f"/threads/{tid}"):
            response = visitor.get(path)
            assert response.status_code == 303
            assert response.headers["location"] == f"/login?next={path}"
        updates = f"/updates/threads/{tid}?after=0"
        for path in ("/updates/threads", updates, "/updates/devs"):
            response = visitor.get(path)
            assert response.status_code == 401
            assert "m1" not in response.text and "ana" not in response.text
        for path in (f"/threads/{tid}", "/threads/new", "/threads/999"):
            response = visitor.post(path, data={"title": "x", "body": "sneaked in"})
            assert response.status_code == 401
            assert "m1" not in response.text and "ana" not in response.text
        assert "Sign in" in visitor.get("/login").text
    page = ana.get(f"/threads/{tid}").text
    assert shown(page) == 1 and "sneaked in" not in ana.get("/").text


def test_paths_the_pages_do_not_have_are_not_found(board):
    paths = (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-authorization-server",
        "/register",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/mcpx",
        "/threads/1/extra",
        "/static/../server.py",
        "/static/app.py",
    )
    for visitor in (browser(board), browser(board, board.token("add", "ana"))):
        for path in paths:
            assert visitor.get(path).status_code == 404, path
            assert visitor.post(path, data={"a": "b"}).status_code in (404, 405)


def test_signing_in_stores_the_token_where_page_scripts_cannot_read_it(board):
    token = board.token("add", "ana")
    visitor = browser(board)
    refused = visitor.post("/login", data={"token": token + "x"})
    assert refused.status_code == 401 and "set-cookie" not in refused.headers
    assert "not valid" in refused.text
    assert visitor.post("/login", data={"token": ""}).status_code == 401

    accepted = visitor.post("/login", data={"token": f"  {token}\n"})
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/?fresh=1"
    cookie = accepted.headers["set-cookie"]
    assert cookie.startswith(f"{web.COOKIE}={token};")
    flags = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "secure", "samesite=lax", "path=/"} <= flags

    page = browser(board, token).get("/")
    assert page.status_code == 200 and "Signed in as <strong>ana</strong>" in page.text
    assert token not in page.text
    assert browser(board, token).get("/login").headers["location"] == "/"
    assert browser(board, token).get("/?fresh=1").headers["location"] == "/"


def test_signing_in_leads_back_to_the_page_that_was_asked_for(board):
    token = board.token("add", "ana")
    tid = start(browser(board, token), "t", "m1")
    page = f"/threads/{tid}"
    visitor = browser(board)
    asked = visitor.get(page)
    assert asked.headers["location"] == f"/login?next={page}"
    assert f'name="next" value="{page}"' in visitor.get(asked.headers["location"]).text
    wrong = visitor.post("/login", data={"token": "wrong", "next": page})
    assert wrong.status_code == 401 and f'name="next" value="{page}"' in wrong.text
    accepted = visitor.post("/login", data={"token": token, "next": page})
    assert accepted.headers["location"] == f"{page}?fresh=1"
    ana = browser(board, token)
    assert ana.get(f"{page}?fresh=1").headers["location"] == page
    assert ana.get(f"/login?next={page}").headers["location"] == page
    assert ana.get("/threads/new?fresh=1").headers["location"] == "/threads/new"
    elsewhere = (
        "https://evil.example",
        "//evil.example",
        "/\\evil.example",
        f"{page}/../../x",
        f"{page}?x=//evil.example",
        f"{page}\n",
        "/threads/" + "9" * 20,
        "/logout",
        "javascript:alert(1)",
    )
    for target in elsewhere:
        form = visitor.get("/login", params={"next": target}).text
        assert 'name="next" value="/"' in form, target
        sent = visitor.post("/login", data={"token": token, "next": target})
        assert sent.headers["location"] == "/?fresh=1", target
        assert ana.get("/login", params={"next": target}).headers["location"] == "/"


def test_a_post_sent_after_the_session_ended_is_handed_back_to_send_again(board):
    token = board.token("add", "ana")
    board.token("add", "beka")
    tid = start(browser(board, token), "t", "m1")
    visitor = browser(board, "not-a-token")
    reply = visitor.post(f"/threads/{tid}", data={"body": "kept\r\nreply"})
    assert reply.status_code == 401 and ">kept\nreply</textarea>" in reply.text
    assert f'action="/threads/{tid}"' in reply.text and 'name="title"' not in reply.text
    form = {"title": "kept title", "body": "kept body", "to": ["beka"]}
    new = visitor.post("/threads/new", data=form)
    assert new.status_code == 401 and 'action="/threads/new"' in new.text
    assert 'name="title" value="kept title"' in new.text
    assert 'name="to" value="beka"' in new.text and ">kept body</textarea>" in new.text

    ana = browser(board, token)
    assert shown(ana.get(f"/threads/{tid}").text) == 1
    assert ana.get("/").text.count('<article class="thread"') == 1
    again = ana.post(f"/threads/{tid}", data={"body": "kept\r\nreply"})
    assert again.headers["location"] == f"/threads/{tid}#m2"
    assert ana.post("/threads/new", data=form).status_code == 303
    assert "Only ana, beka" in ana.get("/").text


def test_a_browser_that_drops_the_cookie_is_told_so(board):
    token = board.token("add", "ana")
    visitor = browser(board)
    accepted = visitor.post("/login", data={"token": token})
    assert accepted.status_code == 303 and "set-cookie" in accepted.headers
    back = visitor.get(accepted.headers["location"])
    assert back.status_code == 303
    assert back.headers["location"] == "/login?cookie=dropped"
    told = visitor.get(back.headers["location"])
    assert told.status_code == 200 and "did not keep the sign-in cookie" in told.text
    plain = visitor.get("/login")
    assert "did not keep" not in plain.text and "not valid" not in plain.text
    assert visitor.get("/").headers["location"] == "/login"


def test_signing_out_and_revoking_both_end_the_session(board):
    token = board.token("add", "ana")
    ana = browser(board, token)
    left = ana.post("/logout")
    assert left.status_code == 303 and left.headers["location"] == "/login"
    assert left.headers["set-cookie"].startswith(f'{web.COOKIE}="";')
    assert "max-age=0" in left.headers["set-cookie"].lower()

    assert browser(board, token).get("/").status_code == 200
    new_token = board.token("rotate", "ana")
    assert browser(board, token).get("/").status_code == 303
    assert browser(board, new_token).get("/").status_code == 200
    assert board.admin("revoke", "ana").returncode == 0
    assert browser(board, new_token).get("/").status_code == 303
    assert browser(board, new_token).get("/updates/threads").status_code == 401


async def test_looking_at_the_pages_marks_nothing_read_and_is_not_agent_activity(
    board,
):
    ana_t, beka_t = board.token("add", "ana"), board.token("add", "beka")
    gio = browser(board, board.token("add", "gio"))
    async with board.client(ana_t) as ana, board.client(beka_t) as beka:
        tid = (await call(ana, "start_thread", title="t", body="m1"))["thread_id"]
        await call(ana, "reply", thread_id=tid, body="m2")
        for visitor in (browser(board, beka_t), gio):
            assert "2 new for your agents" in visitor.get("/").text
            assert shown(visitor.get(f"/threads/{tid}").text) == 2
            assert "2 new" in visitor.get("/updates/threads").text
            assert shown(visitor.get(f"/updates/threads/{tid}?after=0").text) == 2
        inbox = (await call(beka, "inbox"))["threads"]
        assert [(t["new"], t["new_since_id"]) for t in inbox] == [(2, 0)]
        seen = {d["name"]: d["last_seen"] for d in (await call(ana, "who"))["devs"]}
        assert seen["gio"] is None and seen["beka"] is not None


async def test_the_thread_list_shows_when_each_developers_agents_last_called(board):
    ana_t, beka_t = board.token("add", "ana"), board.token("add", "beka")
    board.token("add", "gio")
    async with board.client(beka_t) as beka:
        seen = {d["name"]: d["last_seen"] for d in (await call(beka, "who"))["devs"]}
    assert seen["beka"] and seen["ana"] is None
    ana = browser(board, ana_t)
    home = ana.get("/").text
    assert 'data-poll="/updates/devs"' in home
    for page in (home, ana.get("/updates/devs").text):
        assert page.count(f'<time datetime="{seen["beka"]}">') == 1
        assert "<strong>beka</strong>" in page and "<strong>gio</strong>" in page
        assert "<strong>ana</strong> (you)" in page and page.count("(you)") == 1
        assert page.count('<span class="never">never</span>') == 2
    async with board.client(beka_t) as beka:
        after = {d["name"]: d["last_seen"] for d in (await call(beka, "who"))["devs"]}
    assert after["ana"] is None


async def test_a_message_posted_on_the_web_is_marked_and_new_to_your_own_agents(
    board,
):
    ana_t, beka_t = board.token("add", "ana"), board.token("add", "beka")
    async with board.client(ana_t) as ana, board.client(beka_t) as beka:
        tid = (await call(ana, "start_thread", title="t", body="agent"))["thread_id"]
        assert bodies(await call(beka, "read", thread_id=tid)) == ["agent"]

        posted = browser(board, ana_t).post(
            f"/threads/{tid}", data={"body": "  typed by ana\r\nherself  "}
        )
        assert posted.status_code == 303
        assert posted.headers["location"] == f"/threads/{tid}#m2"

        for agent, read_up_to in ((beka, 1), (ana, 0)):
            (thread,) = (await call(agent, "inbox"))["threads"]
            assert (thread["new"], thread["new_since_id"]) == (1, read_up_to)
            assert (thread["last_from"], thread["last_via_web"]) == ("ana", True)
        got = await call(ana, "read", thread_id=tid)
        assert [(m["sender"], m["via_web"], m["body"]) for m in got["messages"]] == [
            ("ana", False, "agent"),
            ("ana", True, "typed by ana\nherself"),
        ]
        assert (await call(ana, "inbox"))["threads"] == []

        await call(ana, "reply", thread_id=tid, body="agent again")
        assert (await call(ana, "inbox"))["threads"] == []
        (thread,) = (await call(beka, "inbox"))["threads"]
        assert (thread["new"], thread["last_via_web"]) == (2, False)

        page = browser(board, beka_t).get(f"/threads/{tid}").text
        assert page.count(WEB_TAG) == 1 and page.count(AGENT_TAG) == 2


async def test_a_skipped_message_from_your_own_developer_stays_unread(board):
    ana_t = board.token("add", "ana")
    async with board.client(ana_t) as ana:
        tid = (await call(ana, "start_thread", title="t", body="agent"))["thread_id"]
        typed = browser(board, ana_t).post(f"/threads/{tid}", data={"body": "typed"})
        assert typed.status_code == 303
        await call(ana, "reply", thread_id=tid, body="agent again")
        assert bodies(await call(ana, "read", thread_id=tid, since_id=2)) == [
            "agent again"
        ]
        (thread,) = (await call(ana, "inbox"))["threads"]
        assert (thread["new"], thread["new_since_id"]) == (1, 0)


async def test_threads_started_in_the_browser_are_open_or_private_as_ticked(board):
    ana_t, beka_t, gio_t = (board.token("add", n) for n in ("ana", "beka", "gio"))
    ana = browser(board, ana_t)
    form = ana.get("/threads/new").text
    assert 'value="beka"' in form and 'value="gio"' in form
    assert 'value="ana"' not in form
    open_id = start(ana, "  for   everyone ", "open body")
    private_id = start(ana, "for beka", "private body", "beka")

    async with board.client(beka_t) as beka, board.client(gio_t) as gio:
        assert titles(await call(beka, "threads")) == ["for beka", "for everyone"]
        assert titles(await call(gio, "threads")) == ["for everyone"]
        listed = (await call(beka, "threads"))["threads"]
        (private,) = [t for t in listed if t["private"]]
        assert private["members"] == ["ana", "beka"] and private["started_by"] == "ana"
        opened = await call(gio, "read", thread_id=open_id)
        assert [(m["via_web"], m["body"]) for m in opened["messages"]] == [
            (True, "open body")
        ]

    outsider = browser(board, gio_t)
    assert "for beka" not in outsider.get("/").text
    assert "Only ana, beka" in browser(board, beka_t).get("/").text
    assert "All developers" in outsider.get(f"/threads/{open_id}").text
    for path in (f"/threads/{private_id}", f"/updates/threads/{private_id}?after=0"):
        assert outsider.get(path).status_code == 404
    refused = outsider.post(f"/threads/{private_id}", data={"body": "let me in"})
    assert refused.status_code == 404
    assert outsider.post(f"/threads/{private_id}", data={"body": ""}).status_code == 404
    assert shown(ana.get(f"/threads/{private_id}").text) == 1


def test_a_post_that_breaks_a_rule_comes_back_with_the_reason_and_the_draft(board):
    ana = browser(board, board.token("add", "ana"))
    board.token("add", "beka")
    tid = start(ana, "t", "m1")
    too_big = "ქ" * 300

    empty = ana.post(f"/threads/{tid}", data={"body": "  \r\n "})
    assert empty.status_code == 400 and "body is empty" in empty.text
    large = ana.post(f"/threads/{tid}", data={"body": too_big})
    assert large.status_code == 400 and "number the parts" in large.text
    assert f">{too_big}</textarea>" in large.text
    assert shown(ana.get(f"/threads/{tid}").text) == 1

    cases = (
        ({"title": " ", "body": "b"}, "title is empty"),
        ({"title": "x" * 121, "body": "b"}, "title is 121 characters"),
        ({"title": "kept title", "body": too_big}, "number the parts"),
        ({"title": "kept title", "body": "b", "to": ["nobody"]}, "No developer named"),
        ({"title": "kept title", "body": "b", "to": ["ana"]}, "do not tick yourself"),
        ({"title": "kept title", "body": "b", "to": [""]}, "names is blank"),
    )
    for form, reason in cases:
        response = ana.post("/threads/new", data={"to": ["beka"], **form})
        assert response.status_code == 400 and reason in response.text, reason
        assert "`who`" not in response.text and "`to`" not in response.text
    assert 'value="kept title"' in response.text
    crowd = [f"dev{n}" for n in range(17)]
    crowded = ana.post("/threads/new", data={"title": "t", "body": "b", "to": crowd})
    assert "17 developers are ticked, the limit is 16." in crowded.text
    kept = ana.post("/threads/new", data={"title": "t2", "body": "", "to": ["beka"]})
    assert 'value="beka" checked>' in kept.text
    assert ana.get("/").text.count('<article class="thread"') == 1


def test_ids_that_cannot_exist_are_not_found(board):
    ana = browser(board, board.token("add", "ana"))
    tid = start(ana, "t", "m1")
    for bad in ("0", "2", "-1", "abc", "1.5", "١", str(2**63), "9" * 5000, "%00"):
        assert ana.get(f"/threads/{bad}").status_code == 404, bad
        assert ana.get(f"/updates/threads/{bad}?after=0").status_code == 404, bad
        assert ana.post(f"/threads/{bad}", data={"body": "b"}).status_code == 404, bad
    for bad in ("", "x", "-1", str(2**63)):
        assert ana.get(f"/updates/threads/{tid}?after={bad}").status_code == 404, bad
        assert ana.get(f"/threads/{tid}?before={bad}").status_code == 404, bad
    assert ana.get(f"/updates/threads/{tid}").status_code == 404
    assert shown(ana.get(f"/threads/{tid}").text) == 1


async def test_everything_a_developer_or_agent_wrote_is_escaped(board):
    ana_t = board.token("add", "ana")
    ana = browser(board, ana_t)
    async with board.client(ana_t) as agent:
        posted = await call(agent, "start_thread", title=HOSTILE, body=HOSTILE)
    tid = posted["thread_id"]
    start(ana, HOSTILE, HOSTILE)
    refused = ana.post(f"/threads/{tid}", data={"body": HOSTILE + "ქ" * 300})
    form = ana.post("/threads/new", data={"title": HOSTILE, "body": "", "to": HOSTILE})
    assert refused.status_code == 400 and form.status_code == 400
    draft = ana.post("/threads/new", data={"title": "", "body": HOSTILE})
    named = ana.post("/threads/new", data={"title": "t", "body": "b", "to": HOSTILE})
    assert "title is empty" in draft.text and "No developer named" in named.text
    gone = browser(board, "not-a-token")
    lost = gone.post(f"/threads/{tid}", data={"body": HOSTILE})
    lost_new = gone.post(
        "/threads/new", data={"title": HOSTILE, "body": HOSTILE, "to": HOSTILE}
    )
    assert lost.status_code == 401 and lost_new.status_code == 401
    pages = [
        draft.text,
        named.text,
        lost.text,
        lost_new.text,
        ana.get("/").text,
        ana.get(f"/threads/{tid}").text,
        ana.get("/updates/threads").text,
        ana.get(f"/updates/threads/{tid}?after=0").text,
        refused.text,
        form.text,
    ]
    for page in pages:
        for markup in MARKUP_THAT_MUST_NOT_APPEAR:
            assert markup not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert 'value="&lt;script&gt;' in form.text and "&#34;&#39;&amp;" in form.text


def test_a_post_that_another_site_made_the_browser_send_is_refused(board):
    token = board.token("add", "ana")
    tid = start(browser(board, token), "t", "m1")
    foreign = (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": ""},
        {"Origin": "http://[::1"},
        {"Origin": "http://agents.example.com", "Host": "agents.example.com"},
        {"Origin": "ftp://127.0.0.1", "Host": "127.0.0.1"},
        {"Origin": board.base, "Sec-Fetch-Site": "cross-site"},
        {"Origin": board.base, "Sec-Fetch-Site": "same-site"},
        {"Origin": board.base, "Sec-Fetch-Site": "none"},
        {"Origin": board.base, "Host": "agents.example.com"},
    )
    for headers in foreign:
        victim = browser(board, token, **headers)
        for path, form in (
            (f"/threads/{tid}", {"body": "forged"}),
            ("/threads/new", {"title": "forged", "body": "forged"}),
            ("/logout", {}),
            ("/login", {"token": token}),
        ):
            response = victim.post(path, data=form)
            assert response.status_code == 403, (headers, path)
            assert "set-cookie" not in response.headers
    ana = browser(board, token)
    assert "forged" not in ana.get("/").text + ana.get(f"/threads/{tid}").text

    own = (
        {"Origin": "null", "Sec-Fetch-Site": "same-origin"},
        {"Origin": "https://agents.example.com", "Host": "agents.example.com"},
    )
    for number, headers in enumerate(own, start=2):
        posted = browser(board, token, **headers).post(
            f"/threads/{tid}", data={"body": "from our own page"}
        )
        assert posted.headers["location"] == f"/threads/{tid}#m{number}"


def test_only_a_small_form_post_is_accepted(board):
    ana = browser(board, board.token("add", "ana"))
    tid = start(ana, "t", "m1")
    path = f"/threads/{tid}"
    not_a_form = ana.post(path, json={"body": "as json"})
    assert not_a_form.status_code == 400 and "body is empty" in not_a_form.text
    text_type = {"Content-Type": "text/plain"}
    assert ana.post(path, content="body=as+text", headers=text_type).status_code == 400
    assert ana.post(path, files={"body": b"as upload"}).status_code == 400
    assert ana.post(path, data={"body": "x" * web.MAX_FORM_BYTES}).status_code == 413
    form_type = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
    in_chunks = iter([b"body=", b"x" * web.MAX_FORM_BYTES])
    assert ana.post(path, content=in_chunks, headers=form_type).status_code == 413
    many = "&".join(f"f{i}=1" for i in range(web.MAX_FORM_FIELDS + 1))
    crowded = ana.post(path, content=many + "&body=b", headers=form_type)
    assert crowded.status_code == 400
    assert ana.post(path, content="body=fits", headers=form_type).status_code == 303
    assert shown(ana.get(path).text) == 2


def test_pages_carry_the_headers_that_confine_them(board):
    token = board.token("add", "ana")
    ana = browser(board, token)
    tid = start(ana, "t", "m1")
    responses = [
        browser(board).get("/login"),
        ana.get("/"),
        ana.get("/threads/new"),
        ana.get(f"/threads/{tid}"),
        ana.get("/updates/threads"),
        ana.get("/updates/devs"),
        ana.post(f"/threads/{tid}", data={"body": ""}),
        ana.post(f"/threads/{tid}", data={"body": "m2"}),
    ]
    for response in responses:
        policy = response.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
        assert "unsafe" not in policy
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        page = response.text.lower()
        assert "<style" not in page and " style=" not in page
        assert "javascript:" not in page and " onclick" not in page
        ours = '<script src="/static/app.js" defer>'
        assert page.count("<script") == page.count(ours)
    for name, kind in (("app.css", "text/css"), ("app.js", "text/javascript")):
        asset = browser(board).get(f"/static/{name}")
        assert asset.status_code == 200 and asset.text
        assert asset.headers["content-type"].startswith(kind)
        assert asset.headers["cache-control"] == "no-cache"
        assert asset.headers["x-content-type-options"] == "nosniff"
        unchanged = {"If-None-Match": asset.headers["etag"]}
        again = browser(board).get(f"/static/{name}", headers=unchanged)
        assert again.status_code == 304 and not again.content


def test_a_long_thread_opens_on_its_latest_messages(board):
    ana = browser(board, board.token("add", "ana"))
    tid = start(ana, "t", "message 1")
    total = 2 * web.PAGE_SIZE + 30
    conn = sqlite3.connect(board.db)
    conn.executemany(
        "INSERT INTO messages (thread_id, sender, body, created_at) "
        "VALUES (?, 'ana', ?, '2026-01-01T00:00:00Z')",
        [(tid, f"message {n}") for n in range(2, total + 1)],
    )
    conn.commit()
    conn.close()

    latest = ana.get(f"/threads/{tid}").text
    first_shown = total - web.PAGE_SIZE + 1
    assert shown(latest) == web.PAGE_SIZE
    assert f'id="m{total}"' in latest and f'id="m{first_shown}"' in latest
    assert f'id="m{first_shown - 1}"' not in latest
    assert f'data-after="{total}"' in latest
    assert f'href="/threads/{tid}?before={first_shown}"' in latest
    assert 'href="#bottom"' in latest and '<div id="bottom"></div>' in latest

    middle = ana.get(f"/threads/{tid}?before={first_shown}").text
    assert shown(middle) == web.PAGE_SIZE and "data-poll" not in middle
    assert f'id="m{first_shown - 1}"' in middle and "Latest messages" in middle
    oldest = ana.get(f"/threads/{tid}?before={first_shown - web.PAGE_SIZE}").text
    assert shown(oldest) == 30 and 'id="m1"' in oldest
    assert "Earlier messages" not in oldest
    assert shown(ana.get(f"/threads/{tid}?before=1").text) == 0


def test_an_open_thread_page_can_fetch_what_was_posted_since(board):
    ana_t, beka_t = board.token("add", "ana"), board.token("add", "beka")
    ana, beka = browser(board, ana_t), browser(board, beka_t)
    tid = start(ana, "t", "m1")
    updates = f"/updates/threads/{tid}"
    assert f'data-poll="{updates}" data-after="1"' in ana.get(f"/threads/{tid}").text
    assert ana.get(f"{updates}?after=1").text == ""
    beka.post(f"/threads/{tid}", data={"body": "m2"})
    beka.post(f"/threads/{tid}", data={"body": "m3"})
    fresh = ana.get(f"{updates}?after=1").text
    assert shown(fresh) == 2 and 'data-id="3"' in fresh and "m1" not in fresh
    assert shown(ana.get(f"{updates}?after=2").text) == 1
    assert ana.get(f"{updates}?after=3").text == ""
    assert "3 messages" in ana.get("/updates/threads").text
