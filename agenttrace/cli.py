"""AgentTrace CLI: setup / integrate / demo / dashboard / ingest / verify / anchor /
witness / query / render / replay / diff. Run with no command for a
plain-language home screen.

Exit codes: 0 = success (for verify: chain intact); 1 = verification
failed (broken at the reported seq); 2 = usage or schema error --
including an unknown schema version, which fails loudly by design.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

from . import config as config_mod
from . import ingest as ingest_mod
from . import integrate as integrate_mod
from . import setup as setup_mod
from . import store as store_mod
from .query import query_events, summarize_event
from .render import render_timeline
from .replay import diff_traces, replay_steps, state_at
from .schema import SchemaError

INGESTORS = {
    "canary": ("agent-canary verdict JSON", ingest_mod.ingest_canary_verdict),
    "gate": ("agent-gate audit JSONL", ingest_mod.ingest_gate_audit),
    "blastradius": ("blast-radius audit JSONL", ingest_mod.ingest_blastradius_audit),
    "ledger": ("agent-ledger OTLP JSON", ingest_mod.ingest_ledger_otlp),
    "factoryfloor": ("factory-floor-agent trace JSONL", ingest_mod.ingest_factory_floor_trace),
    "chaos": ("agent-chaos report JSON", ingest_mod.ingest_chaos_report),
}


COMMANDS = ("setup", "integrate", "demo", "dashboard", "verify", "anchor",
            "witness", "ingest", "query", "render", "replay", "diff",
            "evidence", "bundle", "prove", "coverage", "policy",
            "approve")


class FriendlyParser(argparse.ArgumentParser):
    """argparse, but a typo'd command gets a did-you-mean instead of
    only a wall of usage text."""

    def error(self, message: str) -> None:
        if "invalid choice:" in message:
            bad = message.split("invalid choice:", 1)[1].strip()
            bad = bad.split(" ", 1)[0].strip("'\"")
            close = difflib.get_close_matches(bad, COMMANDS, n=1)
            if close:
                message += f"\nDid you mean `agenttrace {close[0]}`?"
        super().error(message)


def print_home() -> int:
    """Bare `agenttrace`: the first thing a new user types. Plain
    language, next step first -- never an argparse error."""
    store = config_mod.default_store()
    print("AgentTrace — a tamper-evident record of what your agents did.")
    print()
    if store:
        print(f"Your record: {store}")
        print()
        print("  agenttrace verify     check the record is intact")
        print("  agenttrace dashboard  see it in your browser")
        print("  agenttrace anchor     sign the latest state")
        print("  agenttrace evidence   the assessor-ready evidence pack")
        print("  agenttrace demo       the 60-second tour")
    else:
        print("New here? Two commands, no experience needed:")
        print()
        print("  agenttrace setup   set everything up (a few plain")
        print("                     questions; Enter accepts each default)")
        print("  agenttrace demo    watch a 60-second tour first —")
        print("                     record, verify, tamper caught, sign")
    print()
    print("Everything else: agenttrace --help")
    return 0


def cmd_dashboard(args) -> int:
    from dashboard.server import main as dashboard_main
    argv = ["--host", args.host, "--port", str(args.port)]
    if args.store:
        argv += ["--store", args.store]
    if args.anchors:
        argv += ["--anchors", args.anchors]
    return dashboard_main(argv)


def cmd_setup(args) -> int:
    return setup_mod.run_setup(yes=args.yes, store=args.store,
                               anchors=args.anchors,
                               environment=args.environment)


def cmd_demo(args) -> int:
    return setup_mod.run_demo(interactive=args.interactive)


def cmd_integrate(args) -> int:
    return integrate_mod.run_integrate(
        yes=args.yes, home=args.home, project_dir=args.project,
        source=args.source, run_command=args.command)


def cmd_ingest(args) -> int:
    total = 0
    attempted = False
    if getattr(args, "drop", None):
        attempted = True
        added, skipped = ingest_mod.ingest_drop_into_store(
            args.store, args.drop, trace_id=args.trace_id,
            source=args.source)
        print(f"ingested {added} events from drop file ({args.drop})"
              + (f"; {skipped} already in store, skipped" if skipped
                 else ""))
        total += added
    for kind, path in vars(args).items():
        if kind in INGESTORS and path:
            attempted = True
            events = INGESTORS[kind][1](path)
            store_mod.append_events(args.store, events)
            print(f"ingested {len(events)} events from {INGESTORS[kind][0]} ({path})")
            total += len(events)
    if not attempted:
        print("nothing to ingest: pass at least one producer artifact", file=sys.stderr)
        return 2
    result = store_mod.verify(args.store)
    print(f"store now holds {result.count} events; chain ok={result.ok}")
    return 0 if result.ok else 1


def cmd_verify(args) -> int:
    result = store_mod.verify(args.store)
    if not result.ok:
        print(f"Chain BROKEN at seq {result.broken_seq}: {result.detail} "
              f"({result.count} events in store)")
        return 1
    print(f"Chain OK — {result.count} events, every hash verified.")
    if not args.anchors:
        return 0
    # Strict mode (Red Team F1): the chain alone proves consistency,
    # not provenance -- check the signed head against the anchor log.
    # The HMAC key is optional now: Ed25519 anchors verify with the
    # public key in the record, no secret anywhere.
    from . import anchor as anchor_mod
    try:
        key = anchor_mod.key_from_env()
    except ValueError:
        key = None
    anchored = anchor_mod.verify_against_anchors(args.store, args.anchors, key)
    if anchored.ok:
        print(f"Anchor OK — {anchored.detail}")
        return 0
    if key is None and "needs the signing key" in anchored.detail:
        print(f"anchored verification unavailable: {anchored.detail}",
              file=sys.stderr)
        return 2
    print(f"Anchor FAILED — {anchored.detail}")
    return 1


def _witness_default(anchors):
    """Find the witness log that belongs to an anchor log, if one
    exists: `<anchors>.witness.jsonl`, or the sibling with 'anchors'
    swapped for 'witness' (swarm-anchors.jsonl → swarm-witness.jsonl)."""
    if not anchors:
        return None
    candidates = [str(anchors) + ".witness.jsonl",
                  str(anchors).replace("anchors", "witness")]
    for cand in candidates:
        if Path(cand).exists():
            return cand
    return None


def cmd_evidence(args) -> int:
    from . import evidence as evidence_mod
    if not args.witness:
        args.witness = _witness_default(args.anchors)
    report = evidence_mod.gather(args.store, args.anchors, args.witness)
    if getattr(args, "format", "md") == "html":
        from . import anchor as anchor_mod
        from . import witness as witness_mod
        anchors_entries = (anchor_mod.load_anchor_entries(args.anchors)
                           if args.anchors else [])
        witness_records = (witness_mod.load_witness_entries(args.witness)
                           if args.witness else [])
        pack = evidence_mod.render_html(report, anchors_entries,
                                        witness_records)
    else:
        pack = evidence_mod.render_markdown(report)
    if args.out:
        Path(args.out).write_text(pack)
        print(f"evidence pack written to {args.out}")
    else:
        print(pack, end="")
    ok = evidence_mod.verified(report)
    print(f"verdict: {'VERIFIED' if ok else 'NOT VERIFIED'} "
          f"({report['event_count']} events)", file=sys.stderr)
    return 0 if ok else 1


def cmd_prove(args) -> int:
    import json as _json
    from . import anchor as anchor_mod
    from . import merkle as merkle_mod
    if args.check:
        doc = _json.loads(Path(args.check).read_text())
        event, proof, anchor_entry = doc["event"], doc["proof"], doc["anchor"]
        leaf = store_mod.event_hash(
            {k: v for k, v in event.items() if k != "hash"})
        if leaf != event.get("hash"):
            print("Proof INVALID — the event's own hash does not "
                  "recompute (the event was altered)")
            return 1
        if not merkle_mod.verify_proof(leaf, proof):
            print("Proof INVALID — the inclusion proof does not reach "
                  "the Merkle root")
            return 1
        if proof["root"] != anchor_entry.get("merkle_root"):
            print("Proof INVALID — the proof root is not the root in "
                  "the signed anchor")
            return 1
        payload = anchor_mod._signature_payload(anchor_entry)
        if anchor_entry.get("sig_alg") == "ed25519":
            ok = anchor_mod._verify_ed25519(anchor_entry["public_key"],
                                            anchor_entry["signature"],
                                            payload)
            who = f"Ed25519 signature (key {anchor_entry.get('key_id')})"
        else:
            key = _hmac_key_or_none(anchor_mod)
            if key is None:
                print(f"Proof HOLDS cryptographically (event → Merkle "
                      f"root {proof['root'][:16]}…); the anchor is "
                      f"HMAC-signed and no signing key is available "
                      f"here, so its signature was not checked.")
                return 0
            ok = anchor_mod._sign(key, payload) == anchor_entry["signature"]
            who = "HMAC signature"
        if not ok:
            print("Proof INVALID — the anchor's own signature does not "
                  "verify")
            return 1
        print(f"Proof OK — event seq {event['seq']} is in the record "
              f"anchored at {anchor_entry['event_count']} events "
              f"({anchor_entry.get('anchored_at')}); {who} verified; "
              f"no other event was disclosed.")
        return 0
    if not args.store or not args.seq:
        print("prove needs --store and --seq (or --check FILE)",
              file=sys.stderr)
        return 2
    if not args.anchors:
        print("prove needs an anchor log (--anchors or a saved one)",
              file=sys.stderr)
        return 2
    events = store_mod.load_events(args.store)
    by_seq = {e["seq"]: e for e in events}
    if args.seq not in by_seq:
        print(f"no event with seq {args.seq} in the store", file=sys.stderr)
        return 2
    hashes = [e["hash"] for e in sorted(events, key=lambda e: e["seq"])]
    chosen = None
    for entry in anchor_mod.load_anchor_entries(args.anchors):
        if entry.get("kind") != "anchor" or "merkle_root" not in entry:
            continue
        count = entry["event_count"]
        if count < args.seq or count > len(hashes):
            continue
        if merkle_mod.root(hashes[:count]) == entry["merkle_root"]:
            chosen = entry
            break
    if chosen is None:
        print("no anchor with a Merkle root covers that event and "
              "matches the current store — anchor first "
              "(`agenttrace anchor`), or the record changed since "
              "anchoring", file=sys.stderr)
        return 1
    proof = merkle_mod.prove(hashes[:chosen["event_count"]], args.seq - 1)
    doc = {"version": 1, "event": by_seq[args.seq], "proof": proof,
           "anchor": chosen}
    text = _json.dumps(doc, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n")
        print(f"proof for seq {args.seq} written to {args.out} "
              f"(anchor: {chosen['event_count']} events, "
              f"{chosen.get('anchored_at')})")
    else:
        print(text)
    return 0


def cmd_coverage(args) -> int:
    from . import attest as attest_mod
    expected = attest_mod.load_expectations(args.expect)
    report = attest_mod.coverage_report(args.store, expected,
                                        args.window_hours)
    for src in report["expected"]:
        slot = report["present"].get(src)
        if slot and slot["events"]:
            print(f"  {src}: {slot['events']} events, last seen "
                  f"{slot['last_seen']}")
        else:
            print(f"  {src}: NO events in the window"
                  + (f" (last seen {slot['last_seen']})" if slot else
                     " (never seen)"))
    for src in report["unexpected_sources"]:
        print(f"  {src}: reporting but not on the expected list")
    if report["missing"]:
        print(f"missing: {', '.join(report['missing'])}")
    else:
        print("all expected sources reported in the window")
    if args.record:
        attest_mod.record_coverage(args.store, report)
        print("the coverage statement is now an event in the record "
              "(it will be signed at the next anchor)")
    return 1 if report["missing"] else 0


def cmd_policy(args) -> int:
    from . import attest as attest_mod
    if args.action == "snapshot":
        if not args.file:
            print("policy snapshot needs a FILE", file=sys.stderr)
            return 2
        ev = attest_mod.snapshot_policy(args.store, args.file,
                                        args.name or "")
        print(f"policy snapshot recorded: {ev['payload']['name']} "
              f"sha256 {ev['payload']['sha256'][:16]}... "
              f"({ev['payload']['bytes']} bytes) at seq {ev['seq']}")
        return 0
    if args.retention_days is None and args.legal_hold is None:
        print("policy set needs --retention-days and/or --legal-hold",
              file=sys.stderr)
        return 2
    legal = None if args.legal_hold is None else args.legal_hold == "on"
    ev = attest_mod.set_policy(args.store, args.retention_days, legal)
    print(f"policy change recorded at seq {ev['seq']}: "
          f"{ev['payload']}")
    return 0


def cmd_approve(args) -> int:
    from . import attest as attest_mod
    try:
        ev = attest_mod.record_approval(args.store, args.action_hash,
                                        args.approver, args.decision,
                                        args.note or "")
    except ValueError as e:
        print(f"cannot record approval: {e}", file=sys.stderr)
        return 2
    print(f"approval receipt recorded at seq {ev['seq']}: "
          f"{args.approver} {args.decision} action {args.action_hash[:16]}...")
    return 0


def cmd_bundle(args) -> int:
    from . import evidence as evidence_mod
    if not args.witness:
        args.witness = _witness_default(args.anchors)
    report = evidence_mod.build_bundle(args.store, args.anchors,
                                       args.witness, args.out)
    ok = evidence_mod.verified(report)
    print(f"bundle written to {args.out} "
          f"(verdict: {'VERIFIED' if ok else 'NOT VERIFIED'})")
    return 0 if ok else 1


def _hmac_key_or_none(anchor_mod):
    try:
        return anchor_mod.key_from_env()
    except ValueError:
        return None


def cmd_anchor(args) -> int:
    from . import anchor as anchor_mod
    try:
        alg = args.alg
        ed_key = None
        if alg in ("auto", "ed25519"):
            ed_key = anchor_mod.load_ed25519_key(config_mod.ed25519_key_path())
            if ed_key is None and alg == "ed25519":
                print("cannot anchor: no Ed25519 key found — run "
                      "`agenttrace setup` to create one", file=sys.stderr)
                return 2
            alg = "ed25519" if ed_key is not None else "hmac"
        key = _hmac_key_or_none(anchor_mod)
        if alg == "hmac" and key is None:
            print("cannot anchor: no signing key — run `agenttrace setup` "
                  "or set AGENTTRACE_SIGNING_KEY", file=sys.stderr)
            return 2
        entry = anchor_mod.anchor_store(
            args.store, args.anchors, key, environment=args.environment or "",
            alg=alg, ed25519_key=ed_key, tsa_url=args.tsa)
    except ValueError as exc:
        print(f"cannot anchor: {exc}", file=sys.stderr)
        return 2
    print(f"anchored {entry['event_count']} events, head {entry['head'][:16]}... "
          f"signature {entry['signature'][:16]}... ({alg}) -> {args.anchors}")
    if args.tsa:
        tsa = entry.get("tsa", {})
        if "token" in tsa:
            print(f"timestamped by {tsa['url']} at {tsa['time']} (RFC 3161)")
        else:
            print(f"timestamp unavailable: {tsa.get('error', 'unknown')} "
                  f"(the anchor itself is unaffected)")
    return 0


def cmd_witness(args) -> int:
    from . import anchor as anchor_mod
    from . import witness as witness_mod
    out = args.out or str(Path(args.anchors).with_suffix(".witness.jsonl"))
    key = _hmac_key_or_none(anchor_mod)
    try:
        if args.verify:
            ok, detail = witness_mod.verify_witness(args.anchors, out, key)
            print(f"Witness {'OK' if ok else 'FAILED'} — {detail}")
            return 0 if ok else 1
        record = witness_mod.witness_latest(args.anchors, out, key)
    except ValueError as exc:
        print(f"cannot witness: {exc}", file=sys.stderr)
        return 2
    print(f"witnessed anchor for {record['event_count']} events "
          f"(digest {record['anchor_digest'][:16]}...) -> {out}")
    print("publish that witness file somewhere public (a public repo, a "
          "web page) — that is what makes the history un-rewritable.")
    return 0


def cmd_query(args) -> int:
    events = store_mod.load_events(args.store)
    matched = query_events(events, trace_id=args.trace_id, agent=args.agent,
                           source=args.source, type=args.type, kind=args.kind)
    for e in matched:
        print(f"#{e['seq']:>3} {e['ts']} {e['source']:<12} {e['type']:<18} "
              f"agent={e['agent']} {summarize_event(e)}")
    print(f"-- {len(matched)} of {len(events)} events matched")
    return 0


def cmd_render(args) -> int:
    events = store_mod.load_events(args.store)
    if args.trace_id:
        events = query_events(events, trace_id=args.trace_id)
    result = store_mod.verify(args.store)
    page = render_timeline(events, verify_result=result)
    if args.out:
        Path(args.out).write_text(page, encoding="utf-8")
        print(f"rendered {len(events)} events -> {args.out}")
    else:
        print(page)
    return 0


def _print_state(state: dict) -> None:
    print(f"state @ seq {state['last_seq']} ({state['events']} events, "
          f"last {state['last_ts']})")
    for f in state["fleet"]:
        if f["events"]:
            print(f"  {f['source']:<20} {f['status']:<8} "
                  f"events={f['events']} last={f['last_type']}")
    for d in state["decisions"]:
        print(f"  DECISION #{d['seq']} {d['decision_point']}: {d['choice']}")
    cost = state["cost"]
    print(f"  cost so far: ${cost['total_usd']:.5f} "
          f"({cost['spans']} spans, {cost['billable_steps']} billable steps)")


def cmd_replay(args) -> int:
    events = store_mod.load_events(args.store)
    if args.step:
        for event, state in replay_steps(events, args.trace_id):
            print(f"#{event['seq']:>3} {event['source']:<12} "
                  f"{event['type']:<18} {summarize_event(event)}")
            if args.upto_seq is not None and event["seq"] >= args.upto_seq:
                break
        print("--")
    state = state_at(events, args.trace_id, upto_seq=args.upto_seq)
    if not state["events"]:
        print(f"no events for trace {args.trace_id}", file=sys.stderr)
        return 2
    _print_state(state)
    return 0


def cmd_diff(args) -> int:
    events_a = store_mod.load_events(args.store)
    events_b = store_mod.load_events(args.store_b) if args.store_b else events_a
    if not query_events(events_a, trace_id=args.trace_a):
        print(f"no events for trace {args.trace_a} in {args.store}",
              file=sys.stderr)
        return 2
    if not query_events(events_b, trace_id=args.trace_b):
        print(f"no events for trace {args.trace_b} in "
              f"{args.store_b or args.store}", file=sys.stderr)
        return 2
    result = diff_traces(events_a, args.trace_a, events_b, args.trace_b)
    print(f"{result['trace_a']}: {result['events_a']} events · "
          f"{result['trace_b']}: {result['events_b']} events")
    if result["equal"]:
        print("traces are behaviorally identical "
              "(event classes, order, decisions, cost)")
        return 0
    for d in result["divergences"]:
        print(f"DIVERGENCE [{d['kind']}] {d['detail']}")
    print(f"-- {len(result['divergences'])} divergence(s)")
    return 1


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        return print_home()
    parser = FriendlyParser(prog="agenttrace", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="ingest producer artifacts into a store")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--canary", help="agent-canary verdict JSON")
    p.add_argument("--gate", help="agent-gate audit JSONL")
    p.add_argument("--blastradius", help="blast-radius audit JSONL")
    p.add_argument("--ledger", help="agent-ledger OTLP JSON export")
    p.add_argument("--factoryfloor", help="factory-floor-agent trace JSONL")
    p.add_argument("--chaos", help="agent-chaos report JSON")
    p.add_argument("--drop", help="generic drop JSONL from any project "
                                  "(see INTEGRATION.md)")
    p.add_argument("--trace-id", help="fallback trace ID for loose drop lines")
    p.add_argument("--source", help="fallback source for loose drop lines")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("verify", help="verify a store's hash chain")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors",
                   help="anchor log to also check the signed chain head "
                        "against (strict mode; Ed25519 anchors need no "
                        "key, HMAC anchors use the saved/env signing key)")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("anchor", help="sign the store's chain head and "
                                      "append it to the anchor log")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors",
                   help="anchor log file (created if absent; default: "
                        "the path saved by `agenttrace setup`)")
    p.add_argument("--environment",
                   help="where this anchor was taken (ci / local / ...)")
    p.add_argument("--alg", choices=("auto", "hmac", "ed25519"),
                   default="auto",
                   help="signature algorithm (auto: Ed25519 when its key "
                        "exists — anyone can verify those; else HMAC)")
    p.add_argument("--tsa", nargs="?", const="https://freetsa.org/tsr",
                   default=None, metavar="URL",
                   help="also get an RFC 3161 trusted timestamp for the "
                        "signature from this TSA (default when flagged: "
                        "FreeTSA) — proves the signature existed at that "
                        "time, independent of anyone's clock")
    p.set_defaults(func=cmd_anchor)

    p = sub.add_parser("witness", help="record the latest anchor's digest "
                                       "in the public witness log (or check it)")
    p.add_argument("--anchors",
                   help="anchor log (default: the path saved by setup)")
    p.add_argument("--out", help="witness log (default: <anchors>.witness.jsonl)")
    p.add_argument("--verify", action="store_true",
                   help="check the witness log against the anchor log "
                        "instead of appending")
    p.set_defaults(func=cmd_witness)

    p = sub.add_parser("evidence", help="generate the assessor-ready "
                                        "evidence pack from a verified "
                                        "record (Markdown)")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors", help="anchor log to verify against "
                                     "(default: the path saved by setup)")
    p.add_argument("--witness", help="witness log to cross-check "
                                     "(default: found beside the anchors)")
    p.add_argument("--format", choices=("md", "html"), default="md",
                   help="md: the assessor document. html: one "
                        "self-contained file that re-verifies the "
                        "record in the reader's own browser")
    p.add_argument("--out", help="write the pack here (default: stdout)")
    p.set_defaults(func=cmd_evidence)

    p = sub.add_parser("bundle", help="zip the record + evidence pack + "
                                      "verification instructions into one "
                                      "file an assessor can keep")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors", help="anchor log (default: the path saved by setup)")
    p.add_argument("--witness", help="witness log (default: found beside the anchors)")
    p.add_argument("--out", required=True, help="bundle .zip to write")
    p.set_defaults(func=cmd_bundle)

    p = sub.add_parser("prove", help="prove ONE event is in the signed "
                                     "record — without disclosing the "
                                     "rest (Merkle inclusion proof)")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors", help="anchor log (default: the path saved by setup)")
    p.add_argument("--seq", type=int, help="the event's seq to prove")
    p.add_argument("--out", help="write the proof JSON here (default: stdout)")
    p.add_argument("--check", metavar="FILE",
                   help="verify a proof file instead of generating one "
                        "(needs nothing but the file for Ed25519 anchors)")
    p.set_defaults(func=cmd_prove)

    p = sub.add_parser("coverage", help="check which expected sources "
                                        "actually reported — and record "
                                        "the gaps in the record itself")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--expect", required=True,
                   help="file listing expected sources (JSON "
                        "{\"sources\": [...]} or one per line)")
    p.add_argument("--window-hours", type=float, default=24.0)
    p.add_argument("--record", action="store_true",
                   help="append the coverage statement to the record "
                        "as a signed-at-next-anchor event")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("policy", help="record the rules in force: a "
                                      "policy file's digest, or a "
                                      "retention / legal-hold change")
    p.add_argument("action", choices=("snapshot", "set"))
    p.add_argument("file", nargs="?", help="the policy file (snapshot)")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--name", help="label for the snapshot")
    p.add_argument("--retention-days", type=int)
    p.add_argument("--legal-hold", choices=("on", "off"))
    p.set_defaults(func=cmd_policy)

    p = sub.add_parser("approve", help="record a named human's approval "
                                       "(or denial) of one specific "
                                       "action, bound to its hash")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--action-hash", required=True,
                   help="sha256 of the canonical action description, "
                        "computed by the producer before dispatch")
    p.add_argument("--approver", required=True)
    p.add_argument("--decision", choices=("approved", "denied"),
                   required=True)
    p.add_argument("--note")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("query", help="query events in a store")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--trace-id")
    p.add_argument("--agent")
    p.add_argument("--source")
    p.add_argument("--type")
    p.add_argument("--kind")
    p.set_defaults(func=cmd_query)

    p = sub.add_parser("render", help="render the one-page tree/timeline")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--trace-id")
    p.add_argument("--out")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("replay", help="TraceReplay: step through a trace "
                                      "and reconstruct its state")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--trace-id", required=True)
    p.add_argument("--upto-seq", type=int,
                   help="reconstruct state at this seq instead of the end")
    p.add_argument("--step", action="store_true",
                   help="print each event as it is stepped through")
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("setup", help="first-run wizard: answer a few "
                                     "plain questions, everything else "
                                     "is set up for you")
    p.add_argument("--yes", action="store_true",
                   help="accept every default without asking")
    p.add_argument("--store", help="where the audit record lives")
    p.add_argument("--anchors", help="where the anchor log lives")
    p.add_argument("--environment", help="name for this machine/setup")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("integrate", help="wire AgentTrace into an "
                                         "existing project: a guided "
                                         "setup that explains every "
                                         "setting as it goes")
    p.add_argument("--yes", action="store_true",
                   help="accept every default without asking")
    p.add_argument("--home", help="integration folder to create")
    p.add_argument("--project", help="project folder commands run in")
    p.add_argument("--source", help="source name stamped on events")
    p.add_argument("--command", help="the command to trace")
    p.set_defaults(func=cmd_integrate)

    p = sub.add_parser("demo", help="a self-contained narrated tour: "
                                    "record, verify, tamper, sign")
    p.add_argument("--interactive", action="store_true",
                   help="pause for Enter between steps")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("dashboard", help="open the read-only visual "
                                         "view in your browser")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--anchors", help="anchor log (default: the path saved by `agenttrace setup`)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765,
                   help="port to serve on (default 8765)")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("diff", help="TraceReplay: diff two traces "
                                    "event-class by event-class")
    p.add_argument("--store", help="store JSONL (default: the path saved by `agenttrace setup`)")
    p.add_argument("--trace-a", required=True)
    p.add_argument("--trace-b", required=True)
    p.add_argument("--store-b",
                   help="second store file (default: same store)")
    p.set_defaults(func=cmd_diff)

    args = parser.parse_args(argv)
    # Saved settings fill in the paths the user did not pass, so the
    # everyday commands work bare after `agenttrace setup`.
    if getattr(args, "store", None) is None and hasattr(args, "store"):
        args.store = config_mod.default_store()
    if getattr(args, "command", None) in ("ingest", "verify", "anchor",
                                          "query", "render", "replay",
                                          "diff", "evidence", "bundle",
                                          "coverage", "policy",
                                          "approve") and not args.store:
        parser.error("no store given and none saved — run "
                     "`agenttrace setup` first, or pass --store")
    if getattr(args, "command", None) == "anchor" and not args.anchors:
        args.anchors = config_mod.default_anchors()
        if not args.anchors:
            parser.error("no anchor log given and none saved — run "
                         "`agenttrace setup` first, or pass --anchors")
    if getattr(args, "command", None) == "verify" and not args.anchors:
        args.anchors = config_mod.default_anchors()
    if getattr(args, "command", None) in ("evidence", "bundle") \
            and not args.anchors:
        args.anchors = config_mod.default_anchors()
    if getattr(args, "command", None) == "prove" and not args.anchors:
        args.anchors = config_mod.default_anchors()
    if getattr(args, "command", None) == "witness" and not args.anchors:
        args.anchors = config_mod.default_anchors()
        if not args.anchors:
            parser.error("no anchor log given and none saved — run "
                         "`agenttrace setup` first, or pass --anchors")
    try:
        return args.func(args)
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.", file=sys.stderr)
        return 130
    except SchemaError as exc:
        print(f"schema error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"can't find {exc.filename} — check the path, or run "
              f"`agenttrace setup` to set one up.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
