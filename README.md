# Cognivault

**A private study library that answers from your own documents, cites the exact passage for every sentence, and says so when the answer isn't there.**

![Python](https://img.shields.io/badge/python-3.11%20|%203.12%20|%203.13-blue)
![Tests](https://img.shields.io/badge/tests-373%20passing-brightgreen)
![Web app](https://img.shields.io/badge/web-React%2019%20%2B%20Vite-61dafb)
![License](https://img.shields.io/badge/license-MIT-green)

Upload notes, handbooks, PDFs and Word files. Ask a question and every sentence of the answer links to
the page it came from, boxed on the PDF page itself. When two documents disagree, Cognivault shows both
with their sources instead of picking one. When the library doesn't cover a question, it abstains.
The same library becomes flash cards and quizzes on a spaced-repetition schedule, and a knowledge graph
of the concepts in it. Everything runs on your machine: SQLite, NumPy and an optional local model.

![Ask: a cited answer with the PDF page and the cited words boxed](docs/screenshots/ask-pdf-citation.png)

## Highlights

- **Cited answers you can check.** Every claim carries `[E1]`-style citations to evidence with exact
  character offsets. Click one and the source viewer opens the page with the claim's words highlighted,
  or boxed on the rendered PDF page.
- **Honest by design.** A citation validator rejects claims the cited text doesn't support, gives the
  generator one repair, then abstains. Contradicting sources come back as a `conflict` with both
  versions. Planted prompt-injection text inside a document is treated as content, never as orders.
- **Hybrid retrieval with receipts.** SQLite FTS5 (BM25) and dense vectors fused with Reciprocal Rank
  Fusion, an overlap reranker and optional graph expansion. The search page shows which lane found each
  passage and how long each stage took.
- **Teams and permissions.** Accounts, workspaces, owner / editor / viewer roles and per-document grants.
  Permissions filter retrieval itself and are checked again before an answer is shown, so a viewer
  never sees text from a restricted handbook, even indirectly.
- **Durable ingestion.** Uploads become background jobs with leases, fence tokens, retries and
  cancellation. A new revision is staged and verified before it replaces the active one, so a failed
  re-index never leaves a half-built document. Upload retries are safe with an `Idempotency-Key`.
- **Study mode.** Draft cards and multiple-choice quizzes from definitions in your documents, accept
  or reject them, review them in the browser, and keep each item linked to its source. Reviews follow a
  1, 3, 7, 14 day schedule.
- **Knowledge graph.** Concepts and co-occurrence links extracted from the library, every link backed by
  passages. Editors confirm or reject candidate links.
- **Measured, not guessed.** A labelled question set with dev / test splits compares five retrieval
  configurations (Recall@10, MRR, nDCG@10 with Wilson confidence intervals) and checks answer behaviour
  for answerable, unanswerable, conflict and injection questions. CI fails if Recall@10 drops.
- **Operable.** Backups with checksummed manifests, verify and restore, workspace export, a `doctor`
  command that checks and repairs the data folder, JSON logs with redaction and Prometheus metrics.

## Screenshots

| | |
|---|---|
| ![Two handbooks disagree, and an off-topic question is declined](docs/screenshots/ask-conflict-abstain.png) | ![Library with uploads and background jobs](docs/screenshots/library.png) |
| **Ask:** two handbooks disagree, so both answers are shown; an off-topic question is declined | **Library:** drag-and-drop upload, revisions and the job queue |
| ![Hybrid search with lane badges](docs/screenshots/search.png) | ![Spaced-repetition review](docs/screenshots/study.png) |
| **Search:** which lane found each passage, with timings | **Study:** cards and quizzes on a 1, 3, 7, 14 day schedule |
| ![Concept graph](docs/screenshots/graph.png) | ![Evaluation chart](docs/screenshots/evaluate.png) |
| **Graph:** concepts with the passages behind every link | **Evaluate:** five retrieval configurations compared |
| ![Admin: members, health check and backups](docs/screenshots/admin.png) | ![Sign in](docs/screenshots/sign-in.png) |
| **Admin:** roles, accounts, health check and backups | **Sign in** with a local account |

## Architecture

```mermaid
flowchart LR
    subgraph Client
        UI[React + Vite web app]
        CLI[cognivault CLI]
    end
    subgraph Server[FastAPI app]
        AUTH[Sessions, CSRF, host check,<br/>roles and grants]
        API[REST API /api/v1]
    end
    subgraph Ingest[Durable jobs]
        Q[(Job queue: leases,<br/>fence tokens, retries)]
        P[Parsers: PDF, DOCX, HTML, MD, TXT<br/>isolated subprocess, optional OCR]
        C[Page-aware chunker<br/>exact offsets]
        E[Embedder: hashing or Ollama]
    end
    subgraph Store[SQLite WAL + file store]
        DB[(documents, revisions, pages,<br/>chunks, FTS5, vectors, graph,<br/>study, eval, audit)]
        B[(content-addressed files)]
    end
    subgraph Answer[Retrieval and answers]
        S[BM25 + dense, RRF fusion,<br/>rerank, graph expansion]
        K[Evidence packing<br/>token budget]
        G[Generator: extractive or<br/>OpenAI-compatible LLM]
        V[Citation validator,<br/>conflict check, abstention]
    end
    UI --> AUTH --> API
    CLI --> API
    API --> Q --> P --> C --> E --> DB
    P --> B
    API --> S --> K --> G --> V --> API
    S --> DB
```

More detail in [docs/architecture.md](docs/architecture.md), and the design decisions in
[docs/adr](docs/adr).

## Quick start

Needs Python 3.11 or newer. Node is only needed to rebuild the web app, which ships prebuilt.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

cognivault demo                      # 3 users, 14 documents, a study set, the graph and an evaluation run
cognivault serve                     # http://localhost:8000
```

Sign in as `demo-owner`, `demo-editor` or `demo-viewer` with the demo password
`demo-password-not-secret`. It's a fixed demo value printed by the demo command; real accounts set
their own.

To start with an empty library instead, run `cognivault serve` on a fresh data folder. It prints a
one-time setup code; enter it in the browser to create the first admin account.

### With Docker

```bash
docker compose up --build                    # http://localhost:8000, seeded with the demo library
docker compose --profile ollama up --build   # also starts a local Ollama server
```

The image builds the web app in a Node stage, runs as a non-root user, includes Tesseract for scanned
PDFs and keeps all data in the `cognivault-data` volume. The port is published on `127.0.0.1` only.

### Make targets

`make install`, `make demo`, `make test`, `make lint`, `make eval`, `make ui`, `make docker`.

## Demo walkthrough

`cognivault demo` prints a short tour; [scripts/demo.sh](scripts/demo.sh) runs it, then the questions
below, then the health check, then serves the app.

```text
$ cognivault ask --as demo-owner "What is supervised learning?"
[answered] Supervised learning is a type of machine learning in which a model learns from labelled
examples, where each input comes with the correct output. [E1]
  [E1] machine-learning-basics.pdf (page 1): Machine Learning Basics Supervised learning is ...

$ cognivault ask --as demo-owner "How much is the final exam worth?"
[conflict] The final exam is worth 50% of the course grade. [E1] The final exam is worth 40% of the course grade. [E2]
  reason: Your documents disagree. Both versions are shown with their sources.

$ cognivault ask --as demo-viewer "How much is the final exam worth?"
[answered] The final exam is worth 40% of the course grade. [E1]      # the 2026 handbook is restricted

$ cognivault ask --as demo-owner "What is the capital of France?"
[abstained]
  reason: Your documents don't seem to cover this. Not found: capital, france.
```

In the web app, ask the same questions on **Ask** and click a citation to open the source. Then look
at **Search** with its lane badges, review a few cards in **Study**, click a concept in **Graph**, and
run an evaluation in **Evaluate**. Sign in as `demo-viewer` to see what a read-only member gets.

## Evaluation

`cognivault eval` runs 69 labelled questions against the demo library. Latest run (all cases,
hashing embedder, CPU):

| Configuration | Recall@10 | MRR@10 | nDCG@10 | Hit rate 95% CI | p95 ms |
|---|---:|---:|---:|---|---:|
| Keyword (BM25) | 1.000 | 1.000 | 1.000 | 0.94–1.00 | 0.6 |
| Semantic (dense) | 1.000 | 0.983 | 0.988 | 0.94–1.00 | 0.9 |
| Hybrid (RRF) | 1.000 | 1.000 | 1.000 | 0.94–1.00 | 1.0 |
| Hybrid + re-rank | 1.000 | 1.000 | 1.000 | 0.94–1.00 | 3.1 |
| Hybrid + re-rank + graph | 1.000 | 1.000 | 1.000 | 0.94–1.00 | 2.9 |

| Answer behaviour | Correct | 95% CI |
|---|---:|---|
| Answerable | 56/56 | 0.94–1.00 |
| Unanswerable (abstains) | 8/8 | 0.68–1.00 |
| Conflict (shows both) | 3/3 | 0.44–1.00 |
| Injection (ignored) | 2/2 | 0.34–1.00 |

Read these numbers as a regression check, not a benchmark: the corpus is small, it was written for
the demo, and the same cases were used while tuning. The wide confidence intervals on the small
groups say exactly that. See [docs/evaluation.md](docs/evaluation.md) for how cases, splits and
metrics work and how to evaluate your own library.

## Command line

```text
cognivault init | serve | worker | demo [--reset]
cognivault user add|list
cognivault workspace create|member
cognivault ingest PATH... [--no-wait]
cognivault list | jobs
cognivault search QUERY [--mode lexical|dense|hybrid]
cognivault ask QUESTION [--mode ...] [--graph] [--generator extractive|llm]
cognivault study generate|due|stats [--cards N] [--quizzes N] [--accept]
cognivault graph [--focus CONCEPT] [--depth N] [--rebuild]
cognivault eval [--split dev|test] [--fail-under 0.9] [--out report.md]
cognivault backup create|list|verify|restore [NAME] [--target FOLDER]
cognivault export | doctor [--repair]
```

Run `cognivault COMMAND --help` for options. Most commands take `--data` (or `COGNIVAULT_DATA`) and
`--as USER` to act as a specific account.

## Configuration

All settings are environment variables; `cognivault doctor` reports what is in use.

| Variable | Default | What it does |
|---|---|---|
| `COGNIVAULT_DATA` | `./.cognivault` | Data folder (database and stored files) |
| `COGNIVAULT_EMBEDDER` | `hashing` | `hashing` (offline, deterministic) or `ollama` |
| `COGNIVAULT_OLLAMA_URL` | `http://localhost:11434` | Ollama server for embeddings |
| `COGNIVAULT_OLLAMA_EMBED_MODEL` | `nomic-embed-text` | Embedding model |
| `COGNIVAULT_GENERATOR` | `extractive` | `extractive` (quotes sentences) or `llm` |
| `COGNIVAULT_LLM_BASE_URL` | `http://localhost:11434/v1` | Any OpenAI-compatible endpoint |
| `COGNIVAULT_LLM_MODEL` | `llama3.2:3b` | Model for `llm` answers |
| `COGNIVAULT_LLM_API_KEY` | empty | Only if your endpoint needs one |
| `COGNIVAULT_RERANKER` | `overlap` | `overlap` or `none` |
| `COGNIVAULT_MAX_UPLOAD_MB` | `50` | Per-file upload limit |
| `COGNIVAULT_WORKSPACE_QUOTA_MB` | `2048` | Storage quota per workspace |
| `COGNIVAULT_PARSER_ISOLATION` | `1` | Parse untrusted files in a separate process |
| `COGNIVAULT_ALLOWED_HOSTS` | `127.0.0.1,localhost,[::1],testserver` | Host header allowlist |
| `COGNIVAULT_COOKIE_SECURE` | `0` | Set to `1` behind HTTPS |
| `COGNIVAULT_EMBEDDED_WORKER` | `1` | Run the job worker inside `serve` |
| `COGNIVAULT_LOG_LEVEL` | `INFO` | JSON logs to stderr, secrets redacted |

Vectors are stored per embedder, so results from different embedders are never mixed; `doctor`
reports chunks that still need vectors for the current one.

## API

A JSON API under `/api/v1` backs the web app: sessions, users, workspaces and members, documents and
grants, pages (text, PNG render, highlight boxes), jobs, search, ask, conversations and feedback, graph,
study, evaluation, export, backups, doctor and metrics. Errors share one shape:
`{"code", "message", "request_id", "retryable"}`. Full list in [docs/api.md](docs/api.md).

## Project layout

```text
cognivault/          Python package: API, CLI, ingestion, retrieval, answers, graph, study, eval, ops
cognivault/static/   built web app (from frontend/)
frontend/            React 19 + TypeScript + Vite source
sample_data/         14 demo documents and 69 labelled evaluation questions
tests/               373 tests (pytest)
docs/                architecture, API, evaluation, decisions, screenshots
scripts/             demo script, Docker entrypoint, sample file generators
```

## Development

```bash
pip install -e ".[dev]"
pytest -q                               # 373 tests, about 30 seconds
ruff check . && ruff format --check .
cd frontend && npm ci && npm run dev    # Vite dev server on :5173, proxies /api to :8000
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs lint, the tests on Python 3.11 to 3.13,
the demo with a Recall@10 gate, an API smoke test, a TypeScript check and build of the web app, and a
Docker build.

## What's built from the plan, and what isn't

Cognivault follows its design plan. This version covers all 18 plan components, with
these deliberate simplifications:

- **Vector search** is exact NumPy cosine search over vectors stored in SQLite, not Qdrant. That is
  fast for a personal or class library; a dedicated vector store is the next step for large ones.
- **Reranking** uses a transparent term-overlap scorer (coverage, bigrams, proximity, headings), not a
  cross-encoder model.
- **Passwords** use scrypt from the Python standard library rather than Argon2id, to avoid native extras.
- **Answers** are not streamed; the extractive generator answers in milliseconds, and the LLM path
  returns once validation finishes.
- **OCR** needs Tesseract installed (the Docker image has it). Without it, scanned PDFs are stored but
  get no text, and `doctor` warns.
- **Evaluation** uses a small, hand-written corpus. It catches regressions; it doesn't prove quality on
  your own documents. Add your own cases to measure that.

## Security

Cognivault is built to run on your own machine. It binds to `127.0.0.1` by default, uses HttpOnly
session cookies with CSRF tokens, checks the Host and Origin headers, rate-limits sign-in, isolates
file parsing in a subprocess, and never logs document text. Read [SECURITY.md](SECURITY.md) before
exposing it on a network.

## License

MIT. See [LICENSE](LICENSE).

---

Part of [my software portfolio](https://ariovistas.github.io): projects across AI, security, cloud, DevOps, backend and web.
