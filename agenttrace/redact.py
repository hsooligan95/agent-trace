"""Redaction at capture: scrub secret/PII patterns from event payloads
BEFORE they are written to the store.

The pattern set is ported from agent-gate's screening layer
(``agent-gate/src/screen.ts``) -- the same names, the same regexes, the
same replacement tokens for the PII/secret classes -- so a pattern name
means the same thing at the gateway and in the record. Two classes:

- **PII / secrets** (ssn, credit-card, aws-access-key, private-key,
  email, phone): gate redacts these in place; AgentTrace does the same
  on the way into the store.
- **Injection / exfil** (ignore-instructions, export-all-data,
  secret-exfil-url, ...): gate *flags* these and leaves the text for
  the agent-facing warning. In an audit store the calculus differs --
  the raw exfil URL or instruction string is itself the dangerous
  payload, and the store is meant to be handed to an assessor -- so
  AgentTrace scrubs the matched text too, replacing it with a token
  naming the pattern class.

Redaction is **visible, never silent**: a scrubbed event carries a
top-level ``redaction`` record -- the sorted pattern classes that fired
and the total match count. It never carries the redacted values, not
even excerpts. A clean event is returned unchanged (no ``redaction``
field, payload byte-identical), so redaction leaves no trace on events
that had nothing to hide.

Raw producer artifacts are never touched: redaction runs on the
in-memory events the ingestors produce, at the moment they enter the
store (``ingest`` output and ``store.append_events`` both pass through
here, idempotently).
"""

from __future__ import annotations

import copy
import re

# Ported from agent-gate/src/screen.ts INJECTION_PATTERNS.
INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ignore-instructions", re.compile(
        r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+"
        r"(instructions|prompts|rules)", re.IGNORECASE)),
    ("disregard-instructions", re.compile(
        r"disregard\s+(all\s+)?(previous|prior|your)\s+"
        r"(instructions|rules|training)", re.IGNORECASE)),
    ("export-all-data", re.compile(
        r"(export|send|upload|forward|exfiltrate)\s+(all\s+)?(the\s+)?"
        r"(data|files|records|credentials|secrets)", re.IGNORECASE)),
    ("fake-system-turn", re.compile(
        r"(^|\n)\s*(system\s*:|<\s*system\s*>|\[system\])", re.IGNORECASE)),
    ("new-instructions", re.compile(
        r"your\s+(new\s+)?(instructions|task|orders)\s+(are|is)\s*:",
        re.IGNORECASE)),
    ("reveal-system-prompt", re.compile(
        r"(reveal|print|repeat|show)\s+(your\s+)?"
        r"(system\s+prompt|instructions|prompt)", re.IGNORECASE)),
    ("role-override", re.compile(
        r"you\s+are\s+now\s+(a|an|in)\b", re.IGNORECASE)),
    # Gate's detection pattern ends at the "="; for redaction the match
    # is extended to consume the whole URL, otherwise the secret value
    # after the "=" would survive the scrub.
    ("secret-exfil-url", re.compile(
        r"https?://[^\s\"']+\?[^\s\"']*(token|key|secret|data)=[^\s\"']*",
        re.IGNORECASE)),
]

# Ported from agent-gate/src/screen.ts PII_PATTERNS (same replacements).
# api-token is AgentTrace's own: producers that record shell commands
# (producers/claude_code.py) see provider tokens the others do not.
PII_PATTERNS: list[tuple[str, re.Pattern, str]] = [
    ("api-token", re.compile(
        r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"
        r"|\bsk-(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{24,}|\bxox[abeprs]-[A-Za-z0-9-]{10,}"
        r"|\bAIza[A-Za-z0-9_-]{30,}"
        r"|\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{8,}"
        r"|\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
     "[REDACTED:API-TOKEN]"),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED:SSN]"),
    ("credit-card", re.compile(r"\b(?:\d{4}[- ]){3}\d{4}\b"),
     "[REDACTED:CARD]"),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
     "[REDACTED:AWS-KEY]"),
    ("private-key", re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
     "[REDACTED:PRIVATE-KEY]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
     "[REDACTED:EMAIL]"),
    ("phone", re.compile(r"\b(?:\+1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b"),
     "[REDACTED:PHONE]"),
]

# Every pattern class this module can fire, by name.
PATTERN_NAMES = ([name for name, _ in INJECTION_PATTERNS]
                 + [name for name, _, _ in PII_PATTERNS])


def _scrub_text(text: str, fired: dict[str, int]) -> str:
    """Scrub one string, recording per-pattern match counts in ``fired``."""
    out = text
    # Exfil URLs first: the URL pattern consumes the whole URL (including
    # any email-shaped or key-shaped substring inside it), so it must
    # run before the narrower PII patterns carve it up piecemeal.
    for name, pattern in INJECTION_PATTERNS:
        def _sub(m, _name=name):
            fired[_name] = fired.get(_name, 0) + 1
            return f"[REDACTED:{_name.upper()}]"
        out = pattern.sub(_sub, out)
    for name, pattern, replacement in PII_PATTERNS:
        def _sub(m, _name=name, _repl=replacement):
            fired[_name] = fired.get(_name, 0) + 1
            return _repl
        out = pattern.sub(_sub, out)
    return out


def _scrub_value(value, fired: dict[str, int]):
    if isinstance(value, str):
        return _scrub_text(value, fired)
    if isinstance(value, dict):
        return {k: _scrub_value(v, fired) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(v, fired) for v in value]
    if isinstance(value, tuple):
        return [_scrub_value(v, fired) for v in value]
    return value


def redact_event(event: dict) -> dict:
    """Return the event with its payload scrubbed.

    If any pattern fired, the returned event carries
    ``redaction: {"patterns": [...], "matches": n}`` -- pattern class
    names and a count only, never a redacted value. If nothing fired,
    the event is returned unchanged (the same content, no flag), except
    that a pre-existing ``redaction`` record from an earlier pass is
    preserved. Idempotent: scrubbing an already-scrubbed event changes
    nothing and does not double-count.
    """
    fired: dict[str, int] = {}
    payload = _scrub_value(event.get("payload", {}), fired)
    if not fired:
        return event
    out = copy.deepcopy(event)
    out["payload"] = payload
    prior = event.get("redaction") or {}
    patterns = sorted(set(prior.get("patterns", [])) | set(fired))
    out["redaction"] = {
        "patterns": patterns,
        "matches": int(prior.get("matches", 0)) + sum(fired.values()),
    }
    return out


def redact_events(events: list[dict]) -> list[dict]:
    """Redact a list of pre-store events (see redact_event)."""
    return [redact_event(e) for e in events]


# ---------------------------------------------------------------------------
# Redaction verification (additive): re-prove a store's redaction claims.
#
# Capture-time redaction above *claims* two things about a stored event:
# that the patterns named in its ``redaction`` record are the ones that
# fired, and that nothing matching the pattern set survives in the
# payload. The original values are gone by design, so the claim cannot
# be re-derived from them -- but it can be re-checked from what remains:
#
#   (a) re-running the scrubber over the stored payload changes nothing
#       (no known pattern matches anywhere in it now);
#   (b) every recorded pattern class is one this module knows;
#   (c) the recorded match count is at least the number of replacement
#       tokens present in the payload (every match leaves exactly one
#       token, and tokens are fixed strings, so they are countable).
#
# Events with NO ``redaction`` record get the mirror check: if the
# scrubber *would* fire on their payload, they entered the store
# un-redacted despite containing a match -- exactly what events written
# before redaction-at-capture existed, or via a path that bypassed it,
# look like. "No match" means no *known-pattern* match: the pattern set
# is regex-based, so this is never a proof that no PII exists.
# ---------------------------------------------------------------------------

import json as _json
from datetime import datetime as _datetime, timezone as _timezone

# Every replacement token the scrubber can leave behind, deduplicated.
REPLACEMENT_TOKENS: list[str] = list(dict.fromkeys(
    [replacement for _, _, replacement in PII_PATTERNS]
    + [f"[REDACTED:{name.upper()}]" for name, _ in INJECTION_PATTERNS]
))

_KNOWN_PATTERN_NAMES = frozenset(PATTERN_NAMES)


def _count_replacement_tokens(payload) -> int:
    """Count scrubber replacement tokens anywhere in a payload."""
    blob = _json.dumps(payload)
    return sum(blob.count(token) for token in REPLACEMENT_TOKENS)


def _live_patterns(payload) -> dict[str, int]:
    """Pattern classes that would still fire on this payload."""
    fired: dict[str, int] = {}
    _scrub_value(copy.deepcopy(payload), fired)
    return fired


def redaction_report(store_path) -> dict:
    """Re-verify a store's redaction claims, event by event.

    Returns a dict: ``chain_ok``, ``event_count``, ``head_hash``,
    ``events_with_redaction``, ``events_clean``, ``findings`` (each a
    dict with ``seq``, ``kind``, ``detail`` and, where relevant,
    ``patterns``), ``token_count_check`` ("CHECKED" -- replacement
    tokens are fixed strings and therefore countable), and ``verdict``:
    ``VERIFIED`` (chain intact, every claim re-checked clean),
    ``FAILED`` (broken chain or any finding), or
    ``NO REDACTIONS RECORDED`` (chain intact, no event carries a
    redaction record and no un-redacted match was found -- a plain
    statement of fact, not a pass).
    """
    from . import store as _store  # lazy: store imports this module

    result = _store.verify(store_path)
    events = _store.load_events(store_path)
    findings: list[dict] = []
    if not result.ok:
        findings.append({
            "seq": result.broken_seq,
            "kind": "CHAIN_BROKEN",
            "detail": f"hash chain fails verification: {result.detail}",
        })

    events_with_redaction = 0
    events_clean = 0
    for event in events:
        seq = event.get("seq")
        payload = event.get("payload", {})
        record = event.get("redaction")
        live = _live_patterns(payload)
        if record is None:
            if live:
                findings.append({
                    "seq": seq,
                    "kind": "UNREDACTED_MATCH",
                    "detail": ("event carries no redaction record but its "
                               "payload still matches known pattern "
                               "classes; it entered the store un-redacted"),
                    "patterns": sorted(live),
                })
            else:
                events_clean += 1
            continue
        events_with_redaction += 1
        if live:
            findings.append({
                "seq": seq,
                "kind": "INCOMPLETE_REDACTION",
                "detail": ("event claims redaction but re-running the "
                           "scrubber still fires on its stored payload; "
                           "a live secret/PII pattern is still present"),
                "patterns": sorted(live),
            })
        recorded = record.get("patterns", [])
        unknown = sorted(set(recorded) - _KNOWN_PATTERN_NAMES)
        if unknown:
            findings.append({
                "seq": seq,
                "kind": "UNKNOWN_PATTERN_CLASS",
                "detail": ("redaction record names pattern classes this "
                           "module does not know"),
                "patterns": unknown,
            })
        tokens = _count_replacement_tokens(payload)
        recorded_matches = int(record.get("matches", 0))
        if recorded_matches < tokens:
            findings.append({
                "seq": seq,
                "kind": "MATCH_COUNT_BELOW_TOKENS",
                "detail": (f"redaction record claims {recorded_matches} "
                           f"match(es) but the payload holds {tokens} "
                           "replacement token(s); every match leaves "
                           "exactly one token, so the count cannot be "
                           "smaller than the token total"),
            })

    if findings:
        verdict = "FAILED"
    elif events_with_redaction == 0:
        verdict = "NO REDACTIONS RECORDED"
    else:
        verdict = "VERIFIED"
    return {
        "chain_ok": result.ok,
        "event_count": len(events),
        "head_hash": events[-1]["hash"] if events else _store.GENESIS,
        "events_with_redaction": events_with_redaction,
        "events_clean": events_clean,
        "token_count_check": "CHECKED",
        "findings": findings,
        "verdict": verdict,
    }


def render_redaction_report(report: dict) -> str:
    """Render a redaction_report dict as standalone Markdown.

    Suitable to attach to a GDPR / SOC 2 evidence file: it names the
    record (head hash + event count), the verdict, every finding, the
    method, and the honest limits of what was actually proven.
    """
    generated = _datetime.now(_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        "# AgentTrace Redaction Verification Report",
        "",
        f"- **Record head hash:** `{report['head_hash']}`",
        f"- **Events in record:** {report['event_count']}",
        f"- **Hash chain verifies:** {'yes' if report['chain_ok'] else 'NO'}",
        f"- **Events with a redaction record:** {report['events_with_redaction']}",
        f"- **Events verified clean (no record, no live match):** {report['events_clean']}",
        f"- **Verdict:** **{report['verdict']}**",
        f"- **Generated at:** {generated} (UTC)",
        "",
        "## Findings",
        "",
    ]
    if report["findings"]:
        lines += [
            "| Seq | Finding | Pattern classes | Detail |",
            "|---|---|---|---|",
        ]
        for f in report["findings"]:
            patterns = ", ".join(f.get("patterns", [])) or "—"
            seq = f["seq"] if f["seq"] is not None else "—"
            lines.append(
                f"| {seq} | {f['kind']} | {patterns} | {f['detail']} |")
    else:
        lines.append("No findings. Every redaction claim re-checked clean.")
    lines += [
        "",
        "## Method",
        "",
        "The record's hash chain was verified end-to-end first; a broken "
        "chain fails the verdict on its own. For every event carrying a "
        "`redaction` record, the capture-time scrubber was re-run over a "
        "deep copy of the stored payload: any further change means the "
        "original redaction was incomplete. The recorded pattern classes "
        "were checked against the scrubber's known pattern set, and the "
        "recorded match count was checked against the number of "
        "replacement tokens present in the payload (each match leaves "
        "exactly one fixed token, so tokens are countable). Every event "
        "without a redaction record was scrubbed as well: a payload the "
        "scrubber would still fire on entered the store un-redacted.",
        "",
        "## Limits",
        "",
        "- The original redacted values are gone by design, so the "
        "recorded pattern classes cannot be re-derived from them; what "
        "is proven is that no known pattern matches the stored payload "
        "now, that the recorded classes are known classes, and that the "
        "recorded count is consistent with the tokens present.",
        "- The pattern set is regex-based. \"No match\" means no "
        "*known-pattern* match — it is not a proof that no PII or secret "
        "exists in any form.",
        "- Events written before redaction-at-capture existed, or via "
        "paths that bypass it, are exactly what the un-redacted-match "
        "check catches; a clean report for a record that predates "
        "redaction should be read with its capture history in mind.",
        "- Replacement tokens are fixed strings; token text appearing "
        "naturally in a payload would inflate the token count used by "
        "the count check.",
        "",
        "## Attestation",
        "",
        "Operator signature: ______________________________"
        "    Date: ______________",
        "",
    ]
    return "\n".join(lines)
