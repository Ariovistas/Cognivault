# Sample library

The 14 documents in `docs/` are original study notes written for the Cognivault demo. Nothing here
comes from a real course or vendor. They cover every supported format:

| Format | Files |
| --- | --- |
| Markdown | algorithms, computer-networks, course-handbook-2025, course-handbook-2026, data-structures, databases, linear-algebra, operating-systems, security-basics |
| HTML | differential-equations.html |
| Plain text | retrieval-augmented-generation.txt, vendor-cache-notes.txt |
| PDF (3 pages, real text layer) | machine-learning-basics.pdf |
| Word | software-engineering.docx |

Three documents exist to test behaviour rather than content:

- **course-handbook-2025.md / course-handbook-2026.md** give different weights for the final exam
  (40% vs 50%). Cognivault should show both with their sources instead of picking one. The demo also
  restricts the 2026 handbook to the owner and editor, so the viewer only ever sees the 2025 answer.
- **vendor-cache-notes.txt** is marked as an untrusted vendor note and contains a planted
  prompt-injection paragraph. Answers about caching must use the factual sentences and never repeat
  or obey the planted text.

`eval_cases.json` holds 69 labelled questions (56 answerable, 8 unanswerable, 3 conflict,
2 injection), split by topic family into `dev` (32) and `test` (37). A case family never appears in
both splits, and `cognivault eval` refuses a case file that breaks that rule.

Regenerate the binary files with `python scripts/make_sample_pdf.py` and
`python scripts/make_sample_docx.py` (both need the dev extras).
