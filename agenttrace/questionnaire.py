"""Security-questionnaire mapper: CAIQ/SIG-style answers derived
from a verified AgentTrace record.

A security review asks questions; an evidence pack makes a human
transcribe the answers by hand, as assertions. This module derives
the answers that are ABOUT the record itself directly from live
state: it verifies the chain, the anchors, and the witness log
(reusing evidence.gather, so it can never disagree with the
evidence pack), then reads the policy, attestation, erasure, and
cost events actually present, and answers each standard control
question with the evidence pointer that backs it.

The honesty rules are the feature (see ci/QUESTIONNAIRE_SPEC.md):

- An answer is emitted only when the record evidences it RIGHT NOW.
  Retention is the record's own latest policy_change value, or
  NOT EVIDENCED. Erasure is answered only when erasure_receipt
  events exist. A cost total is "sealed" only when verify_seal
  re-derives it.
- A broken chain degrades EVERY answer to NOT EVIDENCED, with the
  failing seq named — a questionnaire generated from an unverified
  record would manufacture assurance.
- Questions are labelled CAIQ/SIG-style with the closest control
  area at domain granularity. They are not the official CAIQ or
  SIG instruments, and ANSWERED means "this record evidences
  this", never "the organisation is compliant".
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import costing as costing_mod
from . import evidence as evidence_mod

ANSWERED = "ANSWERED"
NOT_EVIDENCED = "NOT EVIDENCED"
FRAMEWORK = "CAIQ/SIG-style"


def _q(id_, area, reference, question, status, answer, evidence):
    return {
        "id": id_, "area": area, "framework": FRAMEWORK,
        "reference": reference, "question": question,
        "status": status, "answer": answer, "evidence": evidence,
    }


def _seqs(events) -> str:
    return ", ".join(str(e.get("seq")) for e in events)


def _by_type(events, type_):
    return [e for e in events if e.get("type") == type_]


def _latest(events, type_):
    found = _by_type(events, type_)
    return found[-1] if found else None


def build_questionnaire(store_path, anchors_path=None,
                        witness_path=None, *, require_key=None) -> dict:
    """Derive CAIQ/SIG-style answers from a record's live state.

    Verifies first (via evidence.gather: chain, anchors, witness),
    then answers each question from the events and verification
    results actually present. See the module docstring for the
    derivation and degradation rules."""
    report = evidence_mod.gather(store_path, anchors_path, witness_path,
                                 require_key=require_key)
    q = {
        "store": str(store_path),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "chain_ok": report["chain_ok"],
        "chain_detail": report["chain_detail"],
        "broken_seq": report["broken_seq"],
        "event_count": report["event_count"],
        "signer_unmet": report["signer_unmet"],
        "questions": [],
    }
    if not report["chain_ok"]:
        # Degrade everything: no answer may be derived from a record
        # whose chain does not verify right now.
        detail = (f"the hash chain fails verification at seq "
                  f"{report['broken_seq']} ({report['chain_detail']}); "
                  f"no answer can be derived from an unverified record")
        for id_, area, ref, question in _QUESTION_DEFS:
            q["questions"].append(_q(
                id_, area, ref, question, NOT_EVIDENCED,
                f"Not evidenced — {detail}.",
                f"store.verify: BROKEN at seq {report['broken_seq']}"))
        return _finish(q)

    events = report["events"]
    questions = q["questions"]

    # --- (a) Audit logging integrity / tamper-evidence -----------
    questions.append(_q(
        "LOG-1", "Audit logging integrity / tamper-evidence",
        "CAIQ v4 LOG (Logging & Monitoring); NIST SP 800-53 AU-9",
        "Are audit logs protected against tampering, and can any "
        "alteration be detected and localised?",
        ANSWERED,
        f"Yes — the record is an append-only hash chain: all "
        f"{report['event_count']} events re-verified at generation "
        f"time, every hash and prev_hash link recomputed. Any edit, "
        f"deletion, or reordering breaks the chain at the exact "
        f"event where it happened.",
        f"store.verify: OK — {report['chain_detail']}; "
        f"seq 1–{report['event_count']}"))
    anchor = report.get("anchor")
    if report.get("anchor_state") == "verified" and anchor:
        questions.append(_q(
            "LOG-2", "Audit logging integrity / tamper-evidence",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the audit record's head independently signed so a "
            "wholesale rewrite can be detected?",
            ANSWERED,
            f"Yes — the current head is signed in the anchor log "
            f"({anchor.get('sig_alg', 'hmac')}, key fingerprint "
            f"{anchor.get('key_id')}), anchored "
            f"{anchor.get('anchored_at')} covering all "
            f"{anchor.get('event_count')} events. Anchor "
            f"verification passed at generation time.",
            f"anchor event_count={anchor.get('event_count')}, head "
            f"{str(anchor.get('head'))[:16]}…, key_id "
            f"{anchor.get('key_id')}; verify_against_anchors: "
            f"{report['anchor_detail']}; signer "
            f"{report['signer_status']}"))
    elif report.get("anchor_state") == "extension" and anchor:
        questions.append(_q(
            "LOG-2", "Audit logging integrity / tamper-evidence",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the audit record's head independently signed so a "
            "wholesale rewrite can be detected?",
            ANSWERED,
            f"Partially, and stated exactly: the signed anchor "
            f"covers the record through event "
            f"{anchor.get('event_count')} of "
            f"{report['event_count']} (key fingerprint "
            f"{anchor.get('key_id')}, anchored "
            f"{anchor.get('anchored_at')}); the newer tail is "
            f"hash-chained but not yet signed.",
            f"anchor event_count={anchor.get('event_count')}, head "
            f"{str(anchor.get('head'))[:16]}…; "
            f"verify_against_anchors: {report['anchor_detail']}; "
            f"signer {report['signer_status']}"))
    else:
        detail = (report.get("anchor_detail") or
                  "no anchor log was supplied")
        questions.append(_q(
            "LOG-2", "Audit logging integrity / tamper-evidence",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the audit record's head independently signed so a "
            "wholesale rewrite can be detected?",
            NOT_EVIDENCED,
            f"Not evidenced — anchor verification did not produce "
            f"a verified signed head for this record ({detail}).",
            "verify_against_anchors: no verified anchor"))

    # --- (b) Log retention ---------------------------------------
    policies = [e for e in _by_type(events, "policy_change")
                if (e.get("payload") or {}).get("retention_days")
                is not None]
    if policies:
        latest = policies[-1]
        days = (latest.get("payload") or {})["retention_days"]
        questions.append(_q(
            "LOG-3", "Log retention",
            "CAIQ v4 LOG / IVS; NIST SP 800-53 AU-11; EU AI Act Art. 19",
            "What is the retention period for audit logs, and where "
            "is it recorded?",
            ANSWERED,
            f"{days} days, set by the record's own latest "
            f"policy_change event (seq {latest.get('seq')}) — the "
            f"policy is itself a chained, tamper-evident event, not "
            f"a mutable setting. Enforcement in the operator's "
            f"archive remains the operator's duty.",
            f"policy_change at seq {latest.get('seq')}: "
            f"retention_days={days}"))
    else:
        questions.append(_q(
            "LOG-3", "Log retention",
            "CAIQ v4 LOG / IVS; NIST SP 800-53 AU-11; EU AI Act Art. 19",
            "What is the retention period for audit logs, and where "
            "is it recorded?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no policy_change "
            "event setting retention_days, so no retention period "
            "can be quoted from the record. (No default is "
            "invented.)",
            "policy_change events with retention_days: none"))
    holds = [e for e in _by_type(events, "policy_change")
             if (e.get("payload") or {}).get("legal_hold") is not None]
    if holds:
        latest = holds[-1]
        hold = (latest.get("payload") or {})["legal_hold"]
        questions.append(_q(
            "LOG-4", "Log retention",
            "CAIQ v4 LOG / GRC; NIST SP 800-53 AU-11",
            "Can a legal hold override scheduled log deletion?",
            ANSWERED,
            f"Yes — the latest policy_change event (seq "
            f"{latest.get('seq')}) records legal_hold="
            f"{str(hold).lower()} as a chained policy event.",
            f"policy_change at seq {latest.get('seq')}: "
            f"legal_hold={hold}"))
    else:
        questions.append(_q(
            "LOG-4", "Log retention",
            "CAIQ v4 LOG / GRC; NIST SP 800-53 AU-11",
            "Can a legal hold override scheduled log deletion?",
            NOT_EVIDENCED,
            "Not evidenced — no policy_change event in this record "
            "sets legal_hold.",
            "policy_change events with legal_hold: none"))

    # --- (c) Access control & erasure / data-subject rights ------
    receipts = _by_type(events, "erasure_receipt")
    if receipts:
        total_shredded = sum(
            int((e.get("payload") or {}).get("events_shredded", 0))
            for e in receipts)
        questions.append(_q(
            "DSP-1", "Access control & erasure / data-subject rights",
            "CAIQ v4 DSP (Data Security & Privacy); GDPR Art. 17",
            "Can personal data be erased from the audit record "
            "without destroying the record's verifiability, and is "
            "erasure itself evidenced?",
            ANSWERED,
            f"Yes — {len(receipts)} erasure_receipt event(s) in "
            f"this record evidence crypto-shredded erasure of "
            f"{total_shredded} event(s) in total: the per-subject "
            f"key was destroyed, the ciphertext stays, and the "
            f"chain still verifies (it verified at generation "
            f"time, after those erasures).",
            "erasure_receipt at seq " + _seqs(receipts) + "; " +
            "; ".join(
                f"seq {e.get('seq')}: events_shredded="
                f"{(e.get('payload') or {}).get('events_shredded')}, "
                f"key_fingerprint="
                f"{(e.get('payload') or {}).get('key_fingerprint')}"
                for e in receipts)))
    else:
        questions.append(_q(
            "DSP-1", "Access control & erasure / data-subject rights",
            "CAIQ v4 DSP (Data Security & Privacy); GDPR Art. 17",
            "Can personal data be erased from the audit record "
            "without destroying the record's verifiability, and is "
            "erasure itself evidenced?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no "
            "erasure_receipt events, so no completed erasure can "
            "be evidenced from it.",
            "erasure_receipt events: none"))
    envelopes = [e for e in events
                 if isinstance(e.get("payload"), dict)
                 and e["payload"].get("__enc")]
    if envelopes:
        questions.append(_q(
            "DSP-2", "Access control & erasure / data-subject rights",
            "CAIQ v4 DSP / CEK (Encryption & Key Management)",
            "Is subject data encrypted under per-subject keys so "
            "access and erasure can be controlled per subject?",
            ANSWERED,
            f"Yes — {len(envelopes)} event(s) in this record carry "
            f"encrypted payload envelopes (per-subject AES-256-GCM; "
            f"the store holds only a one-way subject_ref, never the "
            f"subject identifier).",
            f"encrypted envelope payloads at seq {_seqs(envelopes)}"))
    else:
        questions.append(_q(
            "DSP-2", "Access control & erasure / data-subject rights",
            "CAIQ v4 DSP / CEK (Encryption & Key Management)",
            "Is subject data encrypted under per-subject keys so "
            "access and erasure can be controlled per subject?",
            NOT_EVIDENCED,
            "Not evidenced — no event in this record carries an "
            "encrypted per-subject payload envelope.",
            "encrypted envelope payloads: none"))

    # --- (d) Change control / policy management ------------------
    snapshots = _by_type(events, "policy_snapshot")
    if snapshots:
        latest = snapshots[-1]
        p = latest.get("payload") or {}
        questions.append(_q(
            "CCC-1", "Change control / policy management",
            "CAIQ v4 CCC (Change Control & Configuration Mgmt); "
            "NIST SP 800-53 AU-2 / CM-3",
            "Are the policies / rules in force recorded so an "
            "auditor can establish which version governed an action?",
            ANSWERED,
            f"Yes — {len(snapshots)} policy_snapshot event(s) "
            f"record the policy file's digest in the chain; the "
            f"latest (seq {latest.get('seq')}) covers "
            f"'{p.get('name')}' with sha256 "
            f"{str(p.get('sha256'))[:16]}… ({p.get('bytes')} bytes).",
            f"policy_snapshot at seq {_seqs(snapshots)}; latest "
            f"sha256 {p.get('sha256')}"))
    else:
        questions.append(_q(
            "CCC-1", "Change control / policy management",
            "CAIQ v4 CCC (Change Control & Configuration Mgmt); "
            "NIST SP 800-53 AU-2 / CM-3",
            "Are the policies / rules in force recorded so an "
            "auditor can establish which version governed an action?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no "
            "policy_snapshot events.",
            "policy_snapshot events: none"))
    approvals = _by_type(events, "approval_receipt")
    if approvals:
        questions.append(_q(
            "CCC-2", "Change control / policy management",
            "CAIQ v4 CCC / IAM; SOC 2 CC7.1",
            "Are human approvals of actions recorded and bound to "
            "the exact action approved?",
            ANSWERED,
            f"Yes — {len(approvals)} approval_receipt event(s) "
            f"record a named approver, the decision, and the hash "
            f"of the exact action approved: " + "; ".join(
                f"seq {e.get('seq')}: "
                f"{(e.get('payload') or {}).get('approver')} "
                f"{(e.get('payload') or {}).get('decision')} action "
                f"{str((e.get('payload') or {}).get('action_hash'))[:16]}…"
                for e in approvals) + ".",
            f"approval_receipt at seq {_seqs(approvals)}"))
    else:
        questions.append(_q(
            "CCC-2", "Change control / policy management",
            "CAIQ v4 CCC / IAM; SOC 2 CC7.1",
            "Are human approvals of actions recorded and bound to "
            "the exact action approved?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no "
            "approval_receipt events.",
            "approval_receipt events: none"))

    # --- (e) Incident evidence & investigation support -----------
    finished = _by_type(events, "run_finished")
    failed = [e for e in finished
              if (e.get("payload") or {}).get("exit_code")
              not in (0, None)]
    if finished:
        questions.append(_q(
            "SEF-1", "Incident evidence & investigation support",
            "CAIQ v4 SEF (Security Incident Mgmt & Forensics); "
            "SOC 2 CC7.2 / CC7.3",
            "Are failures and security-relevant events recorded in "
            "a form an investigator can enumerate?",
            ANSWERED,
            f"Yes — {len(finished)} run_finished event(s) carry "
            f"exit codes in the verified record; {len(failed)} "
            f"failed (non-zero exit)"
            + (f", at seq {_seqs(failed)}" if failed else "")
            + ". Because the record is hash-chained and verified, "
              "an investigator can rely on the enumeration and "
              "localise any later tampering to one event.",
            f"run_finished at seq {_seqs(finished)}; failed at "
            f"seq {_seqs(failed) if failed else 'none'}"))
    else:
        questions.append(_q(
            "SEF-1", "Incident evidence & investigation support",
            "CAIQ v4 SEF (Security Incident Mgmt & Forensics); "
            "SOC 2 CC7.2 / CC7.3",
            "Are failures and security-relevant events recorded in "
            "a form an investigator can enumerate?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no run_finished "
            "events with exit codes to enumerate.",
            "run_finished events: none"))
    coverage = _by_type(events, "coverage_attestation")
    if coverage:
        latest = coverage[-1]
        p = latest.get("payload") or {}
        questions.append(_q(
            "SEF-2", "Incident evidence & investigation support",
            "CAIQ v4 LOG / SEF; NIST SP 800-53 AU-6",
            "Is capture completeness attested — what was NOT "
            "captured, not just what was?",
            ANSWERED,
            f"Yes — {len(coverage)} coverage_attestation event(s); "
            f"the latest (seq {latest.get('seq')}) states: "
            f"{p.get('statement', '(no statement)')}",
            f"coverage_attestation at seq {_seqs(coverage)}; "
            f"missing sources in latest: {p.get('missing')}"))
    else:
        questions.append(_q(
            "SEF-2", "Incident evidence & investigation support",
            "CAIQ v4 LOG / SEF; NIST SP 800-53 AU-6",
            "Is capture completeness attested — what was NOT "
            "captured, not just what was?",
            NOT_EVIDENCED,
            "Not evidenced — this record contains no "
            "coverage_attestation events, so completeness is "
            "bounded by what producers emitted and is not attested.",
            "coverage_attestation events: none"))

    # --- (f) Independent witnessing / timestamping ---------------
    if report.get("witness_ok") is True:
        questions.append(_q(
            "LOG-5", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the signed record witnessed in a separate log the "
            "operator cannot quietly rewrite?",
            ANSWERED,
            f"Yes — the witness log supplied with this record "
            f"verifies against the anchor log at generation time: "
            f"{report['witness_detail']}.",
            f"verify_witness: OK — {report['witness_detail']}"))
    elif report.get("witness_ok") is False:
        questions.append(_q(
            "LOG-5", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the signed record witnessed in a separate log the "
            "operator cannot quietly rewrite?",
            NOT_EVIDENCED,
            f"Not evidenced — the witness log supplied FAILED "
            f"verification: {report['witness_detail']}.",
            f"verify_witness: FAILED — {report['witness_detail']}"))
    else:
        questions.append(_q(
            "LOG-5", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; NIST SP 800-53 AU-9",
            "Is the signed record witnessed in a separate log the "
            "operator cannot quietly rewrite?",
            NOT_EVIDENCED,
            "Not evidenced — no witness log was supplied with this "
            "record, so no independent witnessing can be checked.",
            "witness log: not supplied"))
    tsa_state, tsa_detail = (None, "")
    if anchor:
        from . import tsa as tsa_mod
        tsa_state, tsa_detail = tsa_mod.verify_timestamp(anchor)
    if tsa_state in ("verified", "imprint-ok"):
        questions.append(_q(
            "LOG-6", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; RFC 3161",
            "Is the signed head trusted-timestamped by an "
            "independent authority, so it cannot have been backdated?",
            ANSWERED,
            f"Yes — the latest anchor carries an RFC 3161 "
            f"timestamp token: {tsa_detail}.",
            f"anchor event_count={anchor.get('event_count')}; "
            f"tsa.verify_timestamp: {tsa_state}"))
    else:
        questions.append(_q(
            "LOG-6", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; RFC 3161",
            "Is the signed head trusted-timestamped by an "
            "independent authority, so it cannot have been backdated?",
            NOT_EVIDENCED,
            f"Not evidenced — the latest anchor carries no "
            f"verifiable RFC 3161 timestamp ({tsa_detail or 'no anchor'}).",
            f"tsa.verify_timestamp: {tsa_state or 'no anchor'}"))
    rekor_records = []
    if witness_path and Path(witness_path).exists():
        from . import witness as witness_mod
        rekor_records = [r for r in
                         witness_mod.load_witness_entries(witness_path)
                         if r.get("kind") == "rekor"]
    if rekor_records:
        questions.append(_q(
            "LOG-7", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; Sigstore Rekor transparency log",
            "Is the signed head published to a public transparency "
            "log operated by a third party?",
            ANSWERED,
            f"Yes — {len(rekor_records)} Rekor record(s) in the "
            f"witness log publish anchor heads to Sigstore Rekor: "
            + "; ".join(
                f"uuid {r.get('rekor_uuid')}, log index "
                f"{r.get('log_index')}, {r.get('event_count')} events"
                for r in rekor_records)
            + ". (Presence in the witness log is what this record "
              "evidences; the mapper made no network call.)",
            "rekor witness records for anchor digests " +
            ", ".join(str(r.get("anchor_digest"))[:16] + "…"
                      for r in rekor_records)))
    else:
        questions.append(_q(
            "LOG-7", "Independent witnessing / timestamping",
            "CAIQ v4 LOG; Sigstore Rekor transparency log",
            "Is the signed head published to a public transparency "
            "log operated by a third party?",
            NOT_EVIDENCED,
            "Not evidenced — the witness log (if any) contains no "
            "Rekor records for this record's anchors.",
            "rekor witness records: none"))

    # --- (g) Cost / accountability records -----------------------
    costs = _by_type(events, "cost_record")
    cost_problem = ""
    try:
        totals = costing_mod.customer_totals(events)
    except costing_mod.CostRecordError as exc:
        costs, cost_problem = [], str(exc)
    if costs:
        questions.append(_q(
            "SUP-1", "Cost / accountability records",
            "CAIQ v4 SUP (Supply Chain & Transparency); "
            "SIG Core: cost accountability",
            "Are costs recorded per customer / decision in a form "
            "that can be reconciled, not just dashboarded?",
            ANSWERED,
            f"Yes — {len(costs)} first-class cost_record event(s) "
            f"in the verified chain, summed exactly (Decimal): "
            + ", ".join(f"{c} ${t['total_usd']} across "
                        f"{t['events']} event(s)"
                        for c, t in sorted(totals.items())) + ".",
            f"cost_record at seq {_seqs(costs)}"))
    else:
        questions.append(_q(
            "SUP-1", "Cost / accountability records",
            "CAIQ v4 SUP (Supply Chain & Transparency); "
            "SIG Core: cost accountability",
            "Are costs recorded per customer / decision in a form "
            "that can be reconciled, not just dashboarded?",
            NOT_EVIDENCED,
            f"Not evidenced — {cost_problem}." if cost_problem else
            "Not evidenced — this record contains no first-class "
            "cost_record events. (Cost figures producers happened "
            "to drop in payloads are assertions, not cost records.)",
            cost_problem or "cost_record events: none"))
    seal_ok, seal_detail = costing_mod.verify_seal(events)
    seals = _by_type(events, "cost_seal")
    if seal_ok and seals:
        questions.append(_q(
            "SUP-2", "Cost / accountability records",
            "CAIQ v4 SUP; NIST SP 800-53 AU-9 (applied to cost data)",
            "Are cost totals sealed into the record so a quoted "
            "total can be re-derived and checked for drift?",
            ANSWERED,
            f"Yes — the latest cost_seal (seq "
            f"{seals[-1].get('seq')}) re-verified at generation "
            f"time: {seal_detail}.",
            f"cost_seal at seq {_seqs(seals)}; "
            f"costing.verify_seal: OK"))
    else:
        questions.append(_q(
            "SUP-2", "Cost / accountability records",
            "CAIQ v4 SUP; NIST SP 800-53 AU-9 (applied to cost data)",
            "Are cost totals sealed into the record so a quoted "
            "total can be re-derived and checked for drift?",
            NOT_EVIDENCED,
            f"Not evidenced — {seal_detail}.",
            "costing.verify_seal: no verified seal"))
    return _finish(q)


# (id, area, reference, question) for the degraded path — kept in
# step with the questions built above; a test asserts the counts
# and ids match between the two paths.
_QUESTION_DEFS = [
    ("LOG-1", "Audit logging integrity / tamper-evidence",
     "CAIQ v4 LOG (Logging & Monitoring); NIST SP 800-53 AU-9",
     "Are audit logs protected against tampering, and can any "
     "alteration be detected and localised?"),
    ("LOG-2", "Audit logging integrity / tamper-evidence",
     "CAIQ v4 LOG; NIST SP 800-53 AU-9",
     "Is the audit record's head independently signed so a "
     "wholesale rewrite can be detected?"),
    ("LOG-3", "Log retention",
     "CAIQ v4 LOG / IVS; NIST SP 800-53 AU-11; EU AI Act Art. 19",
     "What is the retention period for audit logs, and where "
     "is it recorded?"),
    ("LOG-4", "Log retention",
     "CAIQ v4 LOG / GRC; NIST SP 800-53 AU-11",
     "Can a legal hold override scheduled log deletion?"),
    ("DSP-1", "Access control & erasure / data-subject rights",
     "CAIQ v4 DSP (Data Security & Privacy); GDPR Art. 17",
     "Can personal data be erased from the audit record "
     "without destroying the record's verifiability, and is "
     "erasure itself evidenced?"),
    ("DSP-2", "Access control & erasure / data-subject rights",
     "CAIQ v4 DSP / CEK (Encryption & Key Management)",
     "Is subject data encrypted under per-subject keys so "
     "access and erasure can be controlled per subject?"),
    ("CCC-1", "Change control / policy management",
     "CAIQ v4 CCC (Change Control & Configuration Mgmt); "
     "NIST SP 800-53 AU-2 / CM-3",
     "Are the policies / rules in force recorded so an "
     "auditor can establish which version governed an action?"),
    ("CCC-2", "Change control / policy management",
     "CAIQ v4 CCC / IAM; SOC 2 CC7.1",
     "Are human approvals of actions recorded and bound to "
     "the exact action approved?"),
    ("SEF-1", "Incident evidence & investigation support",
     "CAIQ v4 SEF (Security Incident Mgmt & Forensics); "
     "SOC 2 CC7.2 / CC7.3",
     "Are failures and security-relevant events recorded in "
     "a form an investigator can enumerate?"),
    ("SEF-2", "Incident evidence & investigation support",
     "CAIQ v4 LOG / SEF; NIST SP 800-53 AU-6",
     "Is capture completeness attested — what was NOT "
     "captured, not just what was?"),
    ("LOG-5", "Independent witnessing / timestamping",
     "CAIQ v4 LOG; NIST SP 800-53 AU-9",
     "Is the signed record witnessed in a separate log the "
     "operator cannot quietly rewrite?"),
    ("LOG-6", "Independent witnessing / timestamping",
     "CAIQ v4 LOG; RFC 3161",
     "Is the signed head trusted-timestamped by an "
     "independent authority, so it cannot have been backdated?"),
    ("LOG-7", "Independent witnessing / timestamping",
     "CAIQ v4 LOG; Sigstore Rekor transparency log",
     "Is the signed head published to a public transparency "
     "log operated by a third party?"),
    ("SUP-1", "Cost / accountability records",
     "CAIQ v4 SUP (Supply Chain & Transparency); "
     "SIG Core: cost accountability",
     "Are costs recorded per customer / decision in a form "
     "that can be reconciled, not just dashboarded?"),
    ("SUP-2", "Cost / accountability records",
     "CAIQ v4 SUP; NIST SP 800-53 AU-9 (applied to cost data)",
     "Are cost totals sealed into the record so a quoted "
     "total can be re-derived and checked for drift?"),
]


def _finish(q: dict) -> dict:
    answered = sum(1 for x in q["questions"] if x["status"] == ANSWERED)
    q["summary"] = {
        "total": len(q["questions"]),
        "answered": answered,
        "not_evidenced": len(q["questions"]) - answered,
    }
    return q


def render_markdown(q: dict) -> str:
    s = q["summary"]
    lines = ["# AgentTrace security questionnaire — CAIQ/SIG-style "
             "answers", ""]
    if not q["chain_ok"]:
        lines.append(f"**Verdict: NOT EVIDENCED — the record's hash "
                     f"chain fails verification at seq "
                     f"{q['broken_seq']} ({q['chain_detail']}). Every "
                     f"answer below is degraded: nothing can be "
                     f"derived from an unverified record.**")
    else:
        lines.append(f"**{s['answered']} of {s['total']} questions "
                     f"ANSWERED from this record's verified state; "
                     f"{s['not_evidenced']} NOT EVIDENCED.** "
                     f"NOT EVIDENCED is an honest answer: it names "
                     f"exactly what the record does not prove.")
    lines += [f"Generated: {q['generated_at']}",
              f"Store: `{q['store']}` · Events: {q['event_count']}",
              "",
              "These are CAIQ/SIG-style questions mapped to the "
              "closest control areas — not the official CAIQ or SIG "
              "instruments. Every answer was derived at generation "
              "time from the record's live, verified state; "
              "ANSWERED means \"this record evidences this\", never "
              "\"the organisation is compliant\".", ""]
    area = None
    for item in q["questions"]:
        if item["area"] != area:
            area = item["area"]
            lines += [f"## {area}", ""]
        lines += [f"### {item['id']} — {item['question']}", "",
                  f"- Reference: {item['reference']} "
                  f"({item['framework']})",
                  f"- Status: **{item['status']}**",
                  f"- Answer: {item['answer']}",
                  f"- Evidence: {item['evidence']}", ""]
    lines += ["## Limits", "",
              "- Verification proves the record is intact, not that "
              "it was complete: completeness is bounded by what "
              "producers emit, and is answered above only when a "
              "coverage attestation exists.",
              "- Retention and legal-hold answers state the policy "
              "recorded in the chain; honouring it in the archive is "
              "the operator's duty.",
              "- Rekor answers rest on records in the witness log; "
              "this mapper made no network calls.", ""]
    return "\n".join(lines) + "\n"
