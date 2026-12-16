---
mode: agent
description: Explain a named module in agent-trace from the code itself
---

Explain the module I name, reading the actual code in this repo - not
the README. Cover: what it does, its inputs and outputs, the invariants
it enforces, and how it connects to the rest of the system.

Ground rules that apply in this repo:

- Events are schema v1; ingestion and verification fail loudly on unknown versions - never silently coerce or skip.
- The store is append-only and SHA-256 hash-chained; appends refuse to extend a broken chain.
- Decision records come ONLY from computed decision points. An LLM self-explanation, if stored at all, is labeled rationale_annotation, never decision_record.
- The dashboard is read-only and all its data flows through agenttrace/query.py from the store - no side channels.
- Redaction happens at capture/ingest; a redacted value never reaches the store.

If the code contradicts the docs, say so and cite the file. Keep the
explanation tight; quote signatures, not whole files.
