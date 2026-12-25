"""Per-decision cost records and sealed totals: money is exact
(Decimal, never float), and a seal can be re-derived from the cost
events it commits to — any drift is named."""
import copy
from decimal import Decimal

import pytest

from agenttrace import costing, store
from agenttrace.cli import main as cli_main


def _store(tmp_path):
    return tmp_path / "s.jsonl"


def test_record_returns_the_stored_event(tmp_path):
    s = _store(tmp_path)
    ev = costing.record_cost(s, customer="acme", amount_usd="1.25")
    assert ev["type"] == "cost_record"
    assert ev["seq"] == 1
    assert ev["hash"]
    assert ev["prev_hash"] == store.GENESIS
    assert ev["payload"]["customer"] == "acme"
    assert ev["payload"]["amount_usd"] == "1.25"
    assert ev["payload"]["currency"] == "USD"
    assert store.verify(s).ok


def test_optional_fields_only_when_provided(tmp_path):
    s = _store(tmp_path)
    bare = costing.record_cost(s, customer="acme", amount_usd="1")
    for key in ("decision_seq", "model", "input_tokens",
                "output_tokens", "note"):
        assert key not in bare["payload"]
    full = costing.record_cost(
        s, customer="acme", amount_usd="2", decision_seq=7,
        model="m-1", input_tokens=10, output_tokens=3, note="why")
    assert full["payload"]["decision_seq"] == 7
    assert full["payload"]["model"] == "m-1"
    assert full["payload"]["input_tokens"] == 10
    assert full["payload"]["output_tokens"] == 3
    assert full["payload"]["note"] == "why"


def test_totals_are_exact_decimal(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="0.10")
    costing.record_cost(s, customer="acme", amount_usd="0.20")
    costing.record_cost(s, customer="globex", amount_usd="2.50")
    totals = costing.customer_totals(store.load_events(s))
    # The point of Decimal: 0.10 + 0.20 is exactly "0.30", never
    # 0.30000000000000004.
    assert totals["acme"]["total_usd"] == "0.30"
    assert totals["acme"]["events"] == 2
    assert totals["globex"]["total_usd"] == "2.50"
    assert totals["globex"]["events"] == 1


def test_totals_upto_seq_cutoff(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    second = costing.record_cost(s, customer="acme", amount_usd="2.00")
    costing.record_cost(s, customer="acme", amount_usd="4.00")
    events = store.load_events(s)
    totals = costing.customer_totals(events, upto_seq=second["seq"])
    assert totals["acme"]["total_usd"] == "3.00"
    assert totals["acme"]["events"] == 2


def test_int_and_decimal_amounts_accepted(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd=5)
    costing.record_cost(s, customer="acme", amount_usd=Decimal("0.05"))
    totals = costing.customer_totals(store.load_events(s))
    assert totals["acme"]["total_usd"] == "5.05"


def test_float_amount_rejected(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="acme", amount_usd=0.1)


def test_negative_amount_rejected(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="acme", amount_usd="-1.00")
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="acme", amount_usd=Decimal("-0.01"))


def test_unparseable_amount_and_empty_customer_rejected(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="acme", amount_usd="lots")
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="", amount_usd="1.00")
    with pytest.raises(ValueError):
        costing.record_cost(s, customer="acme", amount_usd=None)


def test_decision_seq_linkage_in_totals(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00",
                        decision_seq=9)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    costing.record_cost(s, customer="acme", amount_usd="1.00",
                        decision_seq=4)
    totals = costing.customer_totals(store.load_events(s))
    assert totals["acme"]["decision_seqs"] == [4, 9]


def test_seal_then_verify_ok(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="0.10")
    last = costing.record_cost(s, customer="acme", amount_usd="0.20")
    seal = costing.seal_totals(s)
    assert seal["type"] == "cost_seal"
    assert seal["trace_id"] == "attest"
    payload = seal["payload"]
    assert payload["totals"] == {"acme": "0.30"}
    assert payload["cost_events"] == 2
    assert payload["sealed_through_seq"] == last["seq"]
    assert payload["sealed_head"] == last["hash"]
    assert payload["merkle_root"]
    ok, detail = costing.verify_seal(store.load_events(s))
    assert ok, detail
    assert store.verify(s).ok


def test_seal_of_empty_store(tmp_path):
    s = _store(tmp_path)
    seal = costing.seal_totals(s)
    payload = seal["payload"]
    assert payload["totals"] == {}
    assert payload["cost_events"] == 0
    assert payload["sealed_through_seq"] == 0
    assert payload["sealed_head"] == store.GENESIS
    assert payload["merkle_root"] is None
    ok, detail = costing.verify_seal(store.load_events(s))
    assert ok, detail


def test_verify_without_any_seal(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    ok, detail = costing.verify_seal(store.load_events(s))
    assert not ok
    assert detail == "no cost seal in this record"


def test_verify_names_total_drift_from_swapped_cost_event(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    costing.record_cost(s, customer="acme", amount_usd="2.00")
    costing.seal_totals(s)
    events = store.load_events(s)
    # Swap a cost event below the seal for one with a different
    # amount (and therefore a different hash): pure-function check,
    # no file tampering — the chain itself is not under test here.
    swapped = copy.deepcopy(events)
    swapped[0]["payload"]["amount_usd"] = "9.99"
    swapped[0]["hash"] = "f" * 64
    ok, detail = costing.verify_seal(swapped)
    assert not ok
    assert "acme" in detail


def test_verify_names_drift_from_altered_seal_totals(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    costing.seal_totals(s)
    events = copy.deepcopy(store.load_events(s))
    events[-1]["payload"]["totals"]["acme"] = "100.00"
    ok, detail = costing.verify_seal(events)
    assert not ok
    assert "acme" in detail
    assert "100.00" in detail


def test_verify_names_root_drift_from_same_amount_swap(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    costing.record_cost(s, customer="acme", amount_usd="2.00")
    costing.seal_totals(s)
    events = copy.deepcopy(store.load_events(s))
    # Same amount, different hash: totals still match, so only the
    # Merkle root (or head check) can catch it — the root must.
    events[0]["hash"] = "f" * 64
    ok, detail = costing.verify_seal(events)
    assert not ok
    assert "merkle root" in detail or "head" in detail


def test_seal_still_verifies_after_more_costs_appended(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    seal = costing.seal_totals(s)
    # More spend lands after the seal; the seal covers only its
    # sealed prefix and must still verify against it.
    costing.record_cost(s, customer="acme", amount_usd="5.00")
    costing.record_cost(s, customer="globex", amount_usd="7.00")
    events = store.load_events(s)
    ok, detail = costing.verify_seal(events, seal_seq=seal["seq"])
    assert ok, detail
    # And the unsealed tail is visible in the live totals.
    totals = costing.customer_totals(events)
    assert totals["acme"]["total_usd"] == "6.00"
    assert totals["globex"]["total_usd"] == "7.00"


def test_latest_seal_is_the_one_verified(tmp_path):
    s = _store(tmp_path)
    costing.record_cost(s, customer="acme", amount_usd="1.00")
    costing.seal_totals(s)
    costing.record_cost(s, customer="acme", amount_usd="2.00")
    costing.seal_totals(s)
    ok, detail = costing.verify_seal(store.load_events(s))
    assert ok, detail
    assert "3.00" not in detail  # summary only; totals checked inside
    events = store.load_events(s)
    assert events[-1]["payload"]["totals"] == {"acme": "3.00"}


def _raw_costs(path, *amounts):
    """Cost records written past the producer's own check."""
    from agenttrace.schema import new_event
    store.append_events(path, [new_event(
        trace_id="t", ts="2026-12-25T00:00:00Z", source="x", agent="x",
        type="cost_record", payload={"customer": "acme", "amount_usd": a,
                                     "currency": "USD"}) for a in amounts])


@pytest.mark.parametrize("bad", ["-0.01", "NaN", "Infinity", "abc", "1_0", "1e9999", 0.5,
                                 None, True])
def test_reader_refuses_an_unusable_stored_amount_by_seq(tmp_path, bad):
    path = tmp_path / "s.jsonl"
    _raw_costs(path, "1.00", bad)
    assert store.verify(path).ok  # the record itself stays readable
    with pytest.raises(costing.CostRecordError, match="seq 2") as err:
        costing.customer_totals(store.load_events(path))
    assert err.value.seq == 2


def test_negative_cost_cannot_be_sealed_or_pass_a_seal(tmp_path, capsys):
    path = tmp_path / "s.jsonl"
    _raw_costs(path, "5.00", "-4.00")
    before = path.read_bytes()
    assert cli_main(["cost", "totals", "--store", str(path)]) == 1
    assert cli_main(["cost", "seal", "--store", str(path)]) == 1
    assert "seq 2" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_packs_name_the_bad_cost_record_instead_of_crashing(tmp_path):
    from agenttrace import evidence, questionnaire
    path = tmp_path / "s.jsonl"
    _raw_costs(path, "5.00", "-4.00")
    assert "seq 2" in evidence.render_markdown(evidence.gather(path))
    q = questionnaire.build_questionnaire(path)
    sup1 = next(x for x in q["questions"] if x["id"] == "SUP-1")
    assert "seq 2" in str(sup1) and "NOT" in str(sup1).upper()


def test_totals_are_exact_past_28_digits(tmp_path):
    path = tmp_path / "s.jsonl"
    _raw_costs(path, "1" + "0" * 30, "0.01")
    totals = costing.customer_totals(store.load_events(path))
    assert totals["acme"]["total_usd"] == "1" + "0" * 30 + ".01"
