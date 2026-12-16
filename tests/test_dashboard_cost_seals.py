"""Dashboard sealed-costs view: the state/overview payload carries
the per-customer totals a cost_seal event committed to, plus the
seal's verification status from costing.verify_seal.

A broken seal must surface as verified False -- never silently
fine -- and a record with no seal must say so explicitly, not
render as an empty hole.
"""

import http.client
import json
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agenttrace import costing, store  # noqa: E402
from dashboard.server import (build_overview, build_state,  # noqa: E402
                              make_server, sealed_costs)


def _sealed_store(tmp_path) -> Path:
    path = tmp_path / "store.jsonl"
    costing.record_cost(path, customer="acme", amount_usd="0.10")
    costing.record_cost(path, customer="acme", amount_usd="0.20")
    costing.record_cost(path, customer="globex", amount_usd="2.50")
    costing.seal_totals(path)
    return path


def _serve(store_path):
    server = make_server(store_path, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def test_sealed_store_payload_totals_and_verified(tmp_path):
    path = _sealed_store(tmp_path)
    seal_seq = store.load_events(path)[-1]["seq"]
    for payload in (build_state(path), build_overview(path)):
        sc = payload["sealed_costs"]
        assert sc["present"] is True
        assert sc["seal_seq"] == seal_seq
        assert sc["sealed_through_seq"] == seal_seq - 1
        assert sc["cost_events"] == 3
        assert sc["verified"] is True
        assert "verified" in sc["verification"]
        by_customer = {c["customer"]: c for c in sc["customers"]}
        # Totals are the seal's exact decimal strings, never floats.
        assert by_customer["acme"] == {
            "customer": "acme", "total_usd": "0.30", "events": 2}
        assert by_customer["globex"] == {
            "customer": "globex", "total_usd": "2.50", "events": 1}
        assert all(isinstance(c["total_usd"], str)
                   for c in sc["customers"])


def test_no_seal_store_payload_is_explicitly_absent(tmp_path):
    path = tmp_path / "store.jsonl"
    costing.record_cost(path, customer="acme", amount_usd="1.00")
    for payload in (build_state(path), build_overview(path)):
        sc = payload["sealed_costs"]
        assert sc["present"] is False
        assert sc["customers"] == []
        assert sc["seal_seq"] is None
        # Nothing was claimed, so nothing is marked failed either.
        assert sc["verified"] is None
        assert sc["verification"] == "no cost seal in this record"


def test_empty_store_payload_is_explicitly_absent(tmp_path):
    sc = build_state(tmp_path / "does-not-exist.jsonl")["sealed_costs"]
    assert sc["present"] is False
    assert sc["customers"] == []
    assert sc["seal_seq"] is None


def test_tampered_cost_event_surfaces_verified_false(tmp_path):
    path = _sealed_store(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    # Tamper with a cost event below the seal: change its amount in
    # the file. The seal's committed totals no longer re-derive.
    first = json.loads(lines[0])
    assert first["type"] == "cost_record"
    lines[0] = lines[0].replace('"0.10"', '"9.99"', 1)
    assert json.loads(lines[0])["payload"]["amount_usd"] == "9.99"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sc = build_state(path)["sealed_costs"]
    assert sc["present"] is True
    assert sc["verified"] is False
    assert "acme" in sc["verification"]
    # The seal's own claimed totals are still what is shown --
    # labelled unverified by the payload, not silently replaced.
    by_customer = {c["customer"]: c for c in sc["customers"]}
    assert by_customer["acme"]["total_usd"] == "0.30"


def test_sealed_costs_helper_on_event_lists(tmp_path):
    path = _sealed_store(tmp_path)
    events = store.load_events(path)
    sc = sealed_costs(events)
    assert sc["present"] is True and sc["verified"] is True
    assert sealed_costs([])["present"] is False
    assert sealed_costs(events[:3])["present"] is False


def test_endpoint_and_page_carry_sealed_costs(tmp_path):
    server, port = _serve(_sealed_store(tmp_path))
    try:
        status, body = _get(port, "/api/overview")
        assert status == 200
        sc = json.loads(body)["sealed_costs"]
        assert sc["present"] is True and sc["verified"] is True

        status, body = _get(port, "/api/state")
        assert status == 200
        assert json.loads(body)["sealed_costs"]["present"] is True

        status, body = _get(port, "/")
        assert status == 200
        for marker in (b"SEALED COSTS", b'id="sealed-costs"',
                       b"No sealed costs in this record",
                       b"SEAL UNVERIFIED"):
            assert marker in body, f"page missing {marker!r}"
    finally:
        server.shutdown()
