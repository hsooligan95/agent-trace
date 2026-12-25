"""evidence/bundle/questionnaire must find the witness log that
`agenttrace witness` wrote by default, and never mistake the anchor log
for it. Found by a clean-install rehearsal, 2026-12-25."""

import shutil
from pathlib import Path

import pytest

from agenttrace.cli import _witness_default, main as cli_main

KIT = Path(__file__).resolve().parent.parent / "conformance"


@pytest.mark.parametrize("name", [
    "a.jsonl", "store.anchors.jsonl", "swarm-anchors.jsonl", "anchors.jsonl"])
def test_pack_finds_the_log_the_witness_command_wrote(tmp_path, name, capsys):
    folder = tmp_path / "anchors-dir"  # the word in a folder must not matter
    folder.mkdir()
    store, log = folder / "s.jsonl", folder / name
    shutil.copyfile(KIT / "store.jsonl", store)
    shutil.copyfile(KIT / "anchors.jsonl", log)
    assert _witness_default(str(log)) is None
    pack = ["evidence", "--store", str(store), "--anchors", str(log)]
    assert cli_main(pack) == 0
    assert "Witness log" not in capsys.readouterr().out
    assert cli_main(["witness", "--anchors", str(log)]) == 0
    assert cli_main(pack) == 0
    assert "Witness log: OK" in capsys.readouterr().out


def test_older_sibling_names_are_still_found(tmp_path):
    log = tmp_path / "swarm-anchors.jsonl"
    log.write_text("")
    old = tmp_path / "swarm-witness.jsonl"
    old.write_text("")
    assert _witness_default(str(log)) == str(old)
