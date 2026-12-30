"""Run continuations: one run, many segments, provable seams
(backlog 62; gap-scan wish #5).

A run's record breaks at four seams: framework handoffs (LangChain
hands to CrewAI), queue handoffs (the receiving process starts cold),
subprocesses (a child agent starts as a new process), and human
pauses (the run resumes, possibly days later, as a new process).
Adapters for each framework existed; what was missing was the JOINT:
proof that segment B is the continuation of segment A and not an
unrelated record wearing the same trace_id.

The mechanism is a run-context token plus a declaration in the
record:

- ``RunContext`` -- {trace_id, last_hash, last_seq, store_ref}: the
  identity of a run and the hash of its last recorded event. Minted
  from a store (``extract_context``), carried across the seam as a
  compact string: in a message's headers (``stamp_message``), in the
  ``AGENTTRACE_CONTEXT`` environment variable (``context_env`` /
  ``context_from_env`` -- the producers pick it up automatically),
  or persisted beside pending state for a human pause.
- ``run_continued`` -- the first event a resumed producer records.
  Its payload declares the joint: the previous segment's trace,
  store label, and the exact event hash it continues from.

Assessment (``assess_seams``) re-checks every joint against the
available evidence and reports one state, SEPARATELY from chain
integrity and from capture completeness:

- VERIFIED  every declared joint re-checked and matching; a joint
  into the same store matches an earlier event of the same trace,
  a cross-store joint matches when the prior store is supplied
- BROKEN    a joint contradicts the evidence: the declared hash
  belongs to a different trace, or the prior store was supplied
  and holds no such event (a wrong or forged joint)
- UNPROVEN  a joint is declared but the segment it continues is
  not available to check (cross-store, verified standalone), or a
  trace continues from a supplied prior store with NO declaration
  at all -- intact, but the seam is a claim, not a proof
- NONE      no continuation events and no cross-store overlap:
  records written before this module existed assess exactly as
  before

Verify exits 3 for BROKEN and UNPROVEN seams alike -- the same
class as incomplete capture (an intact record whose evidence has
a hole), never 0 (a clean pass) and never 1 (corruption).
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import store as store_mod
from .schema import new_event

TYPE_CONTINUED = "run_continued"
ENV_VAR = "AGENTTRACE_CONTEXT"
MESSAGE_HEADER = "agenttrace-context"

VERIFIED = "VERIFIED"
BROKEN = "BROKEN"
UNPROVEN = "UNPROVEN"
NONE = "NONE"

SEAMS = frozenset({"framework", "queue", "subprocess", "human_pause",
                   "manual"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class RunContext:
    """Where a run's record currently ends, in portable form.

    ``last_hash`` is the hash of the last event recorded for the
    run (GENESIS when the run has recorded nothing yet); ``last_seq``
    is that event's seq in its home store (0 when none); ``store_ref``
    is a label for the home store -- by default the store file's
    name, never a full path.
    """

    trace_id: str
    last_hash: str
    last_seq: int
    store_ref: str

    def to_dict(self) -> dict:
        return {"trace_id": self.trace_id, "last_hash": self.last_hash,
                "last_seq": self.last_seq, "store_ref": self.store_ref}

    @classmethod
    def from_dict(cls, data) -> "RunContext":
        if not isinstance(data, dict):
            raise ValueError("run context must be a JSON object")
        try:
            ctx = cls(trace_id=data["trace_id"],
                      last_hash=data["last_hash"],
                      last_seq=data["last_seq"],
                      store_ref=data["store_ref"])
        except KeyError as exc:
            raise ValueError(
                f"run context is missing field {exc}") from None
        if not isinstance(ctx.trace_id, str) or not ctx.trace_id:
            raise ValueError("run context trace_id must be a string")
        if not isinstance(ctx.last_hash, str) or not ctx.last_hash:
            raise ValueError("run context last_hash must be a string")
        if not isinstance(ctx.last_seq, int) \
                or isinstance(ctx.last_seq, bool) or ctx.last_seq < 0:
            raise ValueError("run context last_seq must be an int >= 0")
        if not isinstance(ctx.store_ref, str):
            raise ValueError("run context store_ref must be a string")
        return ctx

    def encode(self) -> str:
        """Compact string form, safe for headers and env vars."""
        raw = store_mod.canonical(self.to_dict()).encode()
        return base64.urlsafe_b64encode(raw).decode()

    @classmethod
    def decode(cls, text: str) -> "RunContext":
        try:
            raw = base64.urlsafe_b64decode(text.encode())
            return cls.from_dict(json.loads(raw))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                f"malformed run-context token: {exc}") from None


def extract_context(store_path, trace_id: str | None = None, *,
                    store_ref: str | None = None) -> RunContext:
    """Mint the current context for a run from its store.

    With ``trace_id`` given, the context points at that trace's last
    event in the store (GENESIS / seq 0 when the trace has recorded
    nothing here yet). Without one, it points at the store's last
    event and that event's trace.
    """
    path = Path(store_path)
    ref = store_ref if store_ref is not None else path.name
    events = store_mod.load_events(path) if path.exists() else []
    if trace_id is None:
        if not events:
            raise ValueError(
                "cannot mint a run context from an empty store "
                "without a trace_id")
        last = events[-1]
        return RunContext(trace_id=last["trace_id"],
                          last_hash=last["hash"], last_seq=last["seq"],
                          store_ref=ref)
    mine = [e for e in events if e["trace_id"] == trace_id]
    if not mine:
        return RunContext(trace_id=trace_id,
                          last_hash=store_mod.GENESIS, last_seq=0,
                          store_ref=ref)
    last = mine[-1]
    return RunContext(trace_id=trace_id, last_hash=last["hash"],
                      last_seq=last["seq"], store_ref=ref)


def continuation_event(*, context: RunContext, source: str,
                       agent: str | None = None, seam: str = "manual",
                       instance: str | None = None,
                       ts: str | None = None) -> dict:
    """Build a pre-store run_continued event declaring the joint."""
    if seam not in SEAMS:
        raise ValueError(f"seam must be one of {sorted(SEAMS)}")
    payload = {
        "run_id": context.trace_id,
        "producer": source,
        "seam": seam,
        "continues": {
            "trace_id": context.trace_id,
            "store_ref": context.store_ref,
            "last_hash": context.last_hash,
            "last_seq": context.last_seq,
        },
    }
    return new_event(trace_id=context.trace_id, ts=ts or _now(),
                     source=source, agent=agent or source,
                     type=TYPE_CONTINUED, payload=payload,
                     instance=instance)


def begin_segment(store_path, context: RunContext, **kwargs) -> dict:
    """Append the run_continued declaration; returns it as stored."""
    store_mod.append_events(
        store_path, [continuation_event(context=context, **kwargs)])
    return store_mod.load_events(store_path)[-1]


def stamp_message(message: dict, context: RunContext) -> dict:
    """Carry the context in a message dict's headers (queue seam).

    Convention: the encoded token lives at
    ``message["headers"]["agenttrace-context"]``; a ``headers``
    mapping is created when the message has none. Returns the
    message for chaining.
    """
    headers = message.setdefault("headers", {})
    headers[MESSAGE_HEADER] = context.encode()
    return message


def extract_from_message(message: dict) -> RunContext | None:
    """The context a message carries, or None when it carries none."""
    headers = message.get("headers") or {}
    token = headers.get(MESSAGE_HEADER)
    if token is None:
        return None
    return RunContext.decode(token)


def context_env(context: RunContext) -> dict:
    """Environment entries carrying the context (subprocess seam)."""
    return {ENV_VAR: context.encode()}


def context_from_env(environ=None) -> RunContext | None:
    """The context the environment carries, or None when unset.

    A malformed token raises ValueError: silently ignoring a
    corrupt carrier would manufacture an unlinked record while
    looking like a linked one.
    """
    env = os.environ if environ is None else environ
    token = env.get(ENV_VAR)
    if token is None:
        return None
    return RunContext.decode(token)


def _declared(event: dict) -> dict:
    return (event.get("payload") or {}).get("continues") or {}


def assess_seams(events: list[dict],
                 prior_events: list[dict] | None = None) -> dict:
    """Re-check every declared joint against the available evidence.

    ``events`` is the store under assessment; ``prior_events``, when
    supplied, is the previous segment's store -- the evidence a
    cross-store joint is checked against. Returns {"state",
    "seams", "problems"}: each seam entry names its seq, trace,
    carrier, and verdict; each problem is one BROKEN or UNPROVEN
    seam in words. See the module docstring for the states.
    """
    ordered = sorted(events, key=lambda e: e.get("seq", 0))
    by_hash = {e["hash"]: e for e in ordered}
    prior_by_hash = ({e["hash"]: e for e in prior_events}
                     if prior_events is not None else {})
    seams: list[dict] = []
    problems: list[str] = []

    for e in ordered:
        if e["type"] != TYPE_CONTINUED:
            continue
        payload = e.get("payload") or {}
        declared = _declared(e)
        d_hash = declared.get("last_hash")
        d_trace = declared.get("trace_id") or e["trace_id"]
        entry = {"seq": e["seq"], "trace_id": e["trace_id"],
                 "seam": payload.get("seam") or "manual",
                 "declared_hash": d_hash, "verdict": None, "detail": ""}
        if d_hash == store_mod.GENESIS:
            entry["verdict"] = VERIFIED
            entry["detail"] = ("declared start: the run had recorded "
                               "no events before this seam")
        elif d_hash in by_hash:
            target = by_hash[d_hash]
            if target["trace_id"] != d_trace:
                entry["verdict"] = BROKEN
                entry["detail"] = (
                    f"the declared hash belongs to trace "
                    f"{target['trace_id']!r}, not {d_trace!r}")
            elif target.get("seq", 0) < e["seq"]:
                entry["verdict"] = VERIFIED
                entry["detail"] = (f"joint into this store at seq "
                                   f"{target['seq']}")
            else:
                entry["verdict"] = BROKEN
                entry["detail"] = (
                    f"the declared hash is at seq {target['seq']}, "
                    f"which does not precede the joint itself")
        elif prior_events is not None and d_hash in prior_by_hash:
            target = prior_by_hash[d_hash]
            if target["trace_id"] == d_trace:
                entry["verdict"] = VERIFIED
                entry["detail"] = (f"joint into the prior store at "
                                   f"its seq {target['seq']}")
            else:
                entry["verdict"] = BROKEN
                entry["detail"] = (
                    f"the declared hash belongs to trace "
                    f"{target['trace_id']!r} in the prior store, not "
                    f"{d_trace!r}")
        elif prior_events is not None:
            entry["verdict"] = BROKEN
            entry["detail"] = (
                "the prior store was supplied and holds no event "
                f"with the declared hash {str(d_hash)[:16]}...: the "
                "joint is wrong, or the prior record is not the "
                "segment this run continues")
        else:
            entry["verdict"] = UNPROVEN
            entry["detail"] = (
                "the segment this joint continues is not in this "
                "store and no prior store was supplied to check it "
                "against")
        seams.append(entry)
        if entry["verdict"] != VERIFIED:
            problems.append(
                f"seam at seq {e['seq']} (trace {e['trace_id']!r}, "
                f"{entry['seam']}): {entry['verdict']} -- "
                f"{entry['detail']}")

    if prior_events is not None:
        # A trace present in BOTH stores, sharing no event hashes,
        # is a further segment of the run -- with no run_continued
        # declaration, its seam is unproven by construction.
        declared_traces = {s["trace_id"] for s in seams}
        prior_traces = {e["trace_id"] for e in prior_events}
        for e in ordered:
            trace = e["trace_id"]
            if trace in declared_traces or trace not in prior_traces:
                continue
            declared_traces.add(trace)
            mine = {x["hash"] for x in ordered
                    if x["trace_id"] == trace}
            theirs = {x["hash"] for x in prior_events
                      if x["trace_id"] == trace}
            if mine & theirs:
                continue  # an overlapping copy, not a continuation
            seams.append({"seq": e["seq"], "trace_id": trace,
                          "seam": "undeclared", "declared_hash": None,
                          "verdict": UNPROVEN,
                          "detail": "trace continues from the prior "
                                    "store with no run_continued "
                                    "declaration"})
            problems.append(
                f"trace {trace!r} continues from the prior store "
                f"with no run_continued declaration: the seam is "
                f"unproven")

    if any(s["verdict"] == BROKEN for s in seams):
        state = BROKEN
    elif any(s["verdict"] == UNPROVEN for s in seams):
        state = UNPROVEN
    elif seams:
        state = VERIFIED
    else:
        state = NONE
    return {"state": state, "seams": seams, "problems": problems}


def render_lines(report: dict) -> list[str]:
    """Verify-report lines; empty when the record declares no seams."""
    if report["state"] == NONE:
        return []
    if report["state"] == VERIFIED:
        return [f"Seams: OK -- {len(report['seams'])} run "
                f"continuation(s), every joint re-checked against "
                f"the record it continues."]
    lines = [f"Seams: {report['state']} -- the chain is intact, but "
             f"a continuation claim does not check out:"]
    lines += [f"  {p}" for p in report["problems"]]
    return lines
