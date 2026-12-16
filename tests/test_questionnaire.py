"""Questionnaire mapper: answers are derived from live verified
state, so a record can only answer what it actually evidences —
and a tampered record answers nothing.
"""
from agenttrace import anchor, attest, costing, questionnaire, store
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _base_store(tmp_path):
    s = tmp_path / "store.jsonl"
    evs = [
        new_event(trace_id="t-q", ts="2026-11-21T00:00:00Z",
                  source="agent-canary", agent="agent-canary",
                  type="run_started", payload={"i": 0}),
        new_event(trace_id="t-q", ts="2026-11-21T00:01:00Z",
                  source="agent-canary", agent="agent-canary",
                  type="run_finished", payload={"exit_code": 0}),
        new_event(trace_id="t-q", ts="2026-11-21T00:02:00Z",
                  source="agent-canary", agent="agent-canary",
                  type="run_finished", payload={"exit_code": 2}),
    ]
    store.append_events(s, evs)
    return s


def _by_id(q):
    return {item["id"]: item for item in q["questions"]}


def test_bare_record_answers_only_what_it_evidences(tmp_path):
    s = _base_store(tmp_path)
    q = questionnaire.build_questionnaire(s)
    by = _by_id(q)
    assert by["LOG-1"]["status"] == "ANSWERED"
    assert "3 events" in by["LOG-1"]["answer"]
    # Failed runs are enumerable from the record itself.
    assert by["SEF-1"]["status"] == "ANSWERED"
    assert "seq 3" in by["SEF-1"]["answer"]
    # Nothing else is in this record, so nothing else may be claimed.
    for qid in ("LOG-2", "LOG-3", "LOG-4", "DSP-1", "DSP-2",
                "CCC-1", "CCC-2", "SEF-2", "LOG-5", "LOG-6",
                "LOG-7", "SUP-1", "SUP-2"):
        assert by[qid]["status"] == "NOT EVIDENCED", qid
    assert q["summary"] == {"total": 15, "answered": 2,
                            "not_evidenced": 13}


def test_retention_answer_is_the_records_actual_policy(tmp_path):
    s = _base_store(tmp_path)
    attest.set_policy(s, retention_days=90)
    attest.set_policy(s, retention_days=365, legal_hold=True)
    by = _by_id(questionnaire.build_questionnaire(s))
    # The LATEST policy governs — not the first one ever set.
    assert by["LOG-3"]["status"] == "ANSWERED"
    assert by["LOG-3"]["answer"].startswith("365 days")
    assert "seq 5" in by["LOG-3"]["evidence"]
    assert by["LOG-4"]["status"] == "ANSWERED"
    assert "legal_hold=true" in by["LOG-4"]["answer"]


def test_policy_snapshot_and_approval_answers(tmp_path):
    s = _base_store(tmp_path)
    policy = tmp_path / "policy.txt"
    policy.write_text("rules v1\n")
    attest.snapshot_policy(s, policy, name="rules")
    attest.record_approval(s, action_hash="a" * 32,
                           approver="andrew", decision="approved")
    by = _by_id(questionnaire.build_questionnaire(s))
    assert by["CCC-1"]["status"] == "ANSWERED"
    assert "rules" in by["CCC-1"]["answer"]
    assert by["CCC-2"]["status"] == "ANSWERED"
    assert "andrew approved" in by["CCC-2"]["answer"]


def test_coverage_attestation_answer(tmp_path):
    s = _base_store(tmp_path)
    report = attest.coverage_report(
        s, ["agent-canary", "ghost"], window_hours=24 * 365 * 10)
    attest.record_coverage(s, report)
    by = _by_id(questionnaire.build_questionnaire(s))
    assert by["SEF-2"]["status"] == "ANSWERED"
    assert "ghost" in by["SEF-2"]["evidence"]


def test_erasure_receipt_answer(tmp_path):
    s = _base_store(tmp_path)
    store.append_events(s, [new_event(
        trace_id="attest", ts="2026-11-21T00:03:00Z",
        source="agenttrace", agent="agenttrace-cli",
        type="erasure_receipt",
        payload={"subject_ref": "b" * 64, "events_shredded": 4,
                 "key_fingerprint": "0123456789abcdef",
                 "method": "crypto-shredding"})])
    by = _by_id(questionnaire.build_questionnaire(s))
    assert by["DSP-1"]["status"] == "ANSWERED"
    assert "4 event(s)" in by["DSP-1"]["answer"]
    assert "seq 4" in by["DSP-1"]["evidence"]


def test_cost_answers_require_records_and_a_verified_seal(tmp_path):
    s = _base_store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.25")
    costing.record_cost(s, customer="acme", amount_usd="2.75")
    by = _by_id(questionnaire.build_questionnaire(s))
    assert by["SUP-1"]["status"] == "ANSWERED"
    assert "acme $4.00" in by["SUP-1"]["answer"]
    assert by["SUP-2"]["status"] == "NOT EVIDENCED"  # no seal yet
    costing.seal_totals(s)
    by = _by_id(questionnaire.build_questionnaire(s))
    assert by["SUP-2"]["status"] == "ANSWERED"


def test_anchored_and_witnessed_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    from agenttrace import witness
    s = _base_store(tmp_path)
    a = tmp_path / "anchors.jsonl"
    w = tmp_path / "witness.jsonl"
    anchor.anchor_store(s, a, KEY, environment="test")
    witness.witness_latest(a, w, KEY)
    by = _by_id(questionnaire.build_questionnaire(s, a, w))
    assert by["LOG-2"]["status"] == "ANSWERED"
    assert by["LOG-5"]["status"] == "ANSWERED"
    # No TSA token and no Rekor record were created — not evidenced.
    assert by["LOG-6"]["status"] == "NOT EVIDENCED"
    assert by["LOG-7"]["status"] == "NOT EVIDENCED"


def test_anchor_extension_is_answered_as_a_prefix(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s = _base_store(tmp_path)
    a = tmp_path / "anchors.jsonl"
    anchor.anchor_store(s, a, KEY, environment="test")
    store.append_events(s, [new_event(
        trace_id="t-q", ts="2026-11-21T00:05:00Z",
        source="agent-canary", agent="agent-canary",
        type="run_started", payload={"i": 9})])
    by = _by_id(questionnaire.build_questionnaire(s, a))
    assert by["LOG-2"]["status"] == "ANSWERED"
    assert "through event 3 of 4" in by["LOG-2"]["answer"]
    assert "not yet signed" in by["LOG-2"]["answer"]


def test_tampered_record_degrades_every_answer(tmp_path):
    s = _base_store(tmp_path)
    attest.set_policy(s, retention_days=365)
    lines = s.read_text().splitlines()
    lines[0] = lines[0].replace('"i": 0', '"i": 99')
    s.write_text("\n".join(lines) + "\n")
    q = questionnaire.build_questionnaire(s)
    assert not q["chain_ok"]
    assert q["broken_seq"] == 1
    assert q["summary"]["answered"] == 0
    assert all(item["status"] == "NOT EVIDENCED"
               for item in q["questions"])
    assert "seq 1" in _by_id(q)["LOG-1"]["evidence"]
    md = questionnaire.render_markdown(q)
    assert "NOT EVIDENCED" in md and "seq 1" in md


def test_question_set_is_stable_across_paths(tmp_path):
    s = _base_store(tmp_path)
    good_ids = [i["id"] for i in
                questionnaire.build_questionnaire(s)["questions"]]
    lines = s.read_text().splitlines()
    lines[1] = lines[1].replace('"exit_code": 0', '"exit_code": 7')
    s.write_text("\n".join(lines) + "\n")
    bad_ids = [i["id"] for i in
               questionnaire.build_questionnaire(s)["questions"]]
    assert good_ids == bad_ids
    assert len(good_ids) == 15


def test_render_markdown_shape(tmp_path):
    s = _base_store(tmp_path)
    md = questionnaire.render_markdown(
        questionnaire.build_questionnaire(s))
    assert "CAIQ/SIG-style" in md
    assert "2 of 15 questions ANSWERED" in md
    assert "not the official CAIQ or SIG" in md
    for area in ("Audit logging integrity", "Log retention",
                 "erasure", "Change control", "Incident evidence",
                 "Independent witnessing", "Cost / accountability"):
        assert area in md
