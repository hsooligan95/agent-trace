"""First-run experience: the setup wizard, saved config, the demo.

The wizard must work for a non-technical user: every question has a
default, `--yes` asks nothing, the key is created (never printed),
and afterwards the everyday commands run bare — no --store flags.
"""

import json
import stat
from pathlib import Path

import pytest

from agenttrace import config as config_mod
from agenttrace import setup as setup_mod
from agenttrace import store
from agenttrace.cli import main as cli_main


@pytest.fixture()
def at_home(tmp_path, monkeypatch):
    home = tmp_path / "at-home"
    monkeypatch.setenv("AGENTTRACE_HOME", str(home))
    monkeypatch.delenv("AGENTTRACE_SIGNING_KEY", raising=False)
    return home


def test_setup_yes_takes_all_defaults(at_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert setup_mod.run_setup(yes=True) == 0
    config = config_mod.load_config()
    assert config["store"] == "./agenttrace-store.jsonl"
    assert config["environment"] == "local"
    assert config["anchors"].endswith(".anchors.jsonl")
    key_file = config_mod.key_path()
    assert key_file.exists()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    store_path = tmp_path / "agenttrace-store.jsonl"
    assert store.verify(store_path).ok
    assert store.verify(store_path).count == 4  # the starter trace


def test_setup_scripted_answers(at_home, tmp_path):
    answers = iter([
        str(tmp_path / "my-record.jsonl"),  # store path
        "kitchen-laptop",                    # environment name
        "",                                  # signing: default yes
    ])
    out = []
    rc = setup_mod.run_setup(ask=lambda prompt="": next(answers),
                             say=out.append)
    assert rc == 0
    config = config_mod.load_config()
    assert config["store"] == str(tmp_path / "my-record.jsonl")
    assert config["environment"] == "kitchen-laptop"
    # The key itself is never printed; only its id is.
    key_text = config_mod.key_path().read_text(encoding="utf-8").strip()
    assert all(key_text not in line for line in out)


def test_setup_no_signing(at_home, tmp_path):
    answers = iter([str(tmp_path / "plain.jsonl"), "local", "n"])
    assert setup_mod.run_setup(ask=lambda prompt="": next(answers),
                               say=lambda *a: None) == 0
    config = config_mod.load_config()
    assert "anchors" not in config
    assert not config_mod.key_path().exists()


def test_setup_reuses_existing_key_and_store(at_home, tmp_path):
    assert setup_mod.run_setup(yes=True, store=str(tmp_path / "s.jsonl"),
                               say=lambda *a: None) == 0
    key_before = config_mod.key_path().read_text(encoding="utf-8")
    assert setup_mod.run_setup(yes=True, store=str(tmp_path / "s.jsonl"),
                               say=lambda *a: None) == 0
    assert config_mod.key_path().read_text(encoding="utf-8") == key_before
    # Second run anchors again instead of recreating the store.
    assert store.verify(tmp_path / "s.jsonl").count == 4


def test_bare_verify_uses_saved_config(at_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli_main(["setup", "--yes"]) == 0
    assert cli_main(["verify"]) == 0  # chain + strict anchor check
    assert cli_main(["anchor"]) == 0


def test_demo_runs_clean(capsys):
    assert setup_mod.run_demo() == 0
    out = capsys.readouterr().out
    assert "Chain OK" in out
    assert "fails at exactly seq 2" in out
    assert "Anchor OK" in out


def test_config_roundtrip(at_home):
    config_mod.save_config({"store": "x.jsonl"})
    assert json.loads(config_mod.config_path().read_text(
        encoding="utf-8")) == {"store": "x.jsonl"}
    assert config_mod.default_store() == "x.jsonl"
    assert config_mod.default_anchors() is None
