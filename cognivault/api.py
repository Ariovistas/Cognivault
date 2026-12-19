"""HTTP API (plan section 8) and the web app.

All routes live under ``/api/v1``. Errors share one shape::

    {"code": "not_found", "message": "Document not found.", "request_id": "...", "retryable": false}

Security:

* sessions are HttpOnly, SameSite=Strict cookies holding a random token (only
  its SHA-256 is stored); every state-changing request must also send the
  session's CSRF token in ``X-CSRF-Token`` and, if the browser sends an
  Origin header, it must match the Host,
* the Host header must be on ``COGNIVAULT_ALLOWED_HOSTS`` (DNS rebinding),
* IDs from another workspace, or documents without a grant, answer 404,
* responses carry a strict Content Security Policy.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, Header, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import __version__, auth, backup, db, doctor, evaluate, policy
from . import conversations as convs
from . import graph as graphmod
from . import study as studymod
from .answer import answer as answer_question
from .config import Settings, get_settings
from .embeddings import EmbedderUnavailable
from .export import export_workspace
from .jobs import BackgroundWorker
from .obs import Metrics, configure_logging
from .parsers import UnsupportedFormat
from .pdfview import highlight_boxes, render_png
from .policy import Actor, Forbidden, NotFound
from .search import Searcher
from .vault import QueueFull, QuotaExceeded, TooLarge, Vault

log = logging.getLogger("cognivault.api")
STATIC = Path(__file__).parent / "static"
COOKIE = "cv_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, retryable: bool = False):
        self.status, self.code, self.message, self.retryable = status, code, message, retryable


ERRORS: list[tuple[type, int, str, bool]] = [
    (auth.Throttled, 429, "throttled", True),
    (auth.AuthError, 401, "unauthenticated", False),
    (Forbidden, 403, "forbidden", False),
    (NotFound, 404, "not_found", False),
    (TooLarge, 413, "too_large", False),
    (QuotaExceeded, 413, "quota_exceeded", False),
    (QueueFull, 429, "queue_full", True),
    (EmbedderUnavailable, 503, "model_unavailable", True),
    (FileExistsError, 409, "conflict", False),
    (UnsupportedFormat, 422, "unsupported_file", False),
    (evaluate.CaseFileError, 422, "invalid_cases", False),
    (ValueError, 422, "invalid_input", False),
]


# ------------------------------------------------------------------ request models
class SetupIn(BaseModel):
    code: str = Field(max_length=100)
    username: str = Field(max_length=32)
    password: str = Field(max_length=200)
    display_name: str = Field("", max_length=80)
    workspace: str = Field("My library", max_length=80)


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=200)


class UserIn(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=200)
    display_name: str = Field("", max_length=80)
    is_admin: bool = False


class UserPatch(BaseModel):
    disabled: bool


class WorkspaceIn(BaseModel):
    name: str = Field(max_length=80)


class MemberIn(BaseModel):
    user_id: int
    role: Literal["owner", "editor", "viewer"] | None


class GrantsIn(BaseModel):
    workspace: bool
    users: list[int] = Field(default_factory=list, max_length=500)


class SearchIn(BaseModel):
    query: str = Field(max_length=2000)
    mode: Literal["lexical", "dense", "hybrid"] = "hybrid"
    k: int = Field(10, ge=1, le=50)
    document_ids: list[int] | None = Field(None, max_length=500)
    mimes: list[str] | None = Field(None, max_length=20)
    rerank: bool | None = None
    graph: bool = False
    explain: bool = False


class AskIn(BaseModel):
    question: str = Field(max_length=2000)
    mode: Literal["lexical", "dense", "hybrid"] = "hybrid"
    document_ids: list[int] | None = Field(None, max_length=500)
    graph: bool = False
    generator: Literal["extractive", "llm"] | None = None


class ConversationIn(BaseModel):
    title: str = Field("", max_length=120)


class FeedbackIn(BaseModel):
    value: Literal[-1, 0, 1]
    note: str = Field("", max_length=500)


class ReviewIn(BaseModel):
    status: Literal["confirmed", "rejected", "candidate"]
    note: str = Field("", max_length=500)


class RelationIn(BaseModel):
    src: int
    dst: int
    relation: str = Field(max_length=40)
    note: str = Field("", max_length=500)


class StudyIn(BaseModel):
    name: str = Field("Study set", max_length=120)
    document_ids: list[int] | None = Field(None, max_length=500)
    cards: int = Field(10, ge=0, le=100)
    quizzes: int = Field(5, ge=0, le=50)


class ItemPatch(BaseModel):
    status: Literal["draft", "accepted", "rejected"] | None = None
    content: dict | None = None


class AttemptIn(BaseModel):
    correct: bool | None = None
    choice: int | None = Field(None, ge=0, le=4)


class EvalIn(BaseModel):
    split: Literal["all", "dev", "test"] = "dev"
    configs: list[str] | None = None
    answers: bool = True
    cases: list[dict] | None = Field(None, max_length=2000)


def default_cases_path() -> Path | None:
    env = os.environ.get("COGNIVAULT_EVAL_CASES")
    for p in ([Path(env)] if env else []) + [
        Path.cwd() / "sample_data" / "eval_cases.json",
        Path(__file__).resolve().parent.parent / "sample_data" / "eval_cases.json",
    ]:
        if p.exists():
            return p
    return None


# ------------------------------------------------------------------ app factory
def create_app(
    settings: Settings | None = None, vault: Vault | None = None, start_worker: bool | None = None
) -> FastAPI:
    settings = settings or (vault.settings if vault else get_settings())
    problems = settings.validate()
    if problems:
        raise ValueError("Invalid configuration: " + "; ".join(problems))
    configure_logging(settings.log_level)
    vault = vault or Vault(settings)
    searcher = Searcher(vault)
    throttle = auth.LoginThrottle()
    metrics = Metrics()
    run_worker = settings.embedded_worker if start_worker is None else start_worker

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker = None
        if auth.user_count(vault.conn) == 0:
            auth.ensure_bootstrap_code(settings.data_dir)
            log.info(
                "first run: open the web app and enter the setup code from %s",
                auth.bootstrap_code_path(settings.data_dir),
            )
        if run_worker:
            worker = BackgroundWorker(vault)
            worker.start()
        yield
        if worker:
            worker.close()

    app = FastAPI(
        title="Cognivault",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.vault, app.state.searcher, app.state.metrics = vault, searcher, metrics

    # ---------------- errors
    def error_response(request: Request, status: int, code: str, message: str, retryable: bool = False):
        rid = getattr(request.state, "request_id", "-")
        return JSONResponse(
            {"code": code, "message": message, "request_id": rid, "retryable": retryable}, status_code=status
        )

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return error_response(request, exc.status, exc.code, exc.message, exc.retryable)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", [])[1:])
        return error_response(
            request, 422, "invalid_input", f"{where}: {first.get('msg', 'invalid input')}".strip(": ")
        )

    def _known(request: Request, exc: Exception):
        for cls, status, code, retry in ERRORS:
            if isinstance(exc, cls):
                return error_response(request, status, code, str(exc) or code.replace("_", " "), retry)
        log.exception("unhandled error", extra={"request_id": getattr(request.state, "request_id", "-")})
        return error_response(
            request, 500, "internal", "Something went wrong. The details are in the server log.", True
        )

    for cls, *_ in ERRORS:
        app.add_exception_handler(cls, _known)

    # ---------------- middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id", "")[:64] or secrets.token_hex(8)
        t0 = time.perf_counter()
        host = (request.headers.get("host") or "").lower()
        hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if hostname not in settings.allowed_hosts:
            resp = error_response(request, 400, "bad_host", "This host name is not allowed.")
        else:
            origin = request.headers.get("origin")
            if request.method not in SAFE_METHODS and origin and origin.split("://", 1)[-1].lower() != host:
                resp = error_response(request, 403, "bad_origin", "Cross-site requests are not allowed.")
            else:
                resp = await call_next(request)
        ms = (time.perf_counter() - t0) * 1000
        route = request.scope.get("route")
        path = getattr(route, "path", "static")
        metrics.inc("http_requests_total", method=request.method, route=path, status=resp.status_code)
        metrics.observe("http_request", ms)
        resp.headers["X-Request-ID"] = request.state.request_id
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---------------- dependencies
    def current(request: Request, x_csrf_token: str | None = Header(None)) -> auth.User:
        user, csrf = auth.session_user(vault.conn, request.cookies.get(COOKIE))
        if request.method not in SAFE_METHODS and not (x_csrf_token and secrets.compare_digest(x_csrf_token, csrf)):
            raise ApiError(403, "csrf", "Missing or wrong CSRF token. Reload the page and try again.")
        return user

    def admin(user: auth.User = Depends(current)) -> auth.User:
        if not user.is_admin:
            raise Forbidden("This needs an administrator.")
        return user

    def actor(ws: int, user: auth.User = Depends(current)) -> Actor:
        return policy.actor_for(vault.conn, user.id, user.username, ws)

    def session_payload(user: auth.User, csrf: str) -> dict:
        return {
            "user": user.public(),
            "csrf_token": csrf,
            "workspaces": policy.workspaces_for(vault.conn, user.id),
            "version": __version__,
        }

    def set_cookie(resp: Response, token: str) -> None:
        resp.set_cookie(
            COOKIE,
            token,
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            max_age=settings.session_hours * 3600,
            path="/",
        )

    api = "/api/v1"

    # ---------------- health
    @app.get(f"{api}/health/live")
    def live():
        return {"status": "ok", "version": __version__}

    @app.get(f"{api}/health/ready")
    def ready():
        vault.conn.execute("SELECT 1").fetchone()
        out = {"status": "ok", "database": "ok", "embedder": vault.embedder.fingerprint, "version": __version__}
        probe = vault.embedder.probe()
        if not probe.get("ok", True):
            out.update(status="degraded", embedder_error=probe.get("error", "unavailable"))
        queued = vault.conn.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()[0]
        out["pending_jobs"] = queued
        return out

    # ---------------- setup and sessions
    @app.get(f"{api}/setup")
    def setup_state():
        return {"needs_setup": auth.user_count(vault.conn) == 0}

    @app.post(f"{api}/setup")
    def setup(body: SetupIn, response: Response):
        if auth.user_count(vault.conn) > 0:
            raise ApiError(409, "already_set_up", "Cognivault is already set up. Sign in instead.")
        throttle.check("__setup__")
        if not auth.consume_bootstrap_code(settings.data_dir, body.code):
            throttle.fail("__setup__")
            raise ApiError(
                403, "bad_setup_code", "That setup code is not right. It is in bootstrap-code.txt in the data folder."
            )
        user = auth.create_user(vault.db, body.username, body.password, body.display_name, is_admin=True)
        policy.create_workspace(vault.db, body.workspace or "My library", user.id)
        token, csrf, user = auth.login(vault.db, body.username, body.password, throttle, settings.session_hours)
        set_cookie(response, token)
        return session_payload(user, csrf)

    @app.post(f"{api}/session")
    def sign_in(body: LoginIn, response: Response):
        token, csrf, user = auth.login(vault.db, body.username, body.password, throttle, settings.session_hours)
        set_cookie(response, token)
        return session_payload(user, csrf)

    @app.get(f"{api}/session")
    def me(request: Request):
        user, csrf = auth.session_user(vault.conn, request.cookies.get(COOKIE))
        return session_payload(user, csrf)

    @app.delete(f"{api}/session", status_code=204)
    def sign_out(request: Request, response: Response, user: auth.User = Depends(current)):
        auth.logout(vault.db, request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        response.status_code = 204
        return response

    # ---------------- users (admin)
    @app.get(f"{api}/users")
    def users(user: auth.User = Depends(admin)):
        return auth.list_users(vault.conn)

    @app.post(f"{api}/users", status_code=201)
    def add_user(body: UserIn, user: auth.User = Depends(admin)):
        return auth.create_user(vault.db, body.username, body.password, body.display_name, body.is_admin).public()

    @app.patch(f"{api}/users/{{user_id}}")
    def patch_user(user_id: int, body: UserPatch, user: auth.User = Depends(admin)):
        if user_id == user.id and body.disabled:
            raise Forbidden("You cannot disable your own account.")
        auth.set_disabled(vault.db, user_id, body.disabled)
        return {"id": user_id, "disabled": body.disabled}

    # ---------------- workspaces
    @app.get(f"{api}/workspaces")
    def my_workspaces(user: auth.User = Depends(current)):
        return policy.workspaces_for(vault.conn, user.id)

    @app.post(f"{api}/workspaces", status_code=201)
    def new_workspace(body: WorkspaceIn, user: auth.User = Depends(current)):
        ws = policy.create_workspace(vault.db, body.name, user.id)
        return {"id": ws, "name": body.name, "role": "owner"}

    @app.get(f"{api}/workspaces/{{ws}}/members")
    def members(a: Actor = Depends(actor)):
        return policy.list_members(vault.conn, a)

    @app.put(f"{api}/workspaces/{{ws}}/members")
    def set_member(body: MemberIn, a: Actor = Depends(actor)):
        policy.set_member(vault.db, a, body.user_id, body.role)
        return policy.list_members(vault.conn, a)

    @app.get(f"{api}/workspaces/{{ws}}/audit")
    def audit_log(a: Actor = Depends(actor), limit: int = Query(100, ge=1, le=500)):
        policy.require(a, "owner")
        return [
            dict(r)
            for r in vault.conn.execute(
                "SELECT id, ts, user_id, action, target, detail_json FROM audit_events WHERE workspace_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (a.workspace_id, limit),
            )
        ]

    # ---------------- documents
    @app.get(f"{api}/workspaces/{{ws}}/documents")
    def documents(a: Actor = Depends(actor)):
        return vault.list_documents(a)

    @app.post(f"{api}/workspaces/{{ws}}/documents", status_code=202)
    async def upload(
        a: Actor = Depends(actor),
        file: UploadFile = File(...),
        display_name: str = Form(""),
        shared: bool = Form(True),
        idempotency_key: str | None = Header(None),
    ):
        data = await file.read(settings.max_upload_bytes + 1)
        res = vault.submit_upload(a, file.filename or "upload", data, display_name or None, shared, idempotency_key)
        return res.as_dict()

    @app.get(f"{api}/workspaces/{{ws}}/documents/{{doc_id}}")
    def document(doc_id: int, a: Actor = Depends(actor)):
        return vault.get_document(a, doc_id)

    @app.delete(f"{api}/workspaces/{{ws}}/documents/{{doc_id}}", status_code=202)
    def delete_document(doc_id: int, a: Actor = Depends(actor)):
        return {"document_id": doc_id, "job_id": vault.delete_document(a, doc_id)}

    @app.post(f"{api}/workspaces/{{ws}}/documents/{{doc_id}}/reindex", status_code=202)
    def reindex(doc_id: int, a: Actor = Depends(actor)):
        return {"document_id": doc_id, "job_id": vault.submit_reindex(a, doc_id)}

    @app.get(f"{api}/workspaces/{{ws}}/documents/{{doc_id}}/grants")
    def grants(doc_id: int, a: Actor = Depends(actor)):
        return policy.get_grants(vault.conn, a, doc_id)

    @app.put(f"{api}/workspaces/{{ws}}/documents/{{doc_id}}/grants")
    def put_grants(doc_id: int, body: GrantsIn, a: Actor = Depends(actor)):
        return policy.set_grants(vault.db, a, doc_id, body.workspace, body.users)

    @app.get(f"{api}/workspaces/{{ws}}/revisions/{{rev}}/pages/{{n}}")
    def page(rev: int, n: int, a: Actor = Depends(actor)):
        return vault.get_page(a, rev, n)

    @app.get(f"{api}/workspaces/{{ws}}/revisions/{{rev}}/pages/{{n}}/image.png")
    def page_image(rev: int, n: int, a: Actor = Depends(actor), scale: float = Query(1.5, ge=0.5, le=3.0)):
        data, _ = vault.page_blob(a, rev, n)
        return Response(
            render_png(data, n, scale), media_type="image/png", headers={"Cache-Control": "private, max-age=300"}
        )

    @app.get(f"{api}/workspaces/{{ws}}/revisions/{{rev}}/pages/{{n}}/boxes")
    def page_boxes(
        rev: int, n: int, start: int = Query(..., ge=0), end: int = Query(..., ge=0), a: Actor = Depends(actor)
    ):
        data, page_info = vault.page_blob(a, rev, n)
        return highlight_boxes(data, n, page_info["text_sha256"], start, end)

    # ---------------- jobs
    @app.get(f"{api}/workspaces/{{ws}}/jobs")
    def jobs(a: Actor = Depends(actor), limit: int = Query(50, ge=1, le=500)):
        return vault.list_jobs(a, limit)

    @app.get(f"{api}/workspaces/{{ws}}/jobs/{{job_id}}")
    def job(job_id: int, a: Actor = Depends(actor)):
        return vault.get_job(a, job_id)

    @app.post(f"{api}/workspaces/{{ws}}/jobs/{{job_id}}/cancel")
    def cancel(job_id: int, a: Actor = Depends(actor)):
        return vault.cancel_job(a, job_id)

    # ---------------- search and answers
    @app.post(f"{api}/workspaces/{{ws}}/search")
    def search(body: SearchIn, a: Actor = Depends(actor)):
        res = searcher.search(
            a, body.query, body.mode, body.k, body.document_ids, body.mimes, body.rerank, body.graph, body.explain
        )
        metrics.inc("searches_total", mode=body.mode)
        return res

    @app.post(f"{api}/workspaces/{{ws}}/ask")
    def ask(body: AskIn, a: Actor = Depends(actor)):
        res = answer_question(
            vault,
            a,
            body.question,
            body.mode,
            body.document_ids,
            use_graph=body.graph,
            generator=body.generator,
            searcher=searcher,
        )
        metrics.inc("answers_total", status=res["status"])
        return res

    @app.get(f"{api}/workspaces/{{ws}}/conversations")
    def conversations(a: Actor = Depends(actor)):
        return convs.list_for(vault.conn, a)

    @app.post(f"{api}/workspaces/{{ws}}/conversations", status_code=201)
    def new_conversation(body: ConversationIn, a: Actor = Depends(actor)):
        return convs.create(vault.db, a, body.title)

    @app.get(f"{api}/workspaces/{{ws}}/conversations/{{cid}}")
    def conversation(cid: int, a: Actor = Depends(actor)):
        return convs.get(vault.conn, a, cid)

    @app.delete(f"{api}/workspaces/{{ws}}/conversations/{{cid}}", status_code=204)
    def delete_conversation(cid: int, a: Actor = Depends(actor)):
        convs.delete(vault.db, a, cid)
        return Response(status_code=204)

    @app.post(f"{api}/workspaces/{{ws}}/conversations/{{cid}}/turns")
    def turn(cid: int, body: AskIn, a: Actor = Depends(actor)):
        res = convs.ask(
            vault, a, cid, body.question, body.mode, body.document_ids, body.graph, body.generator, searcher=searcher
        )
        metrics.inc("answers_total", status=res["status"])
        return res

    @app.post(f"{api}/workspaces/{{ws}}/turns/{{tid}}/feedback")
    def feedback(tid: int, body: FeedbackIn, a: Actor = Depends(actor)):
        return convs.feedback(vault.db, a, tid, body.value, body.note)

    # ---------------- graph
    @app.get(f"{api}/workspaces/{{ws}}/graph")
    def graph_view(
        a: Actor = Depends(actor),
        focus: str | None = Query(None, max_length=120),
        depth: int = Query(2, ge=1, le=3),
        limit: int = Query(60, ge=1, le=200),
        include_rejected: bool = False,
        min_weight: int = Query(1, ge=1, le=50),
    ):
        return graphmod.view(vault.conn, a, focus, depth, limit, include_rejected, min_weight)

    @app.get(f"{api}/workspaces/{{ws}}/graph/nodes/{{node_id}}")
    def graph_node(node_id: int, a: Actor = Depends(actor)):
        return graphmod.node_detail(vault.conn, a, node_id)

    @app.post(f"{api}/workspaces/{{ws}}/graph/edges/{{edge_id}}/review")
    def graph_review(edge_id: int, body: ReviewIn, a: Actor = Depends(actor)):
        return graphmod.review_edge(vault.db, a, edge_id, body.status, body.note)

    @app.post(f"{api}/workspaces/{{ws}}/graph/relations", status_code=201)
    def graph_relation(body: RelationIn, a: Actor = Depends(actor)):
        return graphmod.add_relation(vault.db, a, body.src, body.dst, body.relation, body.note)

    @app.post(f"{api}/workspaces/{{ws}}/graph/rebuild")
    def graph_rebuild(a: Actor = Depends(actor)):
        policy.require(a, "owner")
        with vault.write_lock:
            return graphmod.rebuild(vault.db, a.workspace_id)

    # ---------------- study
    @app.get(f"{api}/workspaces/{{ws}}/study/sets")
    def study_sets(a: Actor = Depends(actor)):
        return studymod.list_sets(vault.conn, a)

    @app.post(f"{api}/workspaces/{{ws}}/study/sets", status_code=201)
    def study_generate(body: StudyIn, a: Actor = Depends(actor)):
        return studymod.generate(vault.db, a, body.name, body.document_ids, body.cards, body.quizzes)

    @app.get(f"{api}/workspaces/{{ws}}/study/sets/{{set_id}}")
    def study_set(set_id: int, a: Actor = Depends(actor)):
        return studymod.get_set(vault.conn, a, set_id)

    @app.delete(f"{api}/workspaces/{{ws}}/study/sets/{{set_id}}", status_code=204)
    def study_delete(set_id: int, a: Actor = Depends(actor)):
        studymod.delete_set(vault.db, a, set_id)
        return Response(status_code=204)

    @app.patch(f"{api}/workspaces/{{ws}}/study/items/{{item_id}}")
    def study_item(item_id: int, body: ItemPatch, a: Actor = Depends(actor)):
        return studymod.update_item(vault.db, a, item_id, body.status, body.content)

    @app.post(f"{api}/workspaces/{{ws}}/study/items/{{item_id}}/attempts")
    def study_attempt(item_id: int, body: AttemptIn, a: Actor = Depends(actor)):
        return studymod.record_attempt(vault.db, a, item_id, body.correct, body.choice)

    @app.get(f"{api}/workspaces/{{ws}}/study/due")
    def study_due(a: Actor = Depends(actor)):
        return studymod.due(vault.conn, a)

    @app.get(f"{api}/workspaces/{{ws}}/study/stats")
    def study_stats(a: Actor = Depends(actor)):
        return studymod.stats(vault.conn, a)

    # ---------------- evaluation
    @app.get(f"{api}/workspaces/{{ws}}/eval/runs")
    def eval_runs(a: Actor = Depends(actor)):
        return evaluate.list_runs(vault.conn, a)

    @app.post(f"{api}/workspaces/{{ws}}/eval/runs", status_code=201)
    def eval_run(body: EvalIn, a: Actor = Depends(actor)):
        policy.require(a, "editor")
        if body.cases is not None:
            cases = body.cases
        else:
            path = default_cases_path()
            if path is None:
                raise ValueError("No evaluation cases were sent and no default case file was found.")
            cases = evaluate.load_cases(path)
        return evaluate.run(vault, a, cases, body.split, body.configs, body.answers)

    @app.get(f"{api}/workspaces/{{ws}}/eval/runs/{{run_id}}")
    def eval_get(run_id: int, a: Actor = Depends(actor)):
        return evaluate.get_run(vault.conn, a, run_id)

    @app.get(f"{api}/workspaces/{{ws}}/eval/runs/{{run_id}}/report.md")
    def eval_md(run_id: int, a: Actor = Depends(actor)):
        return PlainTextResponse(
            evaluate.to_markdown(evaluate.get_run(vault.conn, a, run_id)), media_type="text/markdown"
        )

    # ---------------- export
    @app.get(f"{api}/workspaces/{{ws}}/export")
    def export(a: Actor = Depends(actor), sources: bool | None = None):
        data = export_workspace(vault, a, sources)
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="cognivault-workspace-{a.workspace_id}.zip"'},
        )

    # ---------------- admin
    @app.get(f"{api}/admin/backups")
    def backups(user: auth.User = Depends(admin)):
        return backup.list_backups(settings)

    @app.post(f"{api}/admin/backups", status_code=201)
    def make_backup(user: auth.User = Depends(admin)):
        res = backup.create(vault)
        with vault.db.tx() as c:
            db.audit(c, "backup.create", user_id=user.id, target=res["name"])
        return res

    @app.post(f"{api}/admin/backups/{{name}}/verify")
    def verify_backup(name: str, user: auth.User = Depends(admin)):
        if "/" in name or name.startswith("."):
            raise NotFound("Backup not found.")
        path = settings.backup_dir / name
        if not path.is_dir():
            raise NotFound("Backup not found.")
        return backup.verify(path)

    @app.get(f"{api}/admin/doctor")
    def run_doctor(user: auth.User = Depends(admin)):
        return doctor.run(vault, repair=False)

    @app.post(f"{api}/admin/doctor/repair")
    def repair(user: auth.User = Depends(admin)):
        return doctor.run(vault, repair=True)

    @app.get(f"{api}/admin/metrics")
    def prom(user: auth.User = Depends(admin)):
        c = vault.conn
        gauges = {
            "documents": c.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NULL").fetchone()[0],
            "chunks_active": c.execute(
                "SELECT COUNT(*) FROM chunks c JOIN generations g ON g.id = c.generation_id WHERE g.state = 'ACTIVE'"
            ).fetchone()[0],
            "jobs_pending": c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()[0],
            "jobs_failed": c.execute("SELECT COUNT(*) FROM jobs WHERE state = 'FAILED'").fetchone()[0],
        }
        return PlainTextResponse(metrics.prometheus(gauges), media_type="text/plain; version=0.0.4")

    # ---------------- web app
    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise NotFound("No such API route.")
        target = (STATIC / path).resolve()
        if path and target.is_file() and STATIC.resolve() in target.parents:
            return FileResponse(target)
        index = STATIC / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return PlainTextResponse(
            "The web app is not built. Run `npm run build` in frontend/ (or use the API at /api/docs).", status_code=503
        )

    return app
