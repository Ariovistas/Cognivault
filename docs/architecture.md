# Architecture

Cognivault is one Python process (FastAPI + an embedded job worker) over one SQLite database in WAL
mode and a content-addressed file store. The React web app is built into `cognivault/static` and served
by the same process. Everything below runs offline by default.

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant J as Job worker
    participant D as SQLite + files
    U->>A: POST /documents (file, Idempotency-Key)
    A->>D: hash file, write blob (fsync + rename), record revision + ingest job
    A-->>U: 202 job id
    J->>D: claim job (lease + fence token)
    J->>J: parse (isolated process) -> pages -> chunks -> embeddings
    J->>D: write STAGED generation, verify, swap to ACTIVE in one transaction
    U->>A: POST /conversations/{id}/turns (question)
    A->>D: permission-filtered BM25 + vector search
    A->>A: RRF fusion, rerank, pack evidence, generate, validate, recheck permissions
    A-->>U: claims with [E1] citations, evidence offsets, trace
```

## Modules

| Module | Plan component | Responsibility |
|---|---|---|
| `auth.py` | C001 | Accounts, scrypt passwords, sessions (hashed tokens), CSRF tokens, setup code, sign-in throttle |
| `policy.py` | C001 | Workspaces, roles, document grants, the `Actor` every query runs as |
| `vault.py` | C002 | Upload intake: type check, hashing, blob store, revisions, idempotency keys, quotas |
| `parsers.py`, `ocr.py`, `pdfview.py` | C003 | PDF, DOCX, HTML, Markdown and text parsing in an isolated process; Tesseract OCR; page rendering and word boxes |
| `chunker.py` | C004 | Page- and section-aware chunks with exact offsets: `page_text[start:end] == chunk.text` |
| `jobs.py` | C005 | Durable jobs: leases, fence tokens, stages, verification, retries with jittered backoff, cancel, purge |
| `embeddings.py` | C006 | Hashing embedder (offline, deterministic) and Ollama; vectors keyed by embedder fingerprint |
| `search.py` | C007, C008 | FTS5 BM25 lane, dense lane, Reciprocal Rank Fusion (k = 60), filters, trace |
| `rerank.py`, `packing.py` | C009 | Overlap reranker; evidence packing with a token budget and page merging |
| `graph.py` | C010 | Concept extraction (acronyms, capitalized terms, defined terms), co-occurrence edges, review |
| `answer.py` | C011, C012 | Coverage check, extractive or LLM generation, citation validation, conflicts, abstention |
| `conversations.py` | C013 | Multi-turn chats, follow-up rewriting from the user's own questions, hidden stale turns, feedback |
| `study.py` | C014 | Card and quiz drafting, review, attempts, 1/3/7/14 day schedule |
| `evaluate.py` | C015 | Case files, splits, retrieval metrics, Wilson intervals, answer behaviour, reports |
| `backup.py`, `export.py`, `doctor.py`, `obs.py` | C016, C017 | Backups and restore, export, health checks and repair, JSON logs, metrics |
| `api.py`, `cli.py`, `frontend/` | C018 | REST API, command line, web app |

## Data model

One SQLite database holds 27 tables. The important relationships:

- `documents` 1 to many `revisions` (immutable, one per uploaded file version) 1 to many `pages`.
- `generations` are index builds of a revision with a given chunk policy and embedder. Exactly one
  generation per document is `ACTIVE`; a new one is `STAGED` until verified, then swapped in with a
  compare-and-swap on the document row.
- `chunks` belong to a generation and carry `page`, `start`, `end` and a text hash. `chunks_fts` is the
  FTS5 index; `chunk_vectors` stores one vector per chunk per embedder.
- `graph_nodes`, `graph_mentions` (exact offsets), `graph_edges` and `edge_evidence`.
- `conversations` and `turns` (each turn stores its result and the chunks it depended on).
- `study_sets`, `study_items` (with source offsets) and `study_attempts`.
- `jobs`, `idempotency_keys`, `eval_runs`, `audit_events`, `users`, `sessions`, `workspaces`,
  `memberships`, `document_grants`, `blobs`.

Schema changes go through numbered migrations; a database from a newer version is refused rather
than altered.

## Retrieval and answering

1. **Permission filter.** The actor's visible documents are computed once and applied inside both
   lanes, so restricted chunks never become candidates.
2. **Lanes.** BM25 over FTS5 with Porter stemming (headings weighted twice the body) and exact cosine search over vectors for the
   current embedder. Each lane returns up to 50 candidates.
3. **Fusion.** Reciprocal Rank Fusion with k = 60. Optional graph expansion adds chunks that mention
   concepts linked to the query's concepts, at a lower weight.
4. **Rerank.** The overlap reranker scores coverage of query terms, bigrams, proximity and heading
   matches. It is deterministic and every score is shown in the trace.
5. **Packing.** Up to six evidence items within a token budget, merging neighbouring chunks from the
   same page into one span.
6. **Coverage.** If the evidence lacks too many of the question's content words, the answer abstains
   and names the missing words.
7. **Generation.** Extractive (quotes the best supporting sentences) or any OpenAI-compatible chat
   endpoint, which must return claims with evidence ids.
8. **Validation.** Every claim must cite existing evidence and overlap it enough. Unsupported claims are
   dropped and the generator gets one repair. Instruction-like sentences in evidence are never quoted.
9. **Conflicts.** Claims from different documents that give different numbers for the same subject are
   returned together as a `conflict`.
10. **Recheck.** If any grant changed while answering and some evidence is no longer visible, the
    answer is withheld and the user is asked to ask again.

## Web app

`frontend/` is React 19 + TypeScript + Vite with no UI framework. Pages: Ask, Library, Search, Study,
Graph, Evaluate, Admin. The source viewer loads `/pages/{n}` for text and, for PDFs,
`/pages/{n}/image.png` plus `/pages/{n}/boxes?start&end`, which maps character offsets to word boxes
on the rendered page. When a claim's citation is clicked, the viewer narrows the highlight to the
claim's own sentence when it appears in the page text.
