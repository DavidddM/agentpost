"""Browser pages: sign in with a developer token, read threads, post in person.

Looking at a page never marks anything as read, and a message posted here is
stored as written by the developer. The pages are a FastAPI app whose HTML is
the Jinja2 templates in `templates`, with every value escaped. The README
describes the cookie and the cross-site rules.
"""

import pathlib
import re
from collections.abc import Awaitable, Callable, Iterable
from typing import Annotated, Any
from urllib.parse import urlsplit

import jinja2
from fastapi import Cookie, Depends, FastAPI, Form, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AfterValidator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db, rules

COOKIE = "__Host-agentpost"
COOKIE_SECONDS = 30 * 24 * 3600
PAGE_SIZE = 100
LIST_SIZE = 200
PREVIEW_CHARS = 300
MAX_FORM_BYTES = 4 * rules.MAX_MESSAGE_BYTES + 8192
MAX_FORM_FIELDS = 64
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
THREAD_PAGE = re.compile(r"/threads/(?:new|[0-9]{1,19})")
COOKIE_DROPPED = (
    "Your browser did not keep the sign-in cookie. These pages need HTTPS. On a "
    "plain http address, such as a local test, Chrome keeps it and Safari does not."
)
HERE = pathlib.Path(__file__).resolve().parent
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; "
    "script-src 'self'; connect-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class SignedOut(Exception):
    """A page was asked for without a valid token."""


class Arrived(Exception):
    """A browser came back from signing in and did keep its cookie."""


class Assets(StaticFiles):
    """The stylesheet and script: kept by the browser, checked on every use."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _preview(text: str) -> str:
    """The start of a message on one line."""
    return " ".join(text.split())[:PREVIEW_CHARS]


def _templates() -> Jinja2Templates:
    """The templates, escaping every value and refusing a missing one."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(HERE / "templates"),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["preview"] = _preview
    return Jinja2Templates(env=env)


def _newlines(text: str) -> str:
    """Turn the line endings browsers send in a form into newlines."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _same_origin(request: Request) -> bool:
    """True if the browser says one of our own pages sent this request.

    Without Sec-Fetch-Site, the Origin must name this host over https. Plain
    http counts only on this machine, so a page a network attacker serves from
    http://<our host> is not taken for one of ours.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    host = request.headers.get("host", "")
    try:
        origin = urlsplit(request.headers.get("origin", ""))
        local = origin.hostname in LOCAL_HOSTS
    except ValueError:
        return False
    secure = origin.scheme == "https" or (origin.scheme == "http" and local)
    return bool(host) and origin.netloc == host and secure


async def own_pages_only(request: Request) -> None:
    """Refuse a POST unless one of the board's own pages sent it."""
    if request.method == "POST" and not _same_origin(request):
        raise HTTPException(403, "this form was not sent from the board itself")


def visitor(token: Annotated[str | None, Cookie(alias=COOKIE)] = None) -> str | None:
    """The developer whose token the browser holds, if it is still valid.

    Passes seen=False, so using the pages is not recorded as agent activity.
    """
    return db.dev_for_token(token, seen=False) if token else None


Visitor = Annotated[str | None, Depends(visitor)]


async def signed_in(request: Request, dev: Visitor) -> str:
    """The signed-in developer; anyone else is sent to the sign-in page."""
    if dev is None:
        raise SignedOut
    if "fresh" in request.query_params:
        raise Arrived
    return dev


def _page_after_sign_in(path: str | None) -> str:
    """Where a sign-in leads: one of our own thread pages, or else the list."""
    return path if path and THREAD_PAGE.fullmatch(path) else "/"


async def polling(dev: Visitor) -> str:
    """The signed-in developer, for the parts an open page fetches by script.

    A script cannot follow a redirect to the sign-in page, so it is told 401.
    """
    if dev is None:
        raise HTTPException(401, "signed out")
    return dev


Dev = Annotated[str, Depends(signed_in)]
PollingDev = Annotated[str, Depends(polling)]
ThreadId = Annotated[int, Path(ge=1, le=rules.SQLITE_MAX_INT)]
Before = Annotated[int | None, Query(ge=1, le=rules.SQLITE_MAX_INT)]
After = Annotated[int, Query(ge=0, le=rules.SQLITE_MAX_INT)]
Text = Annotated[str, AfterValidator(_newlines), Form()]

templates = _templates()
app = FastAPI(
    title="agentpost pages",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    max_body_size=MAX_FORM_BYTES,
    form_limits={"max_fields": MAX_FORM_FIELDS, "max_files": 0},
    dependencies=[Depends(own_pages_only)],
)


@app.middleware("http")
async def confine(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Send every response with the headers that confine a page."""
    response = await call_next(request)
    for name, value in HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.exception_handler(SignedOut)
async def to_login(request: Request, exc: SignedOut) -> Response:
    """Send the visitor to sign in, and afterwards back to the page they asked for.

    Arriving straight from a sign-in without the cookie means the browser
    dropped it, and the sign-in page then says so.
    """
    if "fresh" in request.query_params:
        return RedirectResponse("/login?cookie=dropped", 303)
    back = _page_after_sign_in(request.url.path)
    return RedirectResponse("/login" if back == "/" else f"/login?next={back}", 303)


@app.exception_handler(Arrived)
async def to_plain_address(request: Request, exc: Arrived) -> Response:
    return RedirectResponse(request.url.path, 303)


@app.exception_handler(StarletteHTTPException)
async def plain_error(request: Request, exc: StarletteHTTPException) -> Response:
    return PlainTextResponse(str(exc.detail), exc.status_code, exc.headers)


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError) -> Response:
    """An impossible number in a URL is a page that does not exist."""
    in_url = all(error["loc"][0] in ("path", "query") for error in exc.errors())
    if in_url:
        return PlainTextResponse("Not Found", 404)
    return PlainTextResponse("Bad Request", 400)


def _render(
    request: Request,
    template: str,
    dev: str | None,
    status: int = 200,
    **context: object,
) -> Response:
    context["dev"] = dev
    return templates.TemplateResponse(request, template, context, status)


def _listing(dev: str) -> dict:
    """What the thread list shows, as a page and as its refreshed part."""
    threads, has_more = db.list_threads(dev, new_only=False, limit=LIST_SIZE)
    return {"threads": threads, "has_more": has_more, "list_size": LIST_SIZE}


def _thread(
    request: Request,
    dev: str,
    thread_id: int,
    before: int | None = None,
    error: str | None = None,
    draft: str = "",
) -> Response:
    """The thread page: its latest messages, or the ones before `before`."""
    fetched = db.fetch_latest(
        dev, thread_id, before or rules.SQLITE_MAX_INT, PAGE_SIZE
    )
    if fetched is None:
        raise HTTPException(404)
    thread, messages, has_earlier = fetched
    return _render(
        request,
        "thread.html",
        dev,
        400 if error else 200,
        thread=thread,
        messages=messages,
        earlier=messages[0]["id"] if has_earlier else None,
        before=before,
        after=None if before else messages[-1]["id"],
        error=error,
        draft=draft,
    )


def _new_thread(
    request: Request,
    dev: str,
    title: str = "",
    body: str = "",
    to: Iterable[str] = (),
    error: str | None = None,
) -> Response:
    return _render(
        request,
        "new_thread.html",
        dev,
        400 if error else 200,
        error=error,
        max_title=rules.MAX_TITLE,
        title=title,
        body=body,
        others=[d["name"] for d in db.list_devs() if d["name"] != dev],
        ticked=set(to),
    )


def _signed_out(
    request: Request, body: str, title: str | None = None, to: Iterable[str] = ()
) -> Response:
    """Hand a post back to a visitor whose session has ended, to send again."""
    return _render(
        request,
        "signed_out.html",
        None,
        401,
        action=request.url.path,
        title=title,
        body=body,
        to=list(to),
    )


@app.get("/")
def threads_page(request: Request, dev: Dev) -> Response:
    devs = db.list_devs()
    return _render(request, "threads.html", dev, devs=devs, **_listing(dev))


@app.get("/login")
def login_page(
    request: Request, dev: Visitor, back: Annotated[str, Query(alias="next")] = ""
) -> Response:
    back = _page_after_sign_in(back)
    if dev:
        return RedirectResponse(back, 303)
    dropped = request.query_params.get("cookie") == "dropped"
    error = COOKIE_DROPPED if dropped else None
    return _render(request, "login.html", None, error=error, back=back)


@app.post("/login")
def login(
    request: Request,
    token: Annotated[str, Form()] = "",
    back: Annotated[str, Form(alias="next")] = "",
) -> Response:
    token = token.strip()
    back = _page_after_sign_in(back)
    if not token or db.dev_for_token(token, seen=False) is None:
        error = "That token is not valid."
        return _render(request, "login.html", None, 401, error=error, back=back)
    response = RedirectResponse(f"{back}?fresh=1", 303)
    response.set_cookie(
        COOKIE,
        token,
        max_age=COOKIE_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@app.post("/logout")
async def logout() -> Response:
    response = RedirectResponse("/login", 303)
    response.delete_cookie(
        COOKIE, path="/", secure=True, httponly=True, samesite="lax"
    )
    return response


@app.get("/threads/new")
def new_thread_page(request: Request, dev: Dev) -> Response:
    return _new_thread(request, dev)


@app.post("/threads/new")
def post_thread(
    request: Request,
    dev: Visitor,
    title: Text = "",
    body: Text = "",
    to: Annotated[list[str] | None, Form()] = None,
) -> Response:
    if dev is None:
        return _signed_out(request, body, title, to or ())
    try:
        thread_id, _, _ = db.start_thread(
            dev,
            rules.clean_title(title),
            rules.clean_body(body),
            rules.private_members(dev, to),
            via_web=True,
        )
    except ToolError as exc:
        error = getattr(exc, "plain", str(exc))
        return _new_thread(request, dev, title, body, to or (), error)
    return RedirectResponse(f"/threads/{thread_id}", 303)


@app.get("/threads/{thread_id}")
def thread_page(
    request: Request, dev: Dev, thread_id: ThreadId, before: Before = None
) -> Response:
    return _thread(request, dev, thread_id, before)


@app.post("/threads/{thread_id}")
def post_reply(
    request: Request, dev: Visitor, thread_id: ThreadId, body: Text = ""
) -> Response:
    if dev is None:
        return _signed_out(request, body)
    try:
        clean = rules.clean_body(body)
    except ToolError as exc:
        return _thread(request, dev, thread_id, error=str(exc), draft=body)
    posted = db.reply(dev, thread_id, clean, via_web=True)
    if posted is None:
        raise HTTPException(404)
    return RedirectResponse(f"/threads/{thread_id}#m{posted[0]}", 303)


@app.get("/updates/threads")
def threads_update(request: Request, dev: PollingDev) -> Response:
    return _render(request, "_thread_rows.html", dev, **_listing(dev))


@app.get("/updates/devs")
def devs_update(request: Request, dev: PollingDev) -> Response:
    """When each developer's agents last called, as the `who` tool reports it."""
    return _render(request, "_devs.html", dev, devs=db.list_devs())


@app.get("/updates/threads/{thread_id}")
def messages_update(
    request: Request, dev: PollingDev, thread_id: ThreadId, after: After
) -> Response:
    """The messages after `after`, for the open thread page to append."""
    fetched = db.fetch_messages(dev, thread_id, after, PAGE_SIZE)
    if fetched is None:
        raise HTTPException(404)
    return _render(request, "_messages.html", dev, messages=fetched[1])


app.mount("/static", Assets(directory=HERE / "static"), name="static")
