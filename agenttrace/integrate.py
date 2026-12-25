"""agenttrace integrate: wire AgentTrace into an existing project.

An interactive setup that explains itself as it goes. Nothing in the
project's code changes: the wizard creates one integration folder holding
the record (store + signed anchors), a wrapper script that runs any
command traced, and a verify script. Every question carries a plain
explanation of what the setting means and a default, so a first-time
user can accept defaults end to end and still know what they got.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from . import anchor as anchor_mod
from . import store as store_mod
from .setup import _ask, _ask_yes, _ensure_ed25519_key, ensure_key

_PKG_PARENT = str(Path(__file__).resolve().parent.parent)


def _slug(text: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in text.lower())
    return "-".join(part for part in slug.split("-") if part) or "project"


_WRAPPER = '''#!/usr/bin/env bash
# {slug}-trace.sh -- run a command as a traced, signed AgentTrace record.
#
#   {slug}-trace.sh                  run the configured command, traced
#   {slug}-trace.sh <any command>    trace that command into the same record
#
# What happens: the command runs in the project folder; everything it
# prints and its exit code are recorded in store.jsonl next to this
# script; afterwards the record's head is signed into anchors.jsonl, so
# any later edit to the record is detectable. The command's own exit
# code is preserved.
set -uo pipefail
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
PY={python}
export PYTHONPATH={pkg_parent}
if [ $# -eq 0 ]; then set -- {default_cmd}; fi
cd {project_dir} || exit 1
rc=0
"$PY" -m agenttrace.run --store "$HERE/store.jsonl" --source {source} \\
  --trace-id {trace_prefix}"$(date -u +%Y%m%dT%H%M%SZ)-$$" \\
  --capture-output --capture-stderr -- "$@" || rc=$?
{anchor_block}
exit $rc
'''

# Every value interpolated into a generated script goes through
# shlex.quote: a source name or folder path containing quotes, $ or
# backticks must stay data, never become shell code.
_ANCHOR_BLOCK = '''"$PY" -m agenttrace.cli anchor --store "$HERE/store.jsonl" \\
  --anchors "$HERE/anchors.jsonl" --environment {source} || true'''

_VERIFY = '''#!/usr/bin/env bash
# {slug}-verify.sh -- check the record: chain intact{verify_what}.
set -euo pipefail
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
export PYTHONPATH={pkg_parent}
exec {python} -m agenttrace.cli verify --store "$HERE/store.jsonl"{anchors_arg}
'''


def run_integrate(ask=input, say=print, *, yes: bool = False,
                  home: str | None = None, project_dir: str | None = None,
                  source: str | None = None,
                  run_command: str | None = None) -> int:
    if yes:
        ask = lambda prompt="": ""  # noqa: E731 — every default, no questions
    say("AgentTrace integrate — wire the audit record into an existing "
        "project.\n")
    say("Nothing in your project's code changes. By the end you will have:")
    say("  - a record file that captures every run of your project,")
    say("  - one command that runs your project traced, and")
    say("  - signed proof that nobody rewrote the record afterwards.")
    say("Six short steps. Enter accepts the default at each one.\n")

    say("Step 1 of 6 — where the integration lives.")
    say("Every integration keeps its files in one folder of its own: the")
    say("record, its signed anchors, and two small scripts. Keeping them")
    say("together (and out of your project's code) means the integration")
    say("can be removed by deleting one folder, and audited the same way.")
    home = home or _ask("Integration folder", "./agenttrace-integration", ask)
    home_path = Path(home).expanduser().resolve()
    say(f"  -> integration folder: {home_path}\n")

    say("Step 2 of 6 — the project folder.")
    say("The folder your command runs in. This matters: relative paths in")
    say("your command are read from here, and the folder is written into")
    say("the record, so any run can be reproduced exactly later.")
    explicit_project = project_dir is not None
    project_dir = project_dir or _ask("Project folder", str(Path.cwd()), ask)
    project_path = Path(project_dir).expanduser().resolve()
    while not project_path.is_dir():
        say(f"  I can't find a folder at {project_path} — check the "
            "path for a typo.")
        if yes or explicit_project:
            say("Nothing was created. Re-run with a folder that exists.")
            return 2
        project_dir = _ask("Project folder", str(Path.cwd()), ask)
        project_path = Path(project_dir).expanduser().resolve()
    say(f"  -> runs happen in: {project_path}\n")

    say("Step 3 of 6 — the source name.")
    say("Every recorded event is stamped with a source: the name of the")
    say("system that produced it. When several systems share one record,")
    say("the source is how you tell their runs apart.")
    source = source or _ask("Source name", _slug(project_path.name), ask)
    slug = _slug(source)
    say(f"  -> events will be stamped source={source!r}\n")

    say("Step 4 of 6 — the command to trace.")
    say("The command you want on the record. It runs exactly as you would")
    say("run it yourself; AgentTrace sits around it, capturing what it")
    say("prints and how it exits. Leave this empty if you would rather")
    say("trace commands one at a time later — the wrapper script handles")
    say("both.")
    explicit_command = run_command is not None
    run_command = run_command if run_command is not None else _ask(
        "Command to trace (empty = decide per run)", "", ask)
    while True:
        try:
            run_argv = shlex.split(run_command) if run_command else []
            break
        except ValueError:
            say("  That command has an unmatched quote, so I can't tell "
                "where its parts begin and end.")
            if yes or explicit_command:
                say("Nothing was created. Re-run with the quotes fixed.")
                return 2
            run_command = _ask(
                "Command to trace (empty = decide per run)", "", ask)
    say(f"  -> configured command: {run_command or '(none — per-run)'}\n")

    say("Step 5 of 6 — signing.")
    say("The record is a hash chain: edit any event and the chain breaks")
    say("at that event. Signing goes one step further — the current head")
    say("of the chain is signed into a separate anchor log, so even")
    say("rewriting the whole chain and recomputing every hash is caught:")
    say("the signature will not match. With public-key signing (Ed25519),")
    say("anyone can check the signature against your published fingerprint")
    say("— an auditor needs no secret and no account with you.")
    signing = _ask_yes("Turn on signed anchors? (recommended)", True, ask)
    ed_key = None
    if signing:
        ensure_key()
        ed_key = _ensure_ed25519_key(say)
    say("")

    say("Step 6 of 6 — anchor after every run.")
    say("If the wrapper signs the record after each run, the signed head")
    say("always covers the latest run — proof stays current on its own,")
    say("with nothing for you to remember. (You can still anchor by hand")
    say("at any time.)")
    anchor_after = signing and _ask_yes(
        "Sign the record after every run? (recommended)", True, ask)
    say("")

    home_path.mkdir(parents=True, exist_ok=True)
    store_path = home_path / "store.jsonl"
    anchors_path = home_path / "anchors.jsonl"
    store_path.touch(exist_ok=True)
    if signing:
        anchors_path.touch(exist_ok=True)
    config = {
        "version": 1,
        "source": source,
        "project_dir": str(project_path),
        "run_command": run_argv,
        "store": str(store_path),
        "anchors": str(anchors_path) if signing else None,
        "anchor_after_run": bool(anchor_after),
    }
    (home_path / "integration.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8")

    default_cmd = shlex.join(run_argv) if run_argv else "true"
    anchor_block = (_ANCHOR_BLOCK.format(source=shlex.quote(source))
                    if anchor_after else "# (anchoring after runs: off)")
    wrapper_path = home_path / f"{slug}-trace.sh"
    wrapper_path.write_text(_WRAPPER.format(
        slug=slug, python=shlex.quote(sys.executable),
        pkg_parent=shlex.quote(_PKG_PARENT),
        default_cmd=default_cmd,
        project_dir=shlex.quote(str(project_path)),
        source=shlex.quote(source),
        trace_prefix=shlex.quote(f"trace-{source}-"),
        anchor_block=anchor_block), encoding="utf-8")
    wrapper_path.chmod(0o755)
    verify_path = home_path / f"{slug}-verify.sh"
    # Signing off means no anchors exist; the verify script must not
    # demand them, or every check reports a false "history rewritten".
    verify_path.write_text(_VERIFY.format(
        slug=slug, python=shlex.quote(sys.executable),
        pkg_parent=shlex.quote(_PKG_PARENT),
        verify_what=" + head signed" if signing else "",
        anchors_arg=(' \\\n  --anchors "$HERE/anchors.jsonl"'
                     if signing else "")),
        encoding="utf-8")
    verify_path.chmod(0o755)

    say("Created:")
    say(f"  {home_path / 'integration.json'} — the configuration, in the open")
    say(f"  {store_path} — the record (starts empty)")
    if signing:
        say(f"  {anchors_path} — the signed anchors")
    say(f"  {wrapper_path} — run anything, traced")
    say(f"  {verify_path} — check the record any time")
    say("")

    if run_argv and _ask_yes(
            "Run the configured command now, traced, as the first entry "
            "in the record?", True, ask):
        say(f"\nRunning: {run_command}\n")
        proc = subprocess.run(["bash", str(wrapper_path)])
        if proc.returncode != 0:
            say(f"\nThe command exited with code {proc.returncode}. The "
                "run is still on the record — a failed run is a fact too — "
                "but check the output above before trusting the setup.")
        result = store_mod.verify(store_path)
        say(f"\nThe record now holds {result.count} events.")
        if signing:
            status = anchor_mod.verify_against_anchors(
                store_path, anchors_path)
            say(f"Chain: {'OK' if result.ok else 'BROKEN'} · "
                f"Anchor: {'OK' if status.ok else status.detail}")
            say("What you are looking at: every event was re-hashed and")
            say("checked against the next one (the chain), and the head")
            say("was checked against the signed anchor. 'OK' means the")
            say("record you have is the record that was made — and with")
            say("your key id, which you give them separately, your auditor")
            say("can check the same thing and that you signed it.")
        else:
            say(f"Chain: {'OK' if result.ok else 'BROKEN'} — every event "
                "re-hashed and checked against the next one.")
    say("\nDay to day:")
    say(f"  {wrapper_path}            — run the configured command, traced")
    say(f"  {wrapper_path} <command>  — trace any other command into "
        "the same record")
    say(f"  {verify_path}           — verify the record"
        f"{' (chain + signature)' if signing else ' (chain)'}")
    return 0
