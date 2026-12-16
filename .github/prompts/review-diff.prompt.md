---
mode: agent
description: Review the current diff in agent-trace against the repo invariants
---

Review my current uncommitted diff (git diff, plus staged changes).
Check it specifically against this repo's invariants:

- Events are schema v1; ingestion and verification fail loudly on unknown versions - never silently coerce or skip.
- The store is append-only and SHA-256 hash-chained; appends refuse to extend a broken chain.
- Decision records come ONLY from computed decision points. An LLM self-explanation, if stored at all, is labeled rationale_annotation, never decision_record.
- The dashboard is read-only and all its data flows through agenttrace/query.py from the store - no side channels.
- Redaction happens at capture/ingest; a redacted value never reaches the store.

Also check: no secrets or credentials introduced, Unix LF line endings
(no CRLF), no claims in docs or comments that the code does not back,
and no change to public behavior without a matching test change.

Report findings as a list ordered by severity, each with file and line.
Do not edit anything - this is a review only. Finish by running:

    .venv/bin/python -m pytest

and report whether the suite is green on this diff.
