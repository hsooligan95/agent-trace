"""Signer authentication: a self-consistent record is not a trusted one.

The hole (Roth analysis 2026-12-24, rec #7): edit a record, rebuild
its hashes, re-sign its anchors with a NEW key, and every signature
verifies -- against the key the forger put in the file. A required
key closes it. Real record: the conformance kit's Roth copy.
"""

import json
import shutil
from pathlib import Path

import pytest

from agenttrace import anchor, evidence, siem, store, witness
from agenttrace.cli import main as cli_main

KIT = Path(__file__).resolve().parent.parent / "conformance"
TRUSTED = "ca63fca17234f85f"
HMAC_KEY = "test-signing-key-0123456789abcdef"


def forge(src: Path, out: Path, edits: int = 10) -> str:
    """The demonstrated attack. Returns the forger's key id."""
    out.mkdir(parents=True, exist_ok=True)
    rows = store.load_events(src / "store.jsonl")
    done = 0
    for row in rows:
        line = (row.get("payload") or {}).get("line")
        if done < edits and isinstance(line, str) and "No Conversion" in line:
            row["payload"]["line"] = line.replace(
                "No Conversion", "Convert $5,000,000 in 2026")
            done += 1
    assert done == edits
    prev = store.GENESIS
    for row in rows:
        row["prev_hash"] = prev
        row["hash"] = store.event_hash(
            {k: v for k, v in row.items() if k != "hash"})
        prev = row["hash"]
    (out / "store.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    from agenttrace import merkle
    key = anchor.generate_ed25519_key()
    prev_sig, entries = None, []
    for e in anchor.load_anchor_entries(src / "anchors.jsonl"):
        e = {k: v for k, v in e.items() if k != "tsa"}
        n = e["event_count"]
        e.update(head=rows[n - 1]["hash"], prev_anchor_signature=prev_sig,
                 key_id=anchor.ed25519_key_id(key),
                 public_key=anchor.ed25519_public_b64(key))
        if "merkle_root" in e:
            e["merkle_root"] = merkle.root([r["hash"] for r in rows[:n]])
        e["signature"] = prev_sig = anchor._sign_ed25519(
            key, anchor._signature_payload(e))
        entries.append(e)
    (out / "anchors.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    witness.witness_latest(out / "anchors.jsonl", out / "witness.jsonl")
    return anchor.ed25519_key_id(key)


@pytest.fixture(autouse=True)
def _no_ambient_pin(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTTRACE_REQUIRE_KEY", raising=False)
    monkeypatch.delenv("AGENTTRACE_SIGNING_KEY", raising=False)
    monkeypatch.setenv("AGENTTRACE_HOME", str(tmp_path / "home"))


@pytest.fixture()
def forged(tmp_path):
    out = tmp_path / "forged"
    return out, forge(KIT, out)


@pytest.fixture()
def genuine(tmp_path):
    out = tmp_path / "genuine"
    out.mkdir()
    for name in ("store.jsonl", "anchors.jsonl", "witness.jsonl"):
        shutil.copyfile(KIT / name, out / name)
    return out


def paths(d):
    return ["--store", str(d / "store.jsonl"),
            "--anchors", str(d / "anchors.jsonl")]


def public_b64():
    return anchor.load_anchor_entries(KIT / "anchors.jsonl")[0]["public_key"]


# --- verify ---------------------------------------------------------

def test_unpinned_forgery_passes_but_says_signer_unauthenticated(
        forged, capsys):
    out, forger = forged
    assert cli_main(["verify", *paths(out)]) == 0
    text = capsys.readouterr().out
    assert "Anchor OK" in text
    assert "Signer NOT AUTHENTICATED" in text and forger in text


def test_pinned_forgery_is_signer_mismatch(forged, capsys):
    out, forger = forged
    assert cli_main(["verify", *paths(out), "--require-key", TRUSTED]) == 4
    text = capsys.readouterr().out
    assert "Signer MISMATCH" in text
    assert forger in text and TRUSTED in text
    assert "Anchor OK" not in text and "Anchor FAILED" not in text


@pytest.mark.parametrize("form", ["id", "base64", "hex"])
def test_pinned_genuine_passes(genuine, capsys, form):
    import base64
    key = {"id": TRUSTED, "base64": public_b64(),
           "hex": base64.b64decode(public_b64()).hex()}[form]
    assert cli_main(["verify", *paths(genuine), "--require-key", key]) == 0
    text = capsys.readouterr().out
    assert "Anchor OK" in text and "Signer OK" in text
    assert "NOT AUTHENTICATED" not in text


def test_corruption_stays_distinct_from_signer_mismatch(genuine, capsys):
    log = genuine / "anchors.jsonl"
    rows = anchor.load_anchor_entries(log)
    rows[0]["environment"] = "elsewhere"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert cli_main(["verify", *paths(genuine),
                     "--require-key", TRUSTED]) == 1
    text = capsys.readouterr().out
    assert "Anchor FAILED" in text and "signature mismatch" in text
    assert "Signer MISMATCH" not in text


def test_env_var_pins(forged, monkeypatch, capsys):
    monkeypatch.setenv("AGENTTRACE_REQUIRE_KEY", TRUSTED)
    assert cli_main(["verify", *paths(forged[0])]) == 4
    assert "Signer MISMATCH" in capsys.readouterr().out


def test_flag_overrides_env(genuine, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_REQUIRE_KEY", "0" * 16)
    assert cli_main(["verify", *paths(genuine),
                     "--require-key", TRUSTED]) == 0


def test_rotation_accepts_any_listed_key_and_no_other(forged):
    out, forger = forged
    args = ["verify", *paths(out), "--require-key", TRUSTED]
    assert cli_main(args) == 4
    assert cli_main([*args, "--require-key", forger]) == 0


@pytest.mark.parametrize("bad", ["", "nope", "ca63", "z" * 16])
def test_unusable_required_key_never_passes(genuine, bad):
    assert cli_main(["verify", *paths(genuine), "--require-key", bad]) == 2


def test_required_key_without_anchors_cannot_pass(genuine, capsys):
    assert cli_main(["verify", "--store", str(genuine / "store.jsonl"),
                     "--require-key", TRUSTED]) == 2
    assert "anchor" in capsys.readouterr().err


def test_one_foreign_anchor_in_a_genuine_log_is_a_mismatch(genuine):
    anchor.anchor_store(genuine / "store.jsonl", genuine / "anchors.jsonl",
                        alg="ed25519",
                        ed25519_key=anchor.generate_ed25519_key())
    result = anchor.verify_against_anchors(
        genuine / "store.jsonl", genuine / "anchors.jsonl",
        require_key=TRUSTED)
    assert not result.ok and result.state == "signer_mismatch"


# --- every other command that reports a verified record -------------

@pytest.mark.parametrize("command", [
    ["evidence"], ["evidence", "--format", "html"],
    ["evidence", "--format", "pdf"], ["bundle"], ["questionnaire"]])
def test_pack_commands_honour_the_pin(genuine, forged, tmp_path, command,
                                      capsys):
    dest = ["--out", str(tmp_path / "out.bin")]
    pin = ["--require-key", TRUSTED]
    assert cli_main([*command, *paths(genuine), *dest, *pin]) == 0
    assert cli_main([*command, *paths(forged[0]), *dest, *pin]) == 1


def test_pack_without_anchor_log_fails_when_pinned(genuine):
    report = evidence.gather(genuine / "store.jsonl", None, None,
                             require_key=TRUSTED)
    assert not evidence.verified(report)


def test_pack_states_signer_status(genuine):
    def pack(**kw):
        return evidence.render_markdown(evidence.gather(
            genuine / "store.jsonl", genuine / "anchors.jsonl",
            genuine / "witness.jsonl", **kw))
    assert "NOT AUTHENTICATED" in pack()
    assert "NOT AUTHENTICATED" not in pack(require_key=TRUSTED)


def test_witness_verify_honours_the_pin(genuine, forged, capsys):
    def run(d):
        return cli_main(["witness", "--verify",
                         "--anchors", str(d / "anchors.jsonl"),
                         "--out", str(d / "witness.jsonl"),
                         "--require-key", TRUSTED])
    assert run(genuine) == 0
    assert run(forged[0]) == 1
    assert "signer mismatch" in capsys.readouterr().out


def test_prove_check_honours_the_pin(genuine, forged, tmp_path, capsys):
    def run(d):
        out = tmp_path / f"{d.name}.json"
        assert cli_main(["prove", *paths(d), "--seq", "42",
                         "--out", str(out)]) == 0
        return cli_main(["prove", "--check", str(out),
                         "--require-key", TRUSTED])
    assert run(genuine) == 0
    assert run(forged[0]) == 4
    assert "Signer MISMATCH" in capsys.readouterr().out


def test_prove_check_refuses_a_borrowed_key_id(forged, tmp_path, capsys):
    """key_id is a claim; only the embedded public key is evidence."""
    out = tmp_path / "proof.json"
    assert cli_main(["prove", *paths(forged[0]), "--seq", "42",
                     "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    key = anchor.generate_ed25519_key()
    doc["anchor"].update(public_key=anchor.ed25519_public_b64(key),
                         key_id=TRUSTED)
    doc["anchor"]["signature"] = anchor._sign_ed25519(
        key, anchor._signature_payload(doc["anchor"]))
    out.write_text(json.dumps(doc))
    for pin in ([], ["--require-key", TRUSTED]):
        assert cli_main(["prove", "--check", str(out), *pin]) == 1


def test_prove_check_unchecked_hmac_cannot_satisfy_a_pin(genuine, tmp_path,
                                                         monkeypatch):
    log = tmp_path / "hmac.jsonl"
    anchor.anchor_store(genuine / "store.jsonl", log, HMAC_KEY)
    out = tmp_path / "proof.json"
    assert cli_main(["prove", "--store", str(genuine / "store.jsonl"),
                     "--anchors", str(log), "--seq", "42",
                     "--out", str(out)]) == 0
    assert cli_main(["prove", "--check", str(out)]) == 0
    assert cli_main(["prove", "--check", str(out),
                     "--require-key", TRUSTED]) == 2


def test_siem_export_honours_the_pin(genuine, forged):
    def verdicts(d):
        return {e["verdict"] for e in siem.anchor_events(
            d / "store.jsonl", d / "anchors.jsonl", require_key=TRUSTED)}
    assert verdicts(genuine) == {"OK"}
    assert verdicts(forged[0]) == {"FAILED"}


# --- attacker-controlled text must not choose the verdict ------------

def test_key_id_text_cannot_fake_the_extension_state(genuine, forged):
    """gather() used to look for 'extends' in the failure detail, and
    an HMAC entry's key_id is echoed there."""
    log = genuine / "anchors.jsonl"
    rows = anchor.load_anchor_entries(log)
    fake = {**rows[-1], "version": 2, "key_id": "extends",
            "prev_anchor_signature": rows[-1]["signature"],
            "signature": "0" * 64}
    for k in ("sig_alg", "public_key"):
        fake.pop(k)
    log.write_text("".join(json.dumps(r) + "\n" for r in [*rows, fake]))
    shutil.copyfile(forged[0] / "store.jsonl", genuine / "store.jsonl")
    report = evidence.gather(genuine / "store.jsonl", log, None, HMAC_KEY,
                             require_key=TRUSTED)
    assert report["anchor_state"] == "failed"
    assert not evidence.verified(report)


def test_an_emptied_record_cannot_satisfy_a_pin(tmp_path, capsys):
    """Deleting every event AND every anchor leaves nobody to check."""
    for name in ("store.jsonl", "anchors.jsonl"):
        (tmp_path / name).write_text("")
    assert cli_main(["verify", *paths(tmp_path)]) == 0
    assert cli_main(["verify", *paths(tmp_path),
                     "--require-key", TRUSTED]) == 1
    assert "no anchor to authenticate" in capsys.readouterr().out
    report = evidence.gather(tmp_path / "store.jsonl",
                             tmp_path / "anchors.jsonl", require_key=TRUSTED)
    assert not evidence.verified(report)
