# 0004: Permissions filter retrieval, then are checked again

**Status:** accepted

## Context
Filtering search results after ranking leaks information: a restricted document can still shape the
ranking, the coverage check, the graph or a study card. Checking only once also races with a grant
being removed while an answer is generated.

## Decision
The actor's visible documents are computed first and applied inside both retrieval lanes, graph
expansion, study drafting and evaluation. Before an answer is returned, Cognivault checks whether any
grant in the workspace changed while it was working; if one did and any evidence is no longer visible,
the answer is withheld and the user is asked to ask again.

## Consequences
- A viewer gets the same answer as if restricted documents didn't exist, which the demo shows with the
  two course handbooks.
- Every answer pays for one cheap check of the workspace's permission version.
- Tests cover a restricted document in search, answers, conversations, the graph, study and export.
