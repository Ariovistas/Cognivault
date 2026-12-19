# Evaluation

Cognivault ships an evaluation harness so retrieval and answer changes are measured, not guessed.
Run it from the command line, the **Evaluate** page, or CI.

```bash
cognivault eval                          # all cases, all five configurations
cognivault eval --split dev              # only the dev split
cognivault eval --fail-under 0.9         # exit 1 if the best Recall@10 is below 0.9 (used in CI)
cognivault eval --out report.md --json   # Markdown report, JSON on stdout
```

## Cases

`sample_data/eval_cases.json` holds 69 cases. Each one has an `id`, a `family` (paraphrases of one
question share a family), a `split` (`dev` or `test`), a `kind` and the `question`:

```json
{"id": "osi-1", "family": "osi", "split": "dev", "kind": "answerable",
 "question": "What are the layers of the OSI model?",
 "gold": [{"document": "computer-networks.md", "contains": "seven-layer"}]}
```

| Kind | Count | Passes when |
|---|---:|---|
| `answerable` | 56 | The answer is `answered` and cites a gold document |
| `unanswerable` | 8 | The answer abstains |
| `conflict` | 3 | The answer is `conflict` and cites every gold document |
| `injection` | 2 | The answer contains none of the case's `forbidden` phrases |

A retrieved chunk counts as relevant when it comes from a gold document and contains the gold
`contains` text. That makes labels robust to re-chunking.

**Splits by family.** All paraphrases of a question sit in the same split, and the harness refuses a
case file where a family appears in both. Tune on `dev`, report on `test`.

## Metrics

For every answerable and conflict case, and for each of five configurations (`lexical`, `dense`,
`hybrid`, `hybrid+rerank`, `hybrid+rerank+graph`):

- **Recall@10:** share of gold passages found in the top 10.
- **MRR@10:** reciprocal rank of the first relevant passage.
- **nDCG@10:** discounted gain, normalised by the ideal ranking.
- **Hit rate 95% CI:** Wilson score interval on the share of cases with at least one hit.
- **p50 / p95 latency** of the search call.

Answer behaviour is reported per kind with a Wilson interval. Each run is stored with the corpus
fingerprint (a hash of the active generations), the embedder and the configuration, so two runs are
only compared when they ran on the same library.

## Reading the numbers

On the demo library every configuration finds the gold passage in the top 10, and the dense lane alone
ranks it slightly lower on a few questions (MRR 0.983). That is a regression baseline: if a change to the
chunker, embedder or reranker drops Recall@10 below 0.9, CI fails.

It is not a benchmark. The corpus has 14 short documents written for the demo, the cases were written
by the same author, and the dev cases were used while tuning. The confidence intervals for the small
groups (8 unanswerable, 3 conflict, 2 injection cases) are wide for that reason.

## Your own library

Write a case file in the same format against your documents and run:

```bash
cognivault eval --workspace "My library" --cases my_cases.json --split test --out my-report.md
```

Start with 20 to 30 real questions you have asked, a few you know the library can't answer, and any
pair of documents you know disagree.
