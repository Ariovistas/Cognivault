# Design decisions

Short records of the choices that shape Cognivault, in the order they were made.

| # | Decision | Status |
|---|---|---|
| [0001](0001-sqlite-for-everything.md) | One SQLite database for documents, FTS, vectors, jobs and the graph | Accepted |
| [0002](0002-extractive-answers-by-default.md) | Extractive answers by default, LLM optional | Accepted |
| [0003](0003-staged-generations.md) | Index builds are staged and swapped in atomically | Accepted |
| [0004](0004-permissions-before-retrieval.md) | Permissions filter retrieval, then are checked again | Accepted |
