# 0003: Index builds are staged and swapped in atomically

**Status:** accepted

## Context
Re-indexing a document (new revision, new chunker, new embedder) used to delete and rewrite its chunks.
A crash or a slow worker in the middle could leave a document half indexed, or let two workers write
over each other.

## Decision
Every build writes a new *generation* in state `STAGED`. After verification (the expected number of chunks,
a vector for every chunk, consistent dimensions) one transaction makes it `ACTIVE` with a compare-and-swap on the
document's active generation, and retires the old one. Jobs hold a lease and a fence token; a worker
whose lease expired gets `LeaseLost` on its next write and can't activate anything.

## Consequences
- Search always sees one complete generation per document.
- Retired generations stay as records of what was indexed when; `doctor` reports staged generations
  that no running job owns.
- Conversation turns record which generations they used, so stale turns can be hidden.
