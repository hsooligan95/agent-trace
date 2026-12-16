"""Manifest shape mutations (Cycle 6): a fuzz finding from the
adversarial verifier battery — shape-mutated vectors.json files
(top-level array, "vectors" as a string, a non-object vector
entry) crashed run_kit()/run_interop_kit() with TypeError /
AttributeError tracebacks instead of a plain-language error.
The manifest is an input file like any other: these mutations
must surface as ValueError, which the CLI turns into a usage
error (exit 2), for BOTH kits.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agenttrace import conformance as conformance_mod
from agenttrace.cli import main as cli_main

REPO = Path(__file__).resolve().parent.parent
KITS = (REPO / "conformance", REPO / "conformance" / "interop")
RUNNERS = (conformance_mod.run_kit, conformance_mod.run_interop_kit)

MUTATIONS = (
    '["not", "an", "object"]',
    '{"vectors": "a string is not a list"}',
    '{"vectors": [42]}',
    '{"vectors": [{"id": "ok"}, null]}',
)


@pytest.mark.parametrize("kit,runner", zip(KITS, RUNNERS))
@pytest.mark.parametrize("text", MUTATIONS)
def test_shape_mutated_manifest_is_a_plain_value_error(kit, runner,
                                                       tmp_path, text):
    target = tmp_path / "kit"
    target.mkdir()
    (target / "vectors.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="vectors"):
        runner(target)


def test_cli_conformance_on_mutated_manifest_exits_2(tmp_path, capsys):
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "vectors.json").write_text('{"vectors": "nope"}',
                                      encoding="utf-8")
    assert cli_main(["conformance", "--kit", str(kit)]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err


def test_shipped_manifests_still_load():
    for kit, runner in zip(KITS, RUNNERS):
        manifest = json.loads((kit / "vectors.json").read_text(
            encoding="utf-8"))
        assert isinstance(manifest["vectors"], list)
        assert conformance_mod._load_manifest(kit) == manifest["vectors"]
