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
    assert config["store"] == str(tmp_path / "agenttrace-store.jsonl")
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


def test_dashboard_main_loads_saved_anchors(at_home, tmp_path, monkeypatch):
    """Regression: the anchors default must load even when --store is
    passed explicitly (the `agenttrace dashboard` path) — it used to
    load only inside the no-store branch, leaving the pill empty."""
    from dashboard import server as dash_server

    store_path = tmp_path / "s.jsonl"
    assert setup_mod.run_setup(yes=True, store=str(store_path),
                               say=lambda *a: None) == 0
    captured = {}

    class _Dummy:
        RequestHandlerClass = type("H", (), {"fleet_root": None})

        def serve_forever(self):
            pass

    def fake_make_server(store, host, port, anchors_path=None, **kw):
        captured["store"] = store
        captured["anchors"] = anchors_path
        return _Dummy()

    monkeypatch.setattr(dash_server, "make_server", fake_make_server)
    assert dash_server.main(["--store", str(store_path)]) == 0
    assert captured["anchors"] == config_mod.default_anchors()


def test_config_roundtrip(at_home):
    config_mod.save_config({"store": "x.jsonl"})
    assert json.loads(config_mod.config_path().read_text(
        encoding="utf-8")) == {"store": "x.jsonl"}
    assert config_mod.default_store() == "x.jsonl"
    assert config_mod.default_anchors() is None


def test_bare_agenttrace_greets_new_user(at_home, capsys):
    assert cli_main([]) == 0
    out = capsys.readouterr().out
    assert "agenttrace setup" in out
    assert "agenttrace demo" in out
    assert "error" not in out


def test_bare_agenttrace_shows_saved_record(at_home, capsys):
    config_mod.save_config({"store": "/tmp/my-record.jsonl"})
    assert cli_main([]) == 0
    out = capsys.readouterr().out
    assert "/tmp/my-record.jsonl" in out
    assert "agenttrace verify" in out
    assert "agenttrace dashboard" in out


def test_typo_suggests_the_command(at_home, capsys):
    with pytest.raises(SystemExit):
        cli_main(["verfy"])
    assert "Did you mean `agenttrace verify`?" in capsys.readouterr().err


def test_saved_paths_are_absolute_and_work_from_anywhere(
        at_home, tmp_path, monkeypatch, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(tmp_path)
    assert setup_mod.run_setup(yes=True, say=lambda *a: None) == 0
    assert Path(config_mod.default_store()).is_absolute()
    assert Path(config_mod.default_anchors()).is_absolute()
    monkeypatch.chdir(elsewhere)
    assert cli_main(["verify"]) == 0
    assert "Chain OK" in capsys.readouterr().out


def test_missing_store_is_a_plain_message_not_a_traceback(
        at_home, capsys):
    assert cli_main(["verify", "--store", "/no/such/store.jsonl"]) == 2
    err = capsys.readouterr().err
    assert "can't find /no/such/store.jsonl" in err
    assert "Traceback" not in err
