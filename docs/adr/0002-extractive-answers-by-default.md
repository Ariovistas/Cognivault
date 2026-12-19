# 0002: Extractive answers by default, LLM optional

**Status:** accepted

## Context
A study tool that invents facts is worse than none. Local LLMs vary a lot in quality, and many users
won't have one running.

## Decision
The default generator quotes the best supporting sentences from the packed evidence. An
OpenAI-compatible LLM generator is available with `COGNIVAULT_GENERATOR=llm`. Both go through the same
citation validator, conflict check and abstention rules, and if the LLM fails the extractive answer is
used and the trace says why.

## Consequences
- Works offline with no model download, deterministically, which keeps tests and CI meaningful.
- Extractive answers read less smoothly than generated ones and can't combine facts across sentences.
- Because validation is shared, switching generators never weakens the citation guarantee.
