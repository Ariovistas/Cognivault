# Changelog

All notable changes to Cognivault. The format follows [Keep a Changelog](https://keepachangelog.com/)
and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-18

The full build of the design plan on top of the beta.

### Added
- **Accounts and permissions:** local accounts with scrypt passwords, first-admin setup code,
  workspaces, owner / editor / viewer roles, per-document grants, session cookies with CSRF tokens,
  Host and Origin checks, sign-in rate limiting and an audit log.
- **Durable jobs:** ingestion, re-indexing and re-embedding run as background jobs with leases, fence
  tokens, retries with backoff and cancellation; an embedded worker in `serve` or `cognivault worker`.
- **Ingestion:** Word (.docx) support, PDF page rendering and word boxes for highlights, optional
  Tesseract OCR for scanned pages, isolated parser process with memory and time limits, zip-bomb
  guard, upload idempotency keys, size limits and workspace quotas.
- **Retrieval:** evidence packing with a token budget, an overlap reranker, graph expansion and a
  per-query trace with lane ranks and stage timings.
- **Answers:** conflict detection that shows both sides with sources, injection-resistant evidence
  handling, an OpenAI-compatible LLM generator next to the extractive one, permission recheck before
  returning.
- **Conversations:** multi-turn chats with follow-up rewriting, stored turns and answer feedback.
- **Knowledge graph:** concepts and evidence-backed co-occurrence links, editor review, manual relations.
- **Study:** card and quiz drafting from definitions, accept / reject review, attempts and a 1, 3, 7, 14
  day spaced-repetition schedule.
- **Evaluation:** 69 labelled cases with dev / test splits by topic family, five retrieval
  configurations, Wilson confidence intervals, answer behaviour checks, Markdown reports and a
  `--fail-under` gate.
- **Operations:** backups with checksummed manifests, verify and restore, workspace export by role,
  `doctor` with repair, JSON logs with redaction and Prometheus metrics.
- **Web app:** React 19 + TypeScript + Vite app with Ask, Library, Search, Study, Graph, Evaluate and
  Admin pages, and a source viewer that boxes cited words on the PDF page.
- **Packaging:** Dockerfile, Docker Compose with an optional Ollama profile, Makefile, demo script and a
  GitHub Actions workflow (lint, tests on 3.11 to 3.13, evaluation gate, web build, Docker build).
- 14 sample documents, including two conflicting handbooks and a planted injection document.
- Tests grew from 30 to 373.

### Changed
- The vanilla JavaScript page was replaced by the React web app.
- The demo now creates three users and a restricted document to show permissions.

## [0.1.0b0] - 2026-12-17

### Added
- Beta: single-user local library with Markdown, HTML, text and PDF ingestion, exact-offset chunks,
  BM25, dense and hybrid search, cited extractive answers with abstention, draft flash cards, a small
  evaluation and a basic web page.
