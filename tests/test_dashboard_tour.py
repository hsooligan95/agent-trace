"""Backlog 63: the guided walkthrough.

Two things are pinned here. The tour's wiring in the served page:
a GUIDE entry point, the spotlight + card elements, a step list
covering all eight views in tour order, and the hands-on task
machinery (the Explore probe that resolves this record's own
search term and actor slice through /api/explore, the waterfall
and review open checks). And the one server change the tour
needed: /api/completeness now carries the seam assessment, so the
Completeness step teaches verdicts the view actually shows --
VERIFIED on a sound joint, BROKEN on a forged one, NONE on a
record with no continuations.

The tour is read-only by construction: it navigates with the
hash routes and watches the DOM. The page test asserts the tour
script issues no write of its own (no POST/PUT/DELETE anywhere
in the tour block), and the endpoint test re-pins 405.
"""

import http.client
import json
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agenttrace import seams, store  # noqa: E402
from agenttrace.schema import new_event  # noqa: E402
from dashboard.server import build_completeness_view, make_server  # noqa: E402

INDEX = REPO / "dashboard" / "index.html"
TRACE = "run-tour-1"


def _tour_block() -> str:
    html = INDEX.read_text(encoding="utf-8")
    start = html.index("guided walkthrough (backlog 63)")
    return html[start:]


def _serve(store_path):
    server = make_server(store_path, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _request(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def _ev(type="note", source="seg-a", trace=TRACE):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id=trace, ts=now, source=source,
                     agent=source, type=type, payload={"text": type})


# ---------------------------------------------------------------------
# The tour in the served page
# ---------------------------------------------------------------------


def test_tour_wiring_present_in_page_source():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="nav-guide"' in html
    assert 'id="tour-card"' in html and 'id="tour-spot"' in html
    assert 'id="tour-list"' in html and 'id="tour-skip"' in html
    assert 'id="tour-min"' in html  # narrow-screen tuck-away
    block = _tour_block()
    for fn in ("tourStart", "tourExit", "tourShow", "tourNext",
               "tourResolveExplore", "tourTaskDone", "renderTourList"):
        assert fn in block, fn
    # keyboard: arrows move, Escape leaves
    assert '"Escape"' in block and '"ArrowRight"' in block
    # the tour drives the existing loaders' DOM, never its own writes
    for verb in ('"POST"', '"PUT"', '"DELETE"', "method:"):
        assert verb not in block, verb


def test_tour_steps_cover_all_eight_views_in_order():
    block = _tour_block()
    ids = re.findall(r'\{id: "([a-z\-]+)", view: "([A-Z\-]+)"', block)
    assert [i for i, _ in ids] == [
        "welcome", "chain", "overview", "topology", "explore-intro",
        "explore-search", "explore-facet", "waterfall", "replay",
        "integrity", "completeness", "review-intro", "review-open",
        "finish"]
    views = [v for _, v in ids]
    for v in ("OVERVIEW", "TOPOLOGY", "EXPLORE", "WATERFALL",
              "REPLAY", "INTEGRITY", "COMPLETENESS", "REVIEW"):
        assert v in views, v
    # the three gated hands-on tasks: search, facet, open-an-item
    # (waterfall bar selection is the fourth interactive step)
    tasks = re.findall(r'task: "([a-z]+)"', block)
    assert tasks == ["search", "facet", "waterfall", "review"]


def test_tour_served_over_http_and_still_read_only(tmp_path):
    path = tmp_path / "s.jsonl"
    store.append_events(path, [_ev()])
    server, port = _serve(path)
    try:
        status, body = _request(port, "GET", "/")
        assert status == 200
        page = body.decode()
        assert 'id="nav-guide"' in page and "TOUR_STEPS" in page
        status, _ = _request(port, "POST", "/api/explore",
                             body=b'{"q": "x"}')
        assert status == 405
    finally:
        server.shutdown()


# ---------------------------------------------------------------------
# Seams in the completeness payload (the tour's Completeness step)
# ---------------------------------------------------------------------


def test_completeness_payload_seams_none_without_continuations(tmp_path):
    path = tmp_path / "s.jsonl"
    store.append_events(path, [_ev(), _ev(type="second")])
    view = build_completeness_view(path)
    assert view["seams"]["state"] == "NONE"
    assert view["seams"]["seams"] == []


def test_completeness_payload_seam_verified(tmp_path):
    path = tmp_path / "s.jsonl"
    store.append_events(path, [_ev(), _ev(type="second")])
    ctx = seams.extract_context(path, TRACE)
    seams.begin_segment(path, ctx, source="seg-b", seam="queue")
    view = build_completeness_view(path)
    assert view["seams"]["state"] == "VERIFIED"
    (entry,) = view["seams"]["seams"]
    assert entry["verdict"] == "VERIFIED" and entry["seam"] == "queue"


def test_completeness_payload_seam_broken_on_forged_joint(tmp_path):
    path = tmp_path / "s.jsonl"
    store.append_events(path, [_ev(), _ev(type="second")])
    store.append_events(path, [_ev(trace="other-run", source="seg-x")])
    events = store.load_events(path)
    # the joint declares THIS run's identity but names the other
    # run's event hash — a forged joint (test_seams.py's pattern)
    forged = seams.RunContext(trace_id=TRACE,
                              last_hash=events[2]["hash"], last_seq=3,
                              store_ref="s.jsonl")
    seams.begin_segment(path, forged, source="seg-b", seam="framework")
    view = build_completeness_view(path)
    assert view["seams"]["state"] == "BROKEN"
    assert view["seams"]["seams"][0]["verdict"] == "BROKEN"
    assert view["seams"]["problems"]
