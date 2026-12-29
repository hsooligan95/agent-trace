"""agenttrace setup + agenttrace demo — the first-run experience.

`setup` is a plain-language wizard: it asks where the audit record
should live, whether to turn on signing (it creates the key for
you), writes a starter trace so there is something to look at, and
saves the answers (agenttrace/config.py) so later commands need no
flags. Every question has a sensible default — pressing Enter
through the whole wizard is a supported path, and `--yes` takes
every default without asking.

`demo` is a self-contained narrated tour in a temp directory:
build a small trace, verify it, flip one byte and watch
verification name the exact event, sign the head, verify against
the anchor. No files outside the temp dir, no network.
"""

from __future__ import annotations

import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import anchor as anchor_mod
from . import config as config_mod
from . import store as store_mod
from .schema import new_event


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ask(prompt: str, default: str, ask) -> str:
    answer = ask(f"{prompt} [{default}] ").strip()
    return answer or default


def _ask_yes(prompt: str, default: bool, ask) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = ask(f"{prompt} [{hint}] ").strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes")


def starter_events(trace_id: str, source: str = "starter") -> list[dict]:
    """One small, honest first trace: a run, a tool call, a computed
    decision, a finish — the shape every real producer emits."""
    return [
        new_event(trace_id=trace_id, ts=_now(), source=source, agent=source,
                  type="run_started",
                  payload={"command": "starter run", "note": "written by agenttrace setup"}),
        new_event(trace_id=trace_id, ts=_now(), source=source, agent=source,
                  type="tool_call",
                  payload={"tool": "get_status", "args": {}}),
        new_event(trace_id=trace_id, ts=_now(), source=source, agent=source,
                  type="decision_record", kind="decision_record",
                  payload={"decision_point": "starter.gate", "decider": source,
                           "computed": True, "choice": "allow",
                           "options": ["allow", "deny"],
                           "evidence": {"reason": "starter run is read-only"}}),
        new_event(trace_id=trace_id, ts=_now(), source=source, agent=source,
                  type="run_finished",
                  payload={"exit_code": 0, "duration_s": 0.01}),
    ]


def _ensure_ed25519_key(say):
    """Create (or load) the Ed25519 keypair and report its public
    fingerprint. Returns the private key object, or None when the
    optional 'cryptography' package is unavailable — setup then
    continues with HMAC only and says so."""
    try:
        existing = anchor_mod.load_ed25519_key(config_mod.ed25519_key_path())
        if existing is not None:
            say(f"  public-key signing: found at {config_mod.ed25519_key_path()} "
                f"(fingerprint {anchor_mod.ed25519_key_id(existing)})")
            return existing
        private = anchor_mod.generate_ed25519_key()
        anchor_mod.save_ed25519_key(private, config_mod.ed25519_key_path())
    except ValueError as exc:
        say(f"  public-key signing unavailable: {exc}")
        say("  (anchors will use the shared-secret key instead, which an "
            "outside assessor cannot check. Install it and run setup again "
            "before recording anything you plan to share)")
        return None
    say(f"  public-key signing: created at {config_mod.ed25519_key_path()}")
    say(f"  your public fingerprint: {anchor_mod.ed25519_key_id(private)} — "
        "publish this somewhere other than your records. Assessors "
        "pass it as --require-key to check that you, and not someone "
        "who re-signed the files, signed them. It is not a secret.")
    return private


def ensure_key() -> tuple[Path, bool]:
    """Return (key_path, created). Never overwrites an existing key."""
    path = config_mod.key_path()
    if path.exists():
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secrets.token_hex(32) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path, True


def run_setup(ask=input, say=print, *, yes: bool = False,
              store: str | None = None, anchors: str | None = None,
              environment: str | None = None) -> int:
    say("AgentTrace setup — a few questions, Enter accepts the default.\n")
    if yes:
        ask = lambda prompt="": ""  # noqa: E731 — every default, no questions
    store = store or _ask("Where should your audit record live?",
                          "./agenttrace-store.jsonl", ask)
    environment = environment or _ask(
        "A name for this machine/setup (goes on signed anchors)",
        "local", ask)
    signing = _ask_yes("Turn on signed anchors? (recommended — proves "
                       "the record was not rewritten later)", True, ask)
    anchors = anchors or (str(Path(store).with_suffix(".anchors.jsonl"))
                          if signing else "")
    # Save absolute paths: the everyday commands must work from any
    # folder, not only the one setup happened to run in.
    store = str(Path(store).expanduser().resolve())
    if anchors:
        anchors = str(Path(anchors).expanduser().resolve())
    config = {"store": store, "environment": environment}
    ed_key = None
    if signing:
        config["anchors"] = anchors
        key_file, created = ensure_key()
        key = key_file.read_text(encoding="utf-8").strip()
        say(f"  signing key: {'created' if created else 'found'} at {key_file} "
            f"(id {anchor_mod.key_id(key)}) — keep this file private.")
        ed_key = _ensure_ed25519_key(say)
    store_path = Path(store)
    if not store_path.exists():
        trace_id = f"trace-starter-{secrets.token_hex(4)}"
        store_mod.append_events(store_path, starter_events(trace_id))
        say(f"  created {store} with a starter trace ({trace_id}).")
    else:
        say(f"  using your existing store at {store} "
            f"({store_mod.verify(store_path).count} verified events).")
    if signing:
        key = config_mod.key_path().read_text(encoding="utf-8").strip()
        entry = anchor_mod.anchor_store(
            store_path, anchors, key, environment=environment,
            alg="ed25519" if ed_key is not None else "hmac",
            ed25519_key=ed_key)
        say(f"  signed the current head: {entry['event_count']} events "
            f"anchored in {anchors} "
            f"({'public-key' if ed_key is not None else 'shared-secret'} "
            f"signature).")
    config_mod.save_config(config)
    say(f"\nSaved your settings to {config_mod.config_path()}.")
    say("From now on these just work, no paths to remember:")
    say("  agenttrace verify     — check the record is intact")
    if signing:
        say("  agenttrace anchor     — sign the latest state of the record")
        say("  agenttrace witness    — add the anchor to the witness "
            "log you publish")
    say("  agenttrace demo       — a 60-second tour of what this does")
    say("  agenttrace dashboard  — the visual view (read-only)")
    return 0


def run_demo(say=print, *, interactive: bool = False, ask=input) -> int:
    def step(text: str) -> None:
        if interactive:
            ask(f"\n{text}  [Enter] ")
        else:
            say(f"\n== {text}")

    with tempfile.TemporaryDirectory(prefix="agenttrace-demo-") as td:
        store_path = Path(td) / "demo-store.jsonl"
        anchors_path = Path(td) / "demo-anchors.jsonl"
        step("1. An agent does some work — every step is recorded")
        store_mod.append_events(store_path, starter_events("trace-demo"))
        result = store_mod.verify(store_path)
        say(f"   recorded {result.count} events in one hash-chained store.")
        step("2. Verify: recompute every hash, end to end")
        say(f"   {'Chain OK' if result.ok else 'CHAIN BROKEN'} — "
            f"{result.count} events, every hash verified.")
        step("3. Someone edits the record — flip one fact in event 2")
        lines = store_path.read_text(encoding="utf-8").splitlines()
        target = lines[1].replace("get_status", "delete_all")
        assert target != lines[1]
        lines[1] = target
        tampered = Path(td) / "tampered.jsonl"
        tampered.write_text("\n".join(lines) + "\n", encoding="utf-8")
        bad = store_mod.verify(tampered)
        say(f"   verification fails at exactly seq {bad.broken_seq} — "
            "the edit cannot hide.")
        step("4. Sign the head, so even a re-chained forgery is caught")
        key = secrets.token_hex(32)
        entry = anchor_mod.anchor_store(store_path, anchors_path, key,
                                        environment="demo")
        say(f"   anchored {entry['event_count']} events, head "
            f"{entry['head'][:16]}…, signature recorded in a separate log.")
        checked = anchor_mod.verify_against_anchors(store_path, anchors_path, key)
        say(f"   {'Anchor OK' if checked.ok else 'ANCHOR FAILED'} — "
            f"{checked.detail}")
        step("Done")
        say("That is the whole idea: record everything, chain it, sign the "
            "head, and any later edit — however small — names itself.")
        say("Run `agenttrace setup` when you are ready to keep a real record.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_demo() if "--demo" in sys.argv else run_setup())
