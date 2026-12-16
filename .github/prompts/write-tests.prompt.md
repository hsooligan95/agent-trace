---
mode: agent
description: Write tests for a named module in agent-trace
---

Write tests for the module I name, following this repo's existing test
style, layout, and fixtures. Cover the behavior the module documents,
including these invariants where they apply:

- Events are schema v1; ingestion and verification fail loudly on unknown versions - never silently coerce or skip.
- The store is append-only and SHA-256 hash-chained; appends refuse to extend a broken chain.
- Decision records come ONLY from computed decision points. An LLM self-explanation, if stored at all, is labeled rationale_annotation, never decision_record.
- The dashboard is read-only and all its data flows through agenttrace/query.py from the store - no side channels.
- Redaction happens at capture/ingest; a redacted value never reaches the store.

Then run the test suite:

    .venv/bin/python -m pytest

Show the result. Do not claim done unless the suite is green; if a
test cannot pass, say why instead of weakening the assertion.
