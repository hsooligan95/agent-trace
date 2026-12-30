"""Capture completeness: integrity is not completeness.

Implements ci/CAPTURE_COMPLETENESS_SPEC.md. The hash chain proves no
recorded event was altered; it cannot prove every event that
happened was recorded. Completeness is therefore attested IN the
record, by ordinary chained events a producer (or the generic
ingest path) emits at a run's boundaries:

- ``capture_run_started``  -- capture for a run/session is opening
- ``capture_run_finished`` -- capture closed; declares how many
  events the producer emitted, when it knows
- ``capture_gap``          -- capture was interrupted; declares the
  producer-local seq window and the reason ("unknown" is honest)

Verification re-derives every count from the record itself -- the
events actually present between a run's markers -- and reports one
of three states, SEPARATELY from integrity:

- COMPLETE      every attested run closed, counts match, no gaps
- INCOMPLETE    a named run is unclosed, miscounted, or gapped
- NOT ATTESTED  no completeness events in the record at all --
  a distinct state, not a failure, and never COMPLETE

Stores written before this module existed contain no completeness
events and verify exactly as before, with completeness reported
NOT ATTESTED.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import store as store_mod
from .schema import new_event

COMPLETE = "COMPLETE"
INCOMPLETE = "INCOMPLETE"
NOT_ATTESTED = "NOT ATTESTED"

TYPE_STARTED = "capture_run_started"
TYPE_FINISHED = "capture_run_finished"
TYPE_GAP = "capture_gap"
COMPLETENESS_TYPES = frozenset({TYPE_STARTED, TYPE_FINISHED, TYPE_GAP})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _payload(run_id, producer, scope="run", expected_event_count=None):
    payload = {"run_id": run_id, "producer": producer, "scope": scope}
    if expected_event_count is not None:
        payload["expected_event_count"] = expected_event_count
    return payload


def started_event(*, trace_id: str, source: str, agent: str | None = None,
                  run_id: str | None = None, producer: str | None = None,
                  scope: str = "run", expected_event_count=None,
                  instance: str | None = None, ts: str | None = None) -> dict:
    """Build a pre-store capture_run_started event for a run."""
    return new_event(
        trace_id=trace_id, ts=ts or _now(), source=source,
        agent=agent or source, type=TYPE_STARTED,
        payload=_payload(run_id or trace_id, producer or source, scope,
                         expected_event_count),
        instance=instance)


def finished_event(*, trace_id: str, source: str, agent: str | None = None,
                   run_id: str | None = None, producer: str | None = None,
                   scope: str = "run", expected_event_count=None,
                   instance: str | None = None, ts: str | None = None) -> dict:
    """Build a pre-store capture_run_finished event for a run."""
    return new_event(
        trace_id=trace_id, ts=ts or _now(), source=source,
        agent=agent or source, type=TYPE_FINISHED,
        payload=_payload(run_id or trace_id, producer or source, scope,
                         expected_event_count),
        instance=instance)


def gap_event(*, trace_id: str, source: str, agent: str | None = None,
              run_id: str | None = None, producer: str | None = None,
              last_seq_before=None, first_seq_after=None,
              reason: str = "unknown",
              instance: str | None = None, ts: str | None = None) -> dict:
    """Build a pre-store capture_gap event: capture was interrupted.

    ``last_seq_before`` / ``first_seq_after`` are the producer's own
    sequence positions within the run (store seqs are assigned by
    the store; a producer never sees them). Either may be None when
    the producer does not know it; ``reason`` defaults to the honest
    "unknown".
    """
    payload = _payload(run_id or trace_id, producer or source)
    payload.update({
        "last_seq_before": last_seq_before,
        "first_seq_after": first_seq_after,
        "reason": reason or "unknown",
    })
    return new_event(
        trace_id=trace_id, ts=ts or _now(), source=source,
        agent=agent or source, type=TYPE_GAP, payload=payload,
        instance=instance)


def _record(store_path, event: dict) -> dict:
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]


def record_run_started(store_path, **kwargs) -> dict:
    """Append a capture_run_started event; returns it as stored."""
    return _record(store_path, started_event(**kwargs))


def record_run_finished(store_path, **kwargs) -> dict:
    """Append a capture_run_finished event; returns it as stored."""
    return _record(store_path, finished_event(**kwargs))


def record_gap(store_path, **kwargs) -> dict:
    """Append a capture_gap event; returns it as stored."""
    return _record(store_path, gap_event(**kwargs))


def _run_key(event: dict) -> str:
    payload = event.get("payload") or {}
    return payload.get("run_id") or event.get("trace_id") or "?"


def _recount(events: list[dict], start: dict, finish: dict) -> int:
    """Events actually present between a segment's markers.

    Markers (any completeness event) never count. A "run"-scope
    segment counts only its own trace; a "session"-scope segment
    counts every trace between its markers.
    """
    scope = (finish.get("payload") or {}).get("scope") \
        or (start.get("payload") or {}).get("scope") or "run"
    lo, hi = start["seq"], finish["seq"]
    count = 0
    for e in events:
        if not lo < e["seq"] < hi:
            continue
        if e["type"] in COMPLETENESS_TYPES:
            continue
        if scope != "session" and e["trace_id"] != start["trace_id"]:
            continue
        count += 1
    return count


def assess_completeness(events: list[dict]) -> dict:
    """Re-derive capture completeness from stored events alone.

    Returns {"state", "runs", "attested_runs", "unattested_traces"}
    where each run entry names its state and, when INCOMPLETE, the
    exact problem (unclosed segment, orphan finish, count mismatch
    with both counts and the marker seqs, or a declared gap with its
    producer-local seq window and reason).
    """
    ordered = sorted(events, key=lambda e: e.get("seq", 0))
    markers = [e for e in ordered if e["type"] in COMPLETENESS_TYPES]
    attested_traces = {e["trace_id"] for e in markers}
    unattested = sorted({e["trace_id"] for e in ordered}
                        - attested_traces - {"attest"})
    if not markers:
        return {"state": NOT_ATTESTED, "runs": [], "attested_runs": 0,
                "unattested_traces": unattested}

    runs: dict[str, dict] = {}
    # key -> {"event": the started event, "gap": gap dict or None}
    open_segments: dict[str, dict] = {}
    for e in ordered:
        if e["type"] not in COMPLETENESS_TYPES:
            continue
        key = _run_key(e)
        run = runs.setdefault(key, {
            "run_id": key, "trace_id": e["trace_id"],
            "producer": (e.get("payload") or {}).get("producer")
            or e.get("source"),
            "state": COMPLETE, "problems": [], "segments": [],
            "gaps": [],
        })
        payload = e.get("payload") or {}
        if e["type"] == TYPE_STARTED:
            previous = open_segments.get(key)
            if previous is not None:
                if previous["gap"] is None:
                    run["problems"].append(
                        f"run restarted at seq {e['seq']} without "
                        f"closing the segment opened at seq "
                        f"{previous['event']['seq']} and no gap was "
                        f"declared for the interruption")
                else:
                    # The declared gap accounts for the previous
                    # segment's end; it is not left dangling.
                    run["segments"].append({
                        "start_seq": previous["event"]["seq"],
                        "finish_seq": None, "closed_by": "gap",
                        "expected_event_count": None,
                        "actual_event_count": None})
            open_segments[key] = {"event": e, "gap": None}
        elif e["type"] == TYPE_GAP:
            gap = {"seq": e["seq"],
                   "last_seq_before": payload.get("last_seq_before"),
                   "first_seq_after": payload.get("first_seq_after"),
                   "reason": payload.get("reason") or "unknown"}
            run["gaps"].append(gap)
            run["problems"].append(
                f"declared capture gap at seq {e['seq']} (producer "
                f"seqs {gap['last_seq_before']} -> "
                f"{gap['first_seq_after']}, reason: {gap['reason']})")
            if key in open_segments:
                open_segments[key]["gap"] = gap
        else:  # TYPE_FINISHED
            segment = open_segments.pop(key, None)
            if segment is None:
                run["problems"].append(
                    f"capture_run_finished at seq {e['seq']} has no "
                    f"matching capture_run_started: the segment is "
                    f"unbounded, so its count cannot be re-derived")
                continue
            start = segment["event"]
            actual = _recount(ordered, start, e)
            expected = payload.get("expected_event_count")
            run["segments"].append({
                "start_seq": start["seq"], "finish_seq": e["seq"],
                "expected_event_count": expected,
                "actual_event_count": actual})
            if segment["gap"] is not None:
                # A declared gap inside the segment already makes
                # the run INCOMPLETE; a count check across a known
                # hole would only restate it, so it is skipped.
                continue
            if expected is not None and expected != actual:
                run["problems"].append(
                    f"count mismatch between seqs {start['seq']} and "
                    f"{e['seq']}: producer declared "
                    f"{expected} event(s), the record holds {actual}")
    for key, segment in open_segments.items():
        if segment["gap"] is None:
            runs[key]["problems"].append(
                f"run never closed: capture_run_started at seq "
                f"{segment['event']['seq']} has no "
                f"capture_run_finished")
        else:
            runs[key]["segments"].append({
                "start_seq": segment["event"]["seq"],
                "finish_seq": None, "closed_by": "gap",
                "expected_event_count": None,
                "actual_event_count": None})
    for run in runs.values():
        if run["problems"]:
            run["state"] = INCOMPLETE
    state = INCOMPLETE if any(r["state"] == INCOMPLETE
                              for r in runs.values()) else COMPLETE
    return {"state": state, "runs": list(runs.values()),
            "attested_runs": len(runs),
            "unattested_traces": unattested}


def completeness_for_store(path: str | Path,
                           prior_path: str | Path | None = None) -> dict:
    """assess_completeness over a store file's loaded events.

    The report also carries an ``approvals`` section (backlog 59):
    hash-bound human-approval assessment over the same events, kept
    as its own key so the completeness state semantics above are
    unchanged. And a ``seams`` section (backlog 62): run-continuation
    assessment; ``prior_path``, when given, is the previous
    segment's store -- the evidence cross-store joints are checked
    against.
    """
    events = store_mod.load_events(path)
    report = assess_completeness(events)
    from . import approvals as approvals_mod
    report["approvals"] = approvals_mod.assess_approvals(events)
    from . import seams as seams_mod
    prior_events = (store_mod.load_events(prior_path)
                    if prior_path is not None else None)
    report["seams"] = seams_mod.assess_seams(events, prior_events)
    return report


def render_lines(report: dict) -> list[str]:
    """The verify report's completeness lines (state first)."""
    state = report["state"]
    if state == NOT_ATTESTED:
        return ["Completeness: NOT ATTESTED — no capture-completeness "
                "events in this record (integrity alone says nothing "
                "about events that were never captured)."]
    if state == COMPLETE:
        return [f"Completeness: COMPLETE — {report['attested_runs']} "
                f"attested run(s), all closed, counts re-derived "
                f"from the record and matching, no gaps declared."]
    lines = [f"Completeness: INCOMPLETE — "
             f"{report['attested_runs']} attested run(s); the record "
             f"is intact where present but capture has known holes:"]
    for run in report["runs"]:
        for problem in run["problems"]:
            lines.append(f"  run {run['run_id']!r}: {problem}")
    return lines
