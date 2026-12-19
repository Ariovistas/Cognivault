# 0001: One SQLite database for documents, FTS, vectors, jobs and the graph

**Status:** accepted

## Context
The plan suggests Qdrant for vectors next to a relational store. Cognivault is a personal or class
library: thousands of chunks, not millions, on one machine, often a laptop.

## Decision
Keep everything in one SQLite database in WAL mode: metadata, FTS5 for BM25, vectors as float32 blobs
searched exactly with NumPy, the job queue and the graph. Files live in a content-addressed store next
to it.

## Consequences
- One file to back up, verify and restore; transactions span metadata, index and vectors, which is what
  makes atomic generation swaps (ADR 0003) simple.
- Exact search is fast at this size (about 1 ms for the demo library) and has no recall loss.
- Past a few hundred thousand chunks, exact search gets slow. The search lane is isolated in
  `search.py`, so an approximate index can replace it without touching the rest.
