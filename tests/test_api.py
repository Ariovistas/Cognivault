"""HTTP tests through FastAPI's TestClient (same process, no network)."""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from cognivault import auth
from cognivault.api import create_app

from .conftest import PASSWORD, SAMPLE_DOCS, Team, run_jobs

BASE = "http://localhost"


class Client:
    """A signed-in browser: keeps the session cookie and sends the CSRF header."""

    def __init__(self, app, username=None, password=PASSWORD):
        self.http = TestClient(app, base_url=BASE)
        self.csrf = ""
        if username:
            r = self.http.post("/api/v1/session", json={"username": username, "password": password})
            assert r.status_code == 200, r.text
            self.csrf = r.json()["csrf_token"]

    def __getattr__(self, method):
        def call(url, **kw):
            headers = kw.pop("headers", {})
            if method not in ("get", "head"):
                headers.setdefault("X-CSRF-Token", self.csrf)
            return getattr(self.http, method)(url, headers=headers, **kw)

        return call


@pytest.fixture
def app(vault):
    return create_app(vault=vault, start_worker=False)


@pytest.fixture
def world(app, vault):
    team = Team(vault)
    clients = {name: Client(app, name) for name in ("owner", "editor", "viewer", "outsider")}
    return team, clients


def upload(client, ws, path, **kw):
    with open(path, "rb") as fh:
        return client.post(f"/api/v1/workspaces/{ws}/documents", files={"file": (path.name, fh)}, **kw)


@pytest.fixture
def loaded(world, vault):
    team, c = world
    for name in (
        "data-structures.md",
        "machine-learning-basics.pdf",
        "course-handbook-2026.md",
        "course-handbook-2025.md",
    ):
        assert upload(c["editor"], team.ws, SAMPLE_DOCS / name).status_code == 202
    run_jobs(vault)
    return team, c


# ---------------------------------------------------------------- setup and sessions


def test_first_run_setup_needs_the_code(app, vault):
    with TestClient(app, base_url=BASE) as http:
        assert http.get("/api/v1/setup").json() == {"needs_setup": True}
        code = auth.ensure_bootstrap_code(vault.settings.data_dir)
        bad = http.post("/api/v1/setup", json={"code": "nope", "username": "admin", "password": PASSWORD})
        assert bad.status_code == 403 and bad.json()["code"] == "bad_setup_code"
        ok = http.post(
            "/api/v1/setup", json={"code": code, "username": "admin", "password": PASSWORD, "workspace": "Lab notes"}
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["user"]["is_admin"] and body["workspaces"][0]["name"] == "Lab notes"
        assert "cv_session" in ok.cookies or http.cookies.get("cv_session")
        again = http.post("/api/v1/setup", json={"code": code, "username": "x", "password": PASSWORD})
        assert again.status_code == 409
        assert http.get("/api/v1/setup").json() == {"needs_setup": False}


def test_login_logout_and_session(world, app):
    team, c = world
    me = c["owner"].get("/api/v1/session").json()
    assert me["user"]["username"] == "owner" and "password_hash" not in str(me)
    assert c["owner"].delete("/api/v1/session").status_code == 204
    assert c["owner"].get("/api/v1/session").status_code == 401
    bad = Client(app).post("/api/v1/session", json={"username": "owner", "password": "wrong-password"})
    assert bad.status_code == 401 and bad.json()["code"] == "unauthenticated"


def test_csrf_is_required_for_writes(world):
    team, c = world
    r = c["owner"].post("/api/v1/workspaces", json={"name": "x"}, headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403 and r.json()["code"] == "csrf"
    assert c["owner"].post("/api/v1/workspaces", json={"name": "x"}).status_code == 201


def test_unknown_host_and_cross_origin(world, app):
    team, c = world
    other = TestClient(app, base_url="http://evil.example.test")
    assert other.get("/api/v1/health/live").json()["code"] == "bad_host"
    r = c["owner"].post(
        "/api/v1/workspaces",
        json={"name": "x"},
        headers={"Origin": "http://evil.example.test", "X-CSRF-Token": c["owner"].csrf},
    )
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"


def test_security_headers_and_request_id(world):
    team, c = world
    r = c["owner"].get("/api/v1/health/live", headers={"X-Request-ID": "trace-123"})
    assert r.headers["x-request-id"] == "trace-123"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


def test_error_shape(world):
    team, c = world
    r = c["owner"].get(f"/api/v1/workspaces/{team.ws}/documents/99999")
    assert r.status_code == 404
    assert set(r.json()) == {"code", "message", "request_id", "retryable"}
    bad = c["owner"].post(f"/api/v1/workspaces/{team.ws}/search", json={"query": "x", "mode": "psychic"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_input"
    assert c["owner"].get("/api/v1/nope").status_code == 404


def test_health(world):
    team, c = world
    assert c["viewer"].get("/api/v1/health/live").json()["status"] == "ok"
    ready = c["viewer"].get("/api/v1/health/ready").json()
    assert ready["status"] == "ok" and ready["embedder"].startswith("hashing")


# ---------------------------------------------------------------- users and workspaces


def test_admin_user_management(world):
    team, c = world
    assert c["editor"].get("/api/v1/users").status_code == 403
    r = c["owner"].post("/api/v1/users", json={"username": "newbie", "password": PASSWORD})
    assert r.status_code == 201
    uid = r.json()["id"]
    assert c["owner"].patch(f"/api/v1/users/{uid}", json={"disabled": True}).json()["disabled"] is True
    me = team.users["owner"].id
    assert c["owner"].patch(f"/api/v1/users/{me}", json={"disabled": True}).status_code == 403


def test_members_and_roles(world):
    team, c = world
    members = c["owner"].get(f"/api/v1/workspaces/{team.ws}/members").json()
    assert {m["username"] for m in members} == {"owner", "editor", "viewer"}
    r = c["editor"].put(
        f"/api/v1/workspaces/{team.ws}/members", json={"user_id": team.users["outsider"].id, "role": "viewer"}
    )
    assert r.status_code == 403
    assert c["outsider"].get(f"/api/v1/workspaces/{team.ws}/documents").status_code == 404


# ---------------------------------------------------------------- documents and jobs


def test_upload_ingest_and_view(loaded, vault):
    team, c = loaded
    docs = c["viewer"].get(f"/api/v1/workspaces/{team.ws}/documents").json()
    names = {d["name"]: d for d in docs}
    assert "course-handbook-2026.md" in names and all(d["status"] == "active" for d in docs)
    pdf = names["machine-learning-basics.pdf"]
    page = c["viewer"].get(f"/api/v1/workspaces/{team.ws}/revisions/{pdf['revision_id']}/pages/1").json()
    assert "Supervised" in page["text"]
    img = c["viewer"].get(f"/api/v1/workspaces/{team.ws}/revisions/{pdf['revision_id']}/pages/1/image.png")
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")
    start = page["text"].index("Supervised")
    boxes = (
        c["viewer"]
        .get(
            f"/api/v1/workspaces/{team.ws}/revisions/{pdf['revision_id']}/pages/1/boxes",
            params={"start": start, "end": start + 20},
        )
        .json()
    )
    assert boxes["status"] == "ok" and boxes["boxes"]
    jobs = c["editor"].get(f"/api/v1/workspaces/{team.ws}/jobs").json()
    assert jobs and all(j["state"] == "SUCCEEDED" for j in jobs)


def test_idempotent_upload(world, vault):
    team, c = world
    first = upload(c["editor"], team.ws, SAMPLE_DOCS / "data-structures.md", headers={"Idempotency-Key": "k-1"})
    again = upload(c["editor"], team.ws, SAMPLE_DOCS / "data-structures.md", headers={"Idempotency-Key": "k-1"})
    assert first.status_code == again.status_code == 202
    assert first.json()["job_id"] == again.json()["job_id"]


def test_viewer_cannot_upload_and_bad_files_are_refused(world):
    team, c = world
    assert upload(c["viewer"], team.ws, SAMPLE_DOCS / "data-structures.md").status_code == 403
    r = c["editor"].post(f"/api/v1/workspaces/{team.ws}/documents", files={"file": ("x.exe", b"MZ\x90\x00")})
    assert r.status_code == 422 and r.json()["code"] == "unsupported_file"


def test_reindex_delete_and_grants(loaded, vault):
    team, c = loaded
    docs = {d["name"]: d for d in c["editor"].get(f"/api/v1/workspaces/{team.ws}/documents").json()}
    did = docs["data-structures.md"]["id"]
    assert c["editor"].post(f"/api/v1/workspaces/{team.ws}/documents/{did}/reindex").status_code == 202
    run_jobs(vault)
    hb = docs["course-handbook-2026.md"]["id"]
    restrict = {"workspace": False, "users": [team.users["editor"].id]}
    assert c["editor"].put(f"/api/v1/workspaces/{team.ws}/documents/{hb}/grants", json=restrict).status_code == 403
    assert c["owner"].put(f"/api/v1/workspaces/{team.ws}/documents/{hb}/grants", json=restrict).status_code == 200
    assert c["viewer"].get(f"/api/v1/workspaces/{team.ws}/documents/{hb}").status_code == 404
    assert c["editor"].delete(f"/api/v1/workspaces/{team.ws}/documents/{did}").status_code == 202
    run_jobs(vault)
    left = {d["name"] for d in c["editor"].get(f"/api/v1/workspaces/{team.ws}/documents").json()}
    assert "data-structures.md" not in left


# ---------------------------------------------------------------- search, ask, conversations


def test_search_and_ask(loaded):
    team, c = loaded
    s = (
        c["viewer"]
        .post(f"/api/v1/workspaces/{team.ws}/search", json={"query": "last in first out stack", "explain": True})
        .json()
    )
    assert s["results"][0]["document"] == "data-structures.md"
    a = c["viewer"].post(f"/api/v1/workspaces/{team.ws}/ask", json={"question": "What is a stack?"}).json()
    assert a["status"] == "answered" and a["claims"][0]["citations"] and a["evidence"]
    no = (
        c["viewer"]
        .post(f"/api/v1/workspaces/{team.ws}/ask", json={"question": "What is the capital of France?"})
        .json()
    )
    assert no["status"] == "abstained"
    conflict = (
        c["editor"]
        .post(f"/api/v1/workspaces/{team.ws}/ask", json={"question": "How much is the final exam worth?"})
        .json()
    )
    assert conflict["status"] == "conflict" and len(conflict["claims"]) >= 2


def test_conversation_flow(loaded):
    team, c = loaded
    base = f"/api/v1/workspaces/{team.ws}"
    conv = c["viewer"].post(f"{base}/conversations", json={"title": "Revision"}).json()
    t = c["viewer"].post(f"{base}/conversations/{conv['id']}/turns", json={"question": "What is a queue?"}).json()
    assert t["status"] == "answered"
    fb = c["viewer"].post(f"{base}/turns/{t['turn_id']}/feedback", json={"value": 1})
    assert fb.status_code == 200
    got = c["viewer"].get(f"{base}/conversations/{conv['id']}").json()
    assert len(got["turns"]) == 1
    assert c["editor"].get(f"{base}/conversations/{conv['id']}").status_code == 404  # private to its owner
    assert c["viewer"].delete(f"{base}/conversations/{conv['id']}").status_code == 204


# ---------------------------------------------------------------- graph, study, eval, export


def test_graph_endpoints(loaded):
    team, c = loaded
    base = f"/api/v1/workspaces/{team.ws}"
    g = c["viewer"].get(f"{base}/graph").json()
    assert g["nodes"] and g["edges"]
    node = c["viewer"].get(f"{base}/graph/nodes/{g['nodes'][0]['id']}").json()
    assert node["mentions"]
    edge = g["edges"][0]["id"]
    assert c["viewer"].post(f"{base}/graph/edges/{edge}/review", json={"status": "confirmed"}).status_code == 403
    assert (
        c["editor"].post(f"{base}/graph/edges/{edge}/review", json={"status": "confirmed"}).json()["status"]
        == "confirmed"
    )
    assert c["editor"].post(f"{base}/graph/rebuild").status_code == 403
    assert c["owner"].post(f"{base}/graph/rebuild").status_code == 200


def test_study_endpoints(loaded):
    team, c = loaded
    base = f"/api/v1/workspaces/{team.ws}"
    s = c["viewer"].post(f"{base}/study/sets", json={"name": "Week 1", "cards": 4, "quizzes": 2})
    assert s.status_code == 201
    items = s.json()["items"]
    assert items
    item = items[0]["id"]
    assert c["viewer"].patch(f"{base}/study/items/{item}", json={"status": "accepted"}).status_code == 200
    att = c["viewer"].post(f"{base}/study/items/{item}/attempts", json={"correct": True}).json()
    assert att["interval_days"] >= 1
    assert c["viewer"].get(f"{base}/study/stats").json()["attempts"] == 1
    assert isinstance(c["viewer"].get(f"{base}/study/due").json(), list)
    assert c["editor"].get(f"{base}/study/sets/{s.json()['id']}").status_code == 404


def test_eval_endpoints(loaded):
    team, c = loaded
    base = f"/api/v1/workspaces/{team.ws}"
    cases = [
        {
            "id": "q1",
            "family": "stack",
            "split": "dev",
            "kind": "answerable",
            "question": "What is a stack?",
            "gold": [{"document": "data-structures.md", "contains": "stack"}],
        },
        {
            "id": "q2",
            "family": "france",
            "split": "dev",
            "kind": "unanswerable",
            "question": "What is the capital of France?",
        },
    ]
    assert c["viewer"].post(f"{base}/eval/runs", json={"cases": cases}).status_code == 403
    r = c["editor"].post(f"{base}/eval/runs", json={"cases": cases, "configs": ["lexical", "hybrid"]})
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["retrieval"]["lexical"]["recall@10"] == 1.0
    assert c["viewer"].get(f"{base}/eval/runs").json()[0]["id"] == run["id"]
    md = c["viewer"].get(f"{base}/eval/runs/{run['id']}/report.md")
    assert md.status_code == 200 and "Recall@10" in md.text
    bad = c["editor"].post(f"{base}/eval/runs", json={"cases": [{"id": "x"}]})
    assert bad.status_code == 422


def test_export(loaded):
    team, c = loaded
    r = c["owner"].get(f"/api/v1/workspaces/{team.ws}/export", params={"sources": True})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "manifest.json" in names and any(n.startswith("sources/") for n in names)
    assert c["viewer"].get(f"/api/v1/workspaces/{team.ws}/export", params={"sources": True}).status_code == 403


# ---------------------------------------------------------------- admin and web app


def test_admin_endpoints(loaded):
    team, c = loaded
    assert c["editor"].get("/api/v1/admin/doctor").status_code == 403
    assert c["owner"].get("/api/v1/admin/doctor").json()["status"] in {"ok", "warning"}
    b = c["owner"].post("/api/v1/admin/backups")
    assert b.status_code == 201
    name = b.json()["name"]
    assert c["owner"].post(f"/api/v1/admin/backups/{name}/verify").json()["ok"]
    assert c["owner"].post("/api/v1/admin/backups/.hidden/verify").status_code == 404
    assert c["owner"].post("/api/v1/admin/backups/..%2Fetc/verify").status_code in (404, 405)
    assert [x["name"] for x in c["owner"].get("/api/v1/admin/backups").json()] == [name]
    prom = c["owner"].get("/api/v1/admin/metrics").text
    assert "cognivault_documents 4" in prom and "cognivault_http_requests_total" in prom
    audit = c["owner"].get(f"/api/v1/workspaces/{team.ws}/audit").json()
    assert any(e["action"].startswith("document.") for e in audit)
    assert c["editor"].get(f"/api/v1/workspaces/{team.ws}/audit").status_code == 403


def test_spa_fallback(world):
    team, c = world
    r = c["viewer"].get("/library")
    assert r.status_code in (200, 503)
    assert c["viewer"].get("/api/v1/does-not-exist").json()["code"] == "not_found"


def test_login_throttle(world, app):
    team, c = world
    anon = Client(app)
    codes = [
        anon.post("/api/v1/session", json={"username": "editor", "password": "nope"}).status_code for _ in range(12)
    ]
    assert 429 in codes
