"""Cycle-4 regressions (2026-12-29): --version flag (backlog 55),
the PyPI distribution name (backlog 50), and suite isolation from
the operator's real AgentTrace home (dogfood friction, same day).
"""

import re
from pathlib import Path

import pytest

from agenttrace import __version__, config
from agenttrace.cli import main

REPO = Path(__file__).resolve().parent.parent


def test_version_flag_prints_version_and_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"agenttrace {__version__}"


def test_pyproject_distribution_name_is_agenttrace_evidence():
    text = (REPO / "pyproject.toml").read_text()
    m = re.search(r'^\[project\]\nname = "([^"]+)"', text, re.M)
    assert m and m.group(1) == "agenttrace-evidence"


def test_publish_doc_names_the_evidence_distribution():
    text = (REPO / "PUBLISH.md").read_text()
    assert "pip install agenttrace-evidence" in text
    assert "pip install agenttrace`" not in text
    assert (REPO / "PYPI_NAME_DECISION.md").exists()


def test_suite_home_is_isolated_from_operator_home():
    # conftest.py points AGENTTRACE_HOME at a scratch dir; the
    # operator's saved store/anchors must never leak into tests.
    assert "agenttrace-test-home-" in str(config.home())
    assert config.default_store() is None
    assert config.default_anchors() is None
