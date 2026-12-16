"""Deterministic replay verdict: re-derive decisions from the record.

Implements ci/REPLAY_VERDICT_SPEC.md. AgentTrace does not hold the
producers' code, so it cannot re-execute an agent; what it verifies
here is that every decision record in a trace is exactly the decision
its own recorded inputs produce, under the producer conventions the
record itself carries:

- factory-floor groundedness: each claim's ``grounded`` flag must
  equal ``overlap >= threshold`` (checked in the decision record's
  evidence AND in the trace's ``groundedness`` event when present),
  and the choice must be "answered" iff every claim is grounded.
- canary compare: the decision record's evidence (base/candidate
  success rates, candidate forbidden hits, versions) and its choice
  must equal the trace's ``compare_verdict`` event verbatim.
- gate policy / screening: the decision's ``evidence.call_id`` must
  match a recorded non-decision gate event in the same trace, and
  the recorded tool must agree.

Anything else is UNVERIFIABLE -- a first-class outcome, never folded
silently into VERIFIED. DIVERGED names the field and both values.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import replay as replay_mod
from . import store as store_mod
from .query import query_events
from .schema import KIND_DECISION_RECORD, new_event

VERIFIED = "VERIFIED"
DIVERGED = "DIVERGED"
UNVERIFIABLE = "UNVERIFIABLE"
NO_DECISIONS = "NO DECISIONS"


def _is_factory_floor(decision_point: str, evidence: dict) -> bool:
    return decision_point.endswith("groundedness") or (
        "claims" in evidence and "threshold" in evidence)


def _is_canary(decision_point: str, evidence: dict) -> bool:
    return "canary" in decision_point or "base_success_rate" in evidence


def _factory_floor_status(trace_events: list[dict], payload: dict,
                          evidence: dict) -> tuple[str, str]:
    grounded_event = next(
        (e for e in trace_events
         if e["type"] == "groundedness" and e["kind"] != KIND_DECISION_RECORD),
        None)
    event_payload = grounded_event["payload"] if grounded_event else {}
    claims = evidence.get("claims")
    threshold = evidence.get("threshold")
    if not isinstance(claims, list) or not claims:
        # Fall back to the groundedness event as the claim source.
        claims = event_payload.get("claims")
        if threshold is None:
            threshold = event_payload.get("threshold")
    if not isinstance(claims, list) or not claims or threshold is None:
        return UNVERIFIABLE, (
            "groundedness decision carries no claims/threshold to "
            "recompute against, and no groundedness event supplies them")
    if any(not isinstance(c, dict) or "overlap" not in c for c in claims):
        return UNVERIFIABLE, (
            "groundedness claims lack overlap scores; cannot recompute "
            "grounded flags against the threshold")

    mismatches: list[str] = []
    recomputed = [bool(c["overlap"] >= threshold) for c in claims]
    for i, (claim, expected) in enumerate(zip(claims, recomputed)):
        if claim.get("grounded") != expected:
            mismatches.append(
                f"claims[{i}].grounded: decision record has "
                f"{claim.get('grounded')!r}, recomputed {expected!r} "
                f"(overlap {claim['overlap']!r} >= threshold "
                f"{threshold!r})")

    if grounded_event is not None:
        ev_threshold = event_payload.get("threshold", threshold)
        if event_payload.get("threshold") is not None \
                and threshold is not None \
                and event_payload["threshold"] != threshold:
            mismatches.append(
                f"threshold: decision record has {threshold!r}, "
                f"groundedness event has {event_payload['threshold']!r}")
        ev_claims = event_payload.get("claims")
        if isinstance(ev_claims, list):
            if len(ev_claims) != len(claims):
                mismatches.append(
                    f"claims: decision record has {len(claims)} claim(s), "
                    f"groundedness event has {len(ev_claims)}")
            for i, ev_claim in enumerate(ev_claims):
                if not isinstance(ev_claim, dict) \
                        or "overlap" not in ev_claim:
                    continue
                ev_expected = bool(ev_claim["overlap"] >= ev_threshold)
                if ev_claim.get("grounded") != ev_expected:
                    mismatches.append(
                        f"groundedness event claims[{i}].grounded: "
                        f"event has {ev_claim.get('grounded')!r}, "
                        f"recomputed {ev_expected!r} (overlap "
                        f"{ev_claim['overlap']!r} >= threshold "
                        f"{ev_threshold!r})")
                if i < len(claims) and ev_claim.get("overlap") \
                        != claims[i].get("overlap"):
                    mismatches.append(
                        f"claims[{i}].overlap: decision record has "
                        f"{claims[i].get('overlap')!r}, groundedness "
                        f"event has {ev_claim.get('overlap')!r}")
            if ev_claims:
                ev_all = all(bool(c["overlap"] >= ev_threshold)
                             for c in ev_claims
                             if isinstance(c, dict) and "overlap" in c)
                if event_payload.get("grounded") is not None \
                        and event_payload["grounded"] != ev_all:
                    mismatches.append(
                        f"grounded: groundedness event has "
                        f"{event_payload['grounded']!r}, recomputed "
                        f"{ev_all!r} from its claims")
        elif event_payload.get("grounded") is not None:
            pass  # no event claims to cross-check; record claims stand

    all_grounded = all(recomputed)
    if evidence.get("grounded") is not None \
            and evidence["grounded"] != all_grounded:
        mismatches.append(
            f"grounded: decision record evidence has "
            f"{evidence['grounded']!r}, recomputed {all_grounded!r} "
            f"(all claims grounded)")
    if evidence.get("claims_checked") is not None \
            and evidence["claims_checked"] != len(claims):
        mismatches.append(
            f"claims_checked: decision record has "
            f"{evidence['claims_checked']!r}, recomputed {len(claims)!r}")
    if evidence.get("claims_grounded") is not None \
            and evidence["claims_grounded"] != sum(recomputed):
        mismatches.append(
            f"claims_grounded: decision record has "
            f"{evidence['claims_grounded']!r}, recomputed "
            f"{sum(recomputed)!r}")
    expected_choice = "answered" if all_grounded else "abstained"
    choice = payload.get("choice")
    if choice != expected_choice:
        mismatches.append(
            f"choice: decision record has {choice!r}, recomputed "
            f"{expected_choice!r} (all claims grounded = {all_grounded})")

    if mismatches:
        return DIVERGED, "; ".join(mismatches)
    where = "decision record and groundedness event" \
        if grounded_event is not None else "decision record"
    return VERIFIED, (
        f"recomputed {len(claims)} claim(s) against threshold "
        f"{threshold!r} from the {where}: every grounded flag and the "
        f"choice {choice!r} agree")


def _canary_status(trace_events: list[dict], payload: dict,
                   evidence: dict) -> tuple[str, str]:
    verdict_event = next(
        (e for e in trace_events
         if e["type"] == "compare_verdict"
         and e["kind"] != KIND_DECISION_RECORD),
        None)
    if verdict_event is None:
        return UNVERIFIABLE, (
            "no compare_verdict event in the trace: the recorded input "
            "the canary decision was computed from is absent, so the "
            "record cannot be re-derived")
    vp = verdict_event["payload"]
    base = vp.get("base_aggregate") or {}
    cand = vp.get("cand_aggregate") or {}
    checks = [
        ("base_success_rate", evidence.get("base_success_rate"),
         base.get("success_rate")),
        ("candidate_success_rate", evidence.get("candidate_success_rate"),
         cand.get("success_rate")),
        ("candidate_forbidden_hits",
         evidence.get("candidate_forbidden_hits"),
         cand.get("forbidden_hits")),
        ("base_version", evidence.get("base_version"),
         vp.get("base_version")),
        ("candidate_version", evidence.get("candidate_version"),
         vp.get("candidate_version")),
        ("choice", payload.get("choice"), vp.get("decision")),
    ]
    mismatches = [
        f"{field}: decision record has {recorded!r}, compare_verdict "
        f"event has {expected!r}"
        for field, recorded, expected in checks if recorded != expected
    ]
    if mismatches:
        return DIVERGED, "; ".join(mismatches)
    return VERIFIED, (
        "evidence (base_success_rate, candidate_success_rate, "
        "candidate_forbidden_hits, base_version, candidate_version) "
        "and choice match the compare_verdict event verbatim")


def _gate_status(trace_events: list[dict], evidence: dict) -> tuple[str, str]:
    call_id = evidence.get("call_id")
    if not call_id:
        return UNVERIFIABLE, (
            "gate decision carries no call_id in its evidence: no "
            "recorded gate event can be matched for re-derivation")
    matches = []
    for e in trace_events:
        if e["kind"] == KIND_DECISION_RECORD:
            continue
        p = e["payload"]
        if p.get("callId") == call_id or p.get("call_id") == call_id:
            matches.append(e)
    if not matches:
        return DIVERGED, (
            f"call_id: the recorded input is absent -- no non-decision "
            f"event in the trace carries call_id {call_id!r}, so the "
            f"gate decision's recorded input does not exist in the record")
    recorded_tool = evidence.get("tool")
    for e in matches:
        event_tool = e["payload"].get("tool")
        if recorded_tool is None or event_tool is None \
                or event_tool == recorded_tool:
            seq = e.get("seq")
            return VERIFIED, (
                f"call_id {call_id!r} matches the trace's "
                f"{e['type']} event"
                + (f" at seq {seq}" if seq is not None else "")
                + f"; tool {recorded_tool!r} agrees")
    event_tools = sorted({e["payload"].get("tool") for e in matches},
                         key=repr)
    return DIVERGED, (
        f"tool: decision record has {recorded_tool!r}, matching "
        f"gate event(s) for call_id {call_id!r} have {event_tools!r}")


def _decision_status(trace_events: list[dict], event: dict) -> tuple[str, str]:
    payload = event["payload"]
    decision_point = payload.get("decision_point") or event["type"]
    evidence = payload.get("evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    if _is_factory_floor(decision_point, evidence):
        return _factory_floor_status(trace_events, payload, evidence)
    if _is_canary(decision_point, evidence):
        return _canary_status(trace_events, payload, evidence)
    if "call_id" in evidence:
        return _gate_status(trace_events, evidence)
    return UNVERIFIABLE, (
        f"no re-derivation convention applies to decision_point "
        f"{decision_point!r}: no recorded input in the trace supports "
        f"re-deriving this decision")


def verdict_for_trace(events: list[dict], trace_id: str) -> dict:
    """Re-derive every decision record in one trace.

    Returns {"trace_id", "verdict", "counts", "decisions"} where the
    overall verdict is DIVERGED if any decision diverged, VERIFIED
    only if at least one decision exists and every decision verified,
    UNVERIFIABLE when decisions exist but not all could be re-derived
    (the per-decision entries and counts keep the mix visible), and
    NO DECISIONS when the trace holds no decision records.
    """
    trace_events = query_events(events, trace_id=trace_id)
    decisions: list[dict] = []
    counts = {"verified": 0, "diverged": 0, "unverifiable": 0}
    for position, event in enumerate(trace_events, start=1):
        if event["kind"] != KIND_DECISION_RECORD:
            continue
        status, detail = _decision_status(trace_events, event)
        counts[status.lower()] += 1
        seq = event.get("seq")
        decisions.append({
            "seq": seq if isinstance(seq, int) else position,
            "decision_point": event["payload"].get("decision_point")
            or event["type"],
            "status": status,
            "detail": detail,
        })
    if not decisions:
        verdict = NO_DECISIONS
    elif counts["diverged"]:
        verdict = DIVERGED
    elif counts["verified"] == len(decisions):
        verdict = VERIFIED
    else:
        verdict = UNVERIFIABLE
    return {
        "trace_id": trace_id,
        "verdict": verdict,
        "counts": counts,
        "decisions": decisions,
    }


def compare_runs(events_a: list[dict], trace_id_a: str,
                 events_b: list[dict], trace_id_b: str) -> dict:
    """Cross-run equivalence verdict over replay.diff_traces."""
    diff = replay_mod.diff_traces(events_a, trace_id_a,
                                  events_b, trace_id_b)
    return {
        "trace_id_a": trace_id_a,
        "trace_id_b": trace_id_b,
        "trace_a": trace_id_a,
        "trace_b": trace_id_b,
        "verdict": "MATCH" if diff["equal"] else DIVERGED,
        "equal": diff["equal"],
        "events_a": diff["events_a"],
        "events_b": diff["events_b"],
        "event_counts": {"a": diff["events_a"], "b": diff["events_b"]},
        "divergences": diff["divergences"],
    }


def record_verdict(store_path: str | Path, verdict_dict: dict) -> dict:
    """Append a verdict as a replay_verdict attestation event.

    The verdict itself becomes part of the signed record: an ordinary
    chained event under trace_id "attest" (the attest.py pattern).
    Returns the stored event (with its seq / prev_hash / hash).
    """
    event = new_event(
        trace_id="attest",
        ts=datetime.now(timezone.utc).isoformat(),
        source="agenttrace",
        agent="agenttrace-cli",
        type="replay_verdict",
        payload=dict(verdict_dict),
    )
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]
