# API

All routes are under `/api/v1`. The web app uses the same API.

- **Auth:** sign in with `POST /session`; the response sets an `HttpOnly` cookie and returns a `csrf_token`. Send it as `X-CSRF-Token` on every `POST`, `PUT`, `PATCH` and `DELETE`.
- **Errors** always look like `{"code": "not_found", "message": "...", "request_id": "...", "retryable": false}`.
- **Roles:** viewer < editor < owner, per workspace. `/admin/*` and account management need an admin account.

| Method | Path |
|---|---|
| `GET` | `/health/live` |
| `GET` | `/health/ready` |
| `GET` | `/setup` |
| `POST` | `/setup` |
| `POST` | `/session` |
| `GET` | `/session` |
| `DELETE` | `/session` |
| `GET` | `/users` |
| `POST` | `/users` |
| `PATCH` | `/users/{user_id}` |
| `GET` | `/workspaces` |
| `POST` | `/workspaces` |
| `GET` | `/workspaces/{ws}/members` |
| `PUT` | `/workspaces/{ws}/members` |
| `GET` | `/workspaces/{ws}/audit` |
| `GET` | `/workspaces/{ws}/documents` |
| `POST` | `/workspaces/{ws}/documents` |
| `GET` | `/workspaces/{ws}/documents/{doc_id}` |
| `DELETE` | `/workspaces/{ws}/documents/{doc_id}` |
| `POST` | `/workspaces/{ws}/documents/{doc_id}/reindex` |
| `GET` | `/workspaces/{ws}/documents/{doc_id}/grants` |
| `PUT` | `/workspaces/{ws}/documents/{doc_id}/grants` |
| `GET` | `/workspaces/{ws}/revisions/{rev}/pages/{n}` |
| `GET` | `/workspaces/{ws}/revisions/{rev}/pages/{n}/image.png` |
| `GET` | `/workspaces/{ws}/revisions/{rev}/pages/{n}/boxes` |
| `GET` | `/workspaces/{ws}/jobs` |
| `GET` | `/workspaces/{ws}/jobs/{job_id}` |
| `POST` | `/workspaces/{ws}/jobs/{job_id}/cancel` |
| `POST` | `/workspaces/{ws}/search` |
| `POST` | `/workspaces/{ws}/ask` |
| `GET` | `/workspaces/{ws}/conversations` |
| `POST` | `/workspaces/{ws}/conversations` |
| `GET` | `/workspaces/{ws}/conversations/{cid}` |
| `DELETE` | `/workspaces/{ws}/conversations/{cid}` |
| `POST` | `/workspaces/{ws}/conversations/{cid}/turns` |
| `POST` | `/workspaces/{ws}/turns/{tid}/feedback` |
| `GET` | `/workspaces/{ws}/graph` |
| `GET` | `/workspaces/{ws}/graph/nodes/{node_id}` |
| `POST` | `/workspaces/{ws}/graph/edges/{edge_id}/review` |
| `POST` | `/workspaces/{ws}/graph/relations` |
| `POST` | `/workspaces/{ws}/graph/rebuild` |
| `GET` | `/workspaces/{ws}/study/sets` |
| `POST` | `/workspaces/{ws}/study/sets` |
| `GET` | `/workspaces/{ws}/study/sets/{set_id}` |
| `DELETE` | `/workspaces/{ws}/study/sets/{set_id}` |
| `PATCH` | `/workspaces/{ws}/study/items/{item_id}` |
| `POST` | `/workspaces/{ws}/study/items/{item_id}/attempts` |
| `GET` | `/workspaces/{ws}/study/due` |
| `GET` | `/workspaces/{ws}/study/stats` |
| `GET` | `/workspaces/{ws}/eval/runs` |
| `POST` | `/workspaces/{ws}/eval/runs` |
| `GET` | `/workspaces/{ws}/eval/runs/{run_id}` |
| `GET` | `/workspaces/{ws}/eval/runs/{run_id}/report.md` |
| `GET` | `/workspaces/{ws}/export` |
| `GET` | `/admin/backups` |
| `POST` | `/admin/backups` |
| `POST` | `/admin/backups/{name}/verify` |
| `GET` | `/admin/doctor` |
| `POST` | `/admin/doctor/repair` |
| `GET` | `/admin/metrics` |

## Examples

```bash
# sign in (demo password) and keep the cookie
curl -c jar -H 'Content-Type: application/json' \
  -d '{"username":"demo-owner","password":"demo-password-not-secret"}' \
  http://localhost:8000/api/v1/session
# -> {"user": {...}, "csrf_token": "<token>", "workspaces": [{"id": 1, "name": "Demo library", "role": "owner"}], ...}

curl -b jar -H 'Content-Type: application/json' -H 'X-CSRF-Token: <token>' \
  -d '{"question":"What is a stack?"}' \
  http://localhost:8000/api/v1/workspaces/1/ask
```

An answer looks like:

```json
{
  "status": "answered",
  "claims": [{"text": "A stack is a linear data structure that follows the last in, first out (LIFO) rule.", "citations": ["E1"], "support": 1.0}],
  "evidence": [{"id": "E1", "document": "data-structures.md", "page": 1, "page_label": "section 1: Stacks and queues",
                "start": 0, "end": 726, "score": 1.0, "cited": true, "text": "..."}],
  "generator": "extractive-v2",
  "trace": {"mode": "hybrid", "coverage": 1.0, "timings": {"lexical_ms": 0.21, "dense_ms": 0.34, "rerank_ms": 1.77, "total_ms": 5.5, "generate_ms": 1.22}}
}
```

`status` is one of `answered`, `abstained` (with `reason`) or `conflict` (claims from each source).
