"""Test isolation: the suite must not see the operator's real
AgentTrace home. A developer machine that has run `agenttrace setup`
(or a scratch install test) carries ~/.agenttrace/config.json whose
saved store/anchors paths would otherwise leak into every test that
exercises CLI defaults — the suite then fails on exactly the
machines the product is developed on (observed 2026-12-29: an
install-matrix scratch config made 26 tests fail). Point
AGENTTRACE_HOME at an empty per-session directory and drop any
ambient run-context token before any test module imports run.
"""

import os
import tempfile

os.environ["AGENTTRACE_HOME"] = tempfile.mkdtemp(prefix="agenttrace-test-home-")
os.environ.pop("AGENTTRACE_CONTEXT", None)
