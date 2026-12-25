"""Round 2: bounded nesting, structural counts, lengths, Unicode and ordering.

All input is generated under tmp_path. Optional FUZZ2_JOURNAL records measured
subprocess outcomes for the resolution report; it is not needed to run tests.
The heavy cases calibrate first and skip explicitly on slow machines.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import zipfile

import pytest

from agenttrace import anchor, merkle, store, witness
from agenttrace.schema import new_event

REPO = Path(__file__).resolve().parents[1]
CONF = REPO / "conformance"
TKB = REPO / "tests/fixtures/tkb"
KEY = "fuzz2-test-key-0123456789abcdef"
LIMIT = 20
BIG = ("6000-digits", "9" * 6000)
INTEGERS = [BIG, ("over-int64", str(2**63 + 1)), ("negative", "-1")]


@pytest.fixture(autouse=True)
def bounded_probe():
    """Include fixture creation and direct library calls in the hard deadline."""
    def expired(_signum, _frame):
        pytest.fail("hang: probe exceeded its 29-second hard deadline")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, 29)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@pytest.fixture
def dispose_large_inputs(tmp_path):
    yield
    # pytest normally retains tmp_path for debugging; these generated giants
    # must be disposed even when a probe fails or skips on a slow machine.
    for path in tmp_path.iterdir():
        if path.is_file() and path.stat().st_size >= 1_000_000:
            path.unlink()


def journal(row):
    if path := os.environ.get("FUZZ2_JOURNAL"):
        with Path(path).open("a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(row, ensure_ascii=True) + "\n")


def run(label, command, allowed, **env):
    started = time.monotonic()
    try:
        proc = subprocess.run(
            list(map(str, command)), cwd=REPO, capture_output=True, text=True,
            timeout=LIMIT, env={**os.environ, "PYTHONPATH": str(REPO),
                               "AGENTTRACE_SIGNING_KEY": KEY, **env})
    except subprocess.TimeoutExpired:
        journal({"label": label, "hang": True, "seconds": LIMIT})
        pytest.fail(f"hang: {label} exceeded {LIMIT}s")
    seconds = time.monotonic() - started
    traceback = "Traceback" in proc.stderr or "\n    at " in proc.stderr
    journal({"label": label, "seconds": round(seconds, 4),
             "code": proc.returncode, "traceback": traceback,
             "false_verified": proc.returncode == 0 and 0 not in allowed,
             "stdout": proc.stdout[-1000:], "stderr": proc.stderr[-1000:]})
    assert not traceback, (label, proc.stderr[-1800:])
    assert proc.returncode in allowed, (label, proc.returncode,
                                        proc.stdout[-1000:], proc.stderr[-1000:])
    if proc.returncode == 2:
        assert (proc.stdout + proc.stderr).strip(), label
    return proc


def cli(label, args, allowed=(1, 2)):
    return run(label, [sys.executable, "-m", "agenttrace.cli", *args], allowed)


def ts(label, path, allowed, *args):
    if not shutil.which("node"):
        pytest.fail("Node is required for Python/TypeScript agreement probes")
    return run(label, ["node", "implementations/ts-verifier/verifier.ts",
                       path, *args], allowed)


def library(label, expression, allowed=(0, 2)):
    """Library input errors are ValueError, never an escaping RecursionError."""
    code = ("from agenttrace import store, anchor, witness, receipts, tkb\n"
            "from agenttrace.schema import parse_record, validate_event\n"
            "import json, sys\n"
            "try:\n    " + expression.replace("\n", "\n    ") + "\n"
            "except ValueError as exc:\n    print(str(exc)); sys.exit(2)\n")
    return run(label, [sys.executable, "-c", code], allowed)


def event(payload=None):
    return new_event(trace_id="fuzz2", ts="2026-12-21T00:00:00Z",
                     source="fuzz2", agent="fuzz2", type="event",
                     payload={} if payload is None else payload)


def write_store(path, payload=None):
    store.append_events(path, [event(payload)])
    return store.load_events(path)[0]


def write_rows(path, rows, *, ascii=True):
    path.write_text("".join(json.dumps(r, ensure_ascii=ascii) + "\n"
                            for r in rows), encoding="utf-8", newline="\n")


def replace_integer(doc, field, literal):
    doc = copy.deepcopy(doc)
    doc[field] = "FUZZ2_INTEGER"
    return json.dumps(doc).replace('"FUZZ2_INTEGER"', literal)


def nested(kind, depth):
    opening, closing = ('{"x":', '}') if kind == "dict" else ('[', ']')
    return opening * depth + '"end"' + closing * depth


def nested_store(path, kind, depth):
    body = {**event({"nested": "FUZZ2_NESTED"}), "seq": 1,
            "prev_hash": store.GENESIS}
    canonical = store.canonical(body).replace('"FUZZ2_NESTED"', nested(kind, depth))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    path.write_text(canonical[:-1] + ',"hash":"' + digest + '"}\n',
                    encoding="utf-8", newline="\n")


@pytest.fixture
def signed(tmp_path):
    path, log = tmp_path / "store.jsonl", tmp_path / "anchors.jsonl"
    row = write_store(path)
    entry = anchor.anchor_store(path, log, KEY, environment="fuzz2")
    keyfile = tmp_path / "key.txt"
    keyfile.write_text(KEY, encoding="utf-8")
    return path, log, row, entry, keyfile


def sign_entries(rows):
    previous = None
    signed = []
    for row in rows:
        row = copy.deepcopy(row)
        if row.get("kind") == "anchor":
            row["prev_anchor_signature"] = previous
            row["signature"] = anchor._sign(KEY, anchor._signature_payload(row))
            previous = row["signature"]
        signed.append(row)
    return signed


@pytest.mark.parametrize("kind", ["dict", "array"])
@pytest.mark.parametrize("depth", [100, 1000, 10000])
@pytest.mark.parametrize("surface", ["load", "verify-library", "verify-load-library",
                                      "verify", "ts", "anchor", "anchor-ts",
                                      "receipt", "bundle", "proof", "logsiegel",
                                      "evidence-md", "evidence-html", "evidence-pdf"])
def test_deep_nesting(tmp_path, kind, depth, surface):
    label = f"nest/{surface}/{kind}/{depth}"
    path = tmp_path / "nested.jsonl"
    nested_store(path, kind, depth)
    if surface == "load":
        library(label, f"store.load_events({str(path)!r})", (0,) if depth == 100 else (2,))
    elif surface in ("verify-library", "verify-load-library"):
        method = "verify" if surface == "verify-library" else "verify_and_load_events"
        library(label, f"store.{method}({str(path)!r})", (0,) if depth == 100 else (2,))
    elif surface == "verify":
        cli(label, ["verify", "--store", str(path)], (0,) if depth == 100 else (2,))
    elif surface == "ts":
        ts(label, path, (0,) if depth == 100 else (0, 2))
    elif surface.startswith("evidence-"):
        # A nested store with an independently generated exact-match anchor.
        if depth == 100:
            log = tmp_path / "anchors.jsonl"
            anchor.anchor_store(path, log, KEY)
        else:
            log = CONF / "anchors.jsonl"
        fmt = {"md": "md", "html": "html", "pdf": "pdf"}[surface.split("-")[1]]
        cli(label, ["evidence", "--store", str(path), "--anchors", str(log),
                    "--format", fmt, "--out", str(tmp_path / ("evidence." + fmt))],
            (0,) if depth == 100 else (1, 2))
    else:
        deep = nested(kind, depth)
        if surface in ("anchor", "anchor-ts"):
            doc = json.loads((CONF / "anchors.jsonl").read_text().splitlines()[0])
            # The excluded TSA field reaches parsing without changing the signature.
            doc["tsa"] = "FUZZ2_NESTED"
            path.write_text(json.dumps(doc).replace('"FUZZ2_NESTED"', deep) + "\n")
            if surface == "anchor":
                library(label, f"assert anchor.verify_anchor_log({str(path)!r}).ok",
                        (0,) if depth == 100 else (2,))
            else:
                prefix = tmp_path / "prefix.jsonl"
                prefix.write_text("\n".join((CONF / "store.jsonl").read_text().splitlines()
                                            [:doc["event_count"]]) + "\n")
                ts(label, prefix, (0,) if depth == 100 else (0, 2), "--anchors", path)
        elif surface == "receipt":
            doc = json.loads((CONF / "interop/receipts/aps-vec2.json").read_text())
            doc["payload"] = {"nested": "FUZZ2_NESTED"}
            path.write_text(json.dumps(doc).replace('"FUZZ2_NESTED"', deep))
            cli(label, ["verify-receipt", str(path), "--trust",
                        str(CONF / "interop/receipts/trust.json")])
        elif surface == "bundle":
            # Alter a signed record, then update its transport digest so the
            # record parser/JCS is reached rather than the outer file-hash check.
            bundle = tmp_path / "nested.tkb"
            with zipfile.ZipFile(TKB / "closed.tkb") as source:
                files = {name: source.read(name) for name in source.namelist()}
            name = next(name for name in files if name.startswith("runs/"))
            rows = files[name].decode().splitlines()
            doc = json.loads(rows[0])
            doc["payload"] = "FUZZ2_NESTED"
            rows[0] = json.dumps(doc).replace('"FUZZ2_NESTED"', deep)
            files[name] = ("\n".join(rows) + "\n").encode()
            manifest = json.loads(files["manifest.json"])
            manifest["files"][name] = hashlib.sha256(files[name]).hexdigest()
            files["manifest.json"] = json.dumps(manifest).encode()
            with zipfile.ZipFile(bundle, "w") as out:
                for name, data in files.items():
                    out.writestr(name, data)
            cli(label, ["verify-bundle", str(bundle), "--trust", str(TKB / "trust-v2.json")])
        elif surface == "proof":
            doc = {"event": {**event({"nested": "FUZZ2_NESTED"}),
                             "hash": "0" * 64}, "proof": {}, "anchor": {}}
            path.write_text(json.dumps(doc).replace('"FUZZ2_NESTED"', deep))
            cli(label, ["prove", "--check", str(path)])
        else:
            path.write_text('{"nested":' + deep + '}')
            cli(label, ["verify-logsiegel-receipt", str(path)])


@pytest.mark.parametrize("kind", ["dict", "array"])
@pytest.mark.parametrize("depth", [100, 1000, 10000])
@pytest.mark.parametrize("surface", ["canonical", "schema"])
def test_in_memory_nesting(kind, depth, surface):
    # Bypass JSON parsing to reach schema traversal and canonicalization.
    step = '{"x": value}' if kind == "dict" else '[value]'
    expression = ("value = 'end'\n"
                  f"for _ in range({depth}): value = {step}\n")
    if surface == "canonical":
        expression += "store.canonical(value)"
    else:
        expression += f"validate_event({{**{event()!r}, 'payload': {{'nested': value}}}})"
    # The depth at which the C json encoder exhausts the stack is
    # runtime-dependent (Python 3.10 refuses 1,000; 3.12 processes
    # it): at 1,000 the canonical surface may succeed OR refuse
    # cleanly. The bar — never a traceback, never a hang — is
    # asserted inside library() either way. Schema traversal is
    # pure Python and refuses deterministically above 100.
    allowed = (0,) if depth == 100 else (2,)
    if surface == "canonical" and depth == 1000:
        allowed = (0, 2)
    library(f"memory/{surface}/{kind}/{depth}", expression, allowed)


@pytest.mark.parametrize("_name,literal", INTEGERS, ids=[i[0] for i in INTEGERS])
@pytest.mark.parametrize("surface", ["seq", "anchor-count", "witness-count",
                                      "leaf_index", "leaf_count", "cost-amount",
                                      "witnesses_required", "manifest-seq",
                                      "manifest-count"])
def test_structural_integers(tmp_path, signed, surface, _name, literal):
    path, log, row, entry, keyfile = signed
    label = f"integer/{surface}/{_name}"
    if surface == "seq":
        path.write_text(replace_integer(row, "seq", literal) + "\n")
        cli(label, ["verify", "--store", str(path)])
        ts(label + "/ts", path, (1, 2))
    elif surface == "anchor-count":
        # Signed counts avoid an early signature failure masking the count check.
        if _name == "6000-digits":
            log.write_text(replace_integer(entry, "event_count", literal) + "\n")
        else:
            entry["event_count"] = int(literal)
            write_rows(log, sign_entries([entry]))
        cli(label, ["verify", "--store", str(path), "--anchors", str(log)])
        ts(label + "/ts", path, (1, 2), "--anchors", log, "--key-file", keyfile)
    elif surface == "witness-count":
        wpath = tmp_path / "witness.jsonl"
        record = witness.witness_latest(log, wpath, KEY)
        wpath.write_text(replace_integer(record, "event_count", literal) + "\n")
        cli(label, ["witness", "--verify", "--anchors", str(log), "--out", str(wpath)])
        ts(label + "/ts", path, (1, 2), "--anchors", log, "--witness", wpath,
           "--key-file", keyfile)
    elif surface in ("leaf_index", "leaf_count"):
        proof = merkle.prove([row["hash"]], 0)
        doc = {"event": row, "proof": proof, "anchor": entry}
        proof[surface] = "FUZZ2_INTEGER"
        path.write_text(json.dumps(doc).replace('"FUZZ2_INTEGER"', literal))
        cli(label, ["prove", "--check", str(path)])
        code = ("import {parseJson,verifyMerkleProof,errorResult} from "
                "'./implementations/ts-verifier/verifier.ts'; "
                "import {readFileSync} from 'node:fs'; try { "
                "const d=parseJson(readFileSync(process.argv[1],'utf8')); "
                "const r=verifyMerkleProof(d.proof,d.anchor.merkle_root); "
                "console.log(JSON.stringify(r));process.exitCode=r.exit_code; "
                "} catch(e) { console.log(JSON.stringify(errorResult(e)));process.exitCode=2; }")
        run(label + "/ts", ["node", "--input-type=module", "-e", code, path], (1, 2))
    elif surface == "cost-amount":
        cost = {**row, "type": "cost_record", "payload": {
            "customer": "fuzz2", "amount_usd": "FUZZ2_INTEGER", "currency": "USD"}}
        path.write_text(json.dumps(cost).replace('"FUZZ2_INTEGER"', literal) + "\n")
        # Totals are a reader, not a signature verdict. Large finite amounts
        # have no specified upper bound; a stored negative is refused
        # (FORMAT.md §10, decided 2026-12-25).
        cli(label, ["cost", "totals", "--store", str(path)],
            (2,) if _name == "6000-digits" else
            (1,) if _name == "negative" else (0,))
        cli(label + "/record", ["cost", "record", "--store", str(tmp_path / "cost.jsonl"),
                                "--customer", "fuzz2", "--amount", literal],
            (2,) if _name == "negative" else (0, 2))
    elif surface == "witnesses_required":
        trust = json.loads((TKB / "trust-v2.json").read_text())
        path.write_text(replace_integer(trust, "witnesses_required", literal))
        # Negative configured thresholds are an open semantics question, not
        # evidence of a forged bundle: the bundled positive control is valid.
        cli(label, ["verify-bundle", str(TKB / "closed.tkb"), "--trust", str(path)],
            (0, 1, 2) if _name == "negative" else (1, 2))
    else:
        kit = tmp_path / "kit"
        kit.mkdir()
        shutil.copy(CONF / "store.jsonl", kit / "store.jsonl")
        shutil.copy(CONF / "anchors.jsonl", kit / "anchors.jsonl")
        first = json.loads((CONF / "store.jsonl").read_text().splitlines()[0])
        vector = {"id": "structural", "check": "event_hash", "store": "store.jsonl",
                  "seq": 1, "expect": {"hash": first["hash"]}}
        if surface == "manifest-seq":
            vector["seq"] = "FUZZ2_INTEGER"
        else:
            vector.update(check="chain_verify", expect={"ok": True, "count": "FUZZ2_INTEGER"})
        manifest = {"vectors": [vector], "source": {
            "store_sha256": hashlib.sha256((kit / "store.jsonl").read_bytes()).hexdigest(),
            "anchors_sha256": hashlib.sha256((kit / "anchors.jsonl").read_bytes()).hexdigest()}}
        (kit / "vectors.json").write_text(
            json.dumps(manifest).replace('"FUZZ2_INTEGER"', literal))
        cli(label, ["conformance", "--kit", str(kit)])
        run(label + "/ts", ["node", "implementations/ts-verifier/run-vectors.ts", kit], (1, 2))


UNICODE = [
    ("lone-surrogate-value", {"text": "\ud800"}, True),
    ("lone-surrogate-key", {"\ud800": "value"}, True),
    ("nfc-nfd-keys", {"\u00e9": "NFC", "e\u0301": "NFD"}, True),
    ("line-separators-value", {"text": "a\u2028b\u2029c"}, True),
    ("line-separators-key", {"a\u2028b\u2029c": "value"}, True),
    ("rtl-value", {"text": "a\u202eb"}, True),
    ("rtl-key", {"a\u202eb": "value"}, True),
    ("zwj-value", {"text": "\U0001f469\u200d\U0001f4bb"}, True),
    ("zwj-key", {"\U0001f469\u200d\U0001f4bb": "value"}, True),
    ("bom", {}, False),
    ("bom-line", {}, False),
    ("bom-only", {}, False),
    ("crlf", {}, True),
    ("nul", {}, False),
    ("overlong-utf8", {}, False),
]


@pytest.mark.parametrize("name,payload,accept", UNICODE, ids=[v[0] for v in UNICODE])
def test_unicode_agreement(tmp_path, name, payload, accept):
    path = tmp_path / "unicode.jsonl"
    # Hash through the library; encode literal Unicode, except the surrogate
    # cases which JSON requires to be escaped in a UTF-8 file.
    body = {**event(payload), "seq": 1, "prev_hash": store.GENESIS}
    row = {**body, "hash": store.event_hash(body)}
    raw = (json.dumps(row, ensure_ascii=name.startswith("lone-surrogate")) + "\n").encode()
    if name in ("bom", "bom-line", "bom-only"):
        raw = b"\xef\xbb\xbf" + (b"\n" + raw if name == "bom-line" else
                                   b"\n" if name == "bom-only" else raw)
    elif name == "crlf":
        raw = raw.replace(b"\n", b"\r\n")
    elif name in ("nul", "overlong-utf8"):
        raw = raw.replace(b'"payload": {}', b'"payload": {"x":"' +
                          (b"\x00" if name == "nul" else b"\xc0\xaf") + b'"}')
    path.write_bytes(raw)
    journal({"unicode": name, "input_hex": raw.hex(), "expected_accept": accept})
    # Run both before asserting parity so a failing Python probe still has a TS result.
    py = cli("unicode/" + name + "/python", ["verify", "--store", str(path)], (0, 1, 2))
    js = ts("unicode/" + name + "/ts", path, (0, 1, 2))
    assert (py.returncode == 0) == (js.returncode == 0) == accept, (
        name, raw, py.stdout, py.stderr, js.stdout, js.stderr)
    if not accept:
        assert py.returncode == js.returncode == 2
    else:
        library("unicode/" + name + "/load", f"store.load_events({str(path)!r})", (0,))
        library("unicode/" + name + "/verify-load",
                f"assert store.verify_and_load_events({str(path)!r})[0].ok", (0,))
        log, wpath, keyfile = (tmp_path / name for name in
                               ("anchors.jsonl", "witness.jsonl", "key.txt"))
        entry = anchor.anchor_store(path, log, KEY,
                                    environment=json.dumps(payload, ensure_ascii=False))
        record = witness.witness_latest(log, wpath, KEY)
        record["note"] = payload
        record["witness_hash"] = witness._witness_hash(record)
        escaped = name.startswith("lone-surrogate")
        write_rows(log, [entry], ascii=escaped)
        write_rows(wpath, [record], ascii=escaped)
        keyfile.write_text(KEY, encoding="utf-8")
        cli("unicode/" + name + "/anchored-witness", [
            "witness", "--verify", "--anchors", str(log), "--out", str(wpath)], (0,))
        ts("unicode/" + name + "/anchored-witness-ts", path, (0,),
           "--anchors", log, "--witness", wpath, "--key-file", keyfile)
        cli("unicode/" + name + "/evidence", [
            "evidence", "--store", str(path), "--anchors", str(log),
            "--witness", str(wpath), "--format", "html", "--out",
            str(tmp_path / "unicode.html")], (0,))


@pytest.mark.parametrize("attack", ["reordered", "duplicate", "wrong-root-first",
                                     "failure-head", "broken-before-valid",
                                     "count-exceeds-store", "signed-time-reversal"])
def test_anchor_ordering(tmp_path, signed, attack):
    path, log, row, entry, keyfile = signed
    older = {**entry, "anchored_at": "2026-01-01T00:00:00Z"}
    newer = {**entry, "anchored_at": "2026-12-21T00:00:00Z"}
    rows = sign_entries([older, newer])
    allowed = (1,)
    if attack == "reordered":
        rows.reverse()
    elif attack == "duplicate":
        rows.insert(1, rows[0])
    elif attack == "wrong-root-first":
        rows = sign_entries([{**older, "merkle_root": "f" * 64}, newer])
    elif attack == "failure-head":
        rows = [{"kind": "anchor_verification_failure", "detail": "test"},
                {"kind": "anchor_verification_failure", "detail": "test"}, *rows]
        allowed = (0,)
    elif attack == "broken-before-valid":
        # The later entry remains individually well signed and linked to the
        # actual preceding signature, so skipping validation would falsely pass.
        rows[0]["environment"] = "altered after signing"
    elif attack == "count-exceeds-store":
        rows = sign_entries([{**entry, "event_count": 2}])
    elif attack == "signed-time-reversal":
        # Timestamp monotonicity is unspecified. Pin current agreement and
        # report the semantic question without inventing a new rejection rule.
        rows = sign_entries([newer, older])
        allowed = (0,)
    write_rows(log, rows)
    py = cli("order/" + attack + "/python",
             ["verify", "--store", str(path), "--anchors", str(log)], allowed)
    js = ts("order/" + attack + "/ts", path, allowed,
            "--anchors", log, "--key-file", keyfile)
    assert py.returncode == js.returncode
    if attack == "wrong-root-first":
        assert "merkle root" in py.stdout.lower()
        assert json.loads(js.stdout)["check"] == "merkle_root"
    elif attack == "broken-before-valid":
        assert "signature mismatch" in py.stdout.lower()
        assert json.loads(js.stdout)["check"] == "anchor_signature"


@pytest.mark.parametrize("count", [-1, 2**63 + 1])
def test_witness_metadata_policy(tmp_path, signed, count):
    """E19 (closed 2026-12-25): a witness record may not contradict the
    anchor it names, even when its own hash and digest are right."""
    path, log, _row, _entry, keyfile = signed
    wpath = tmp_path / "witness.jsonl"
    record = witness.witness_latest(log, wpath, KEY)
    record["event_count"] = count
    record["witness_hash"] = witness._witness_hash(record)
    write_rows(wpath, [record])
    cli(f"open/witness-metadata/{count}/python",
        ["witness", "--verify", "--anchors", str(log), "--out", str(wpath)], (1,))
    ts(f"open/witness-metadata/{count}/ts", path, (1,),
       "--anchors", log, "--witness", wpath, "--key-file", keyfile)


@pytest.mark.parametrize("megabytes", [10, 50])
def test_heavy_store_lengths(tmp_path, megabytes, dispose_large_inputs):
    """Generate a 10 MB field / exact 50 MB line; guard measured slow hosts."""
    path = tmp_path / "large.jsonl"
    sample = {**event({"text": "x" * 1_000_000}), "seq": 1,
              "prev_hash": store.GENESIS}
    started = time.monotonic()
    store.event_hash(sample)
    calibration = time.monotonic() - started
    if calibration * megabytes > 3:
        pytest.skip(f"slow host: {megabytes} MB hash estimated at "
                    f"{calibration * megabytes:.2f}s (>3s generation budget)")
    body = {**event({"text": ""}), "seq": 1, "prev_hash": store.GENESIS}
    # Include newline in the 50 MB line's exact byte count.
    overhead = len(json.dumps({**body, "hash": "0" * 64}).encode()) + 1
    size = 10_000_000 if megabytes == 10 else 50_000_000 - overhead
    body["payload"]["text"] = "x" * size
    write_rows(path, [{**body, "hash": store.event_hash(body)}])
    assert path.stat().st_size <= 50_000_000
    if megabytes == 50:
        assert path.stat().st_size == 50_000_000
    journal({"size_case": f"store-{megabytes}MB", "bytes": path.stat().st_size,
             "generation_seconds": round(time.monotonic() - started, 4)})
    cli(f"length/store-{megabytes}MB/python", ["verify", "--store", str(path)], (0, 2))
    ts(f"length/store-{megabytes}MB/ts", path, (0, 2))


def test_large_proof(tmp_path, signed, dispose_large_inputs):
    path, _log, row, entry, _keyfile = signed
    proof = merkle.prove([row["hash"]], 0)
    proof["siblings"] = [{"side": "right", "hash": row["hash"]}] * 100_000
    write_rows(path, [{"event": row, "anchor": entry, "proof": proof}])
    cli("length/proof-100000/python", ["prove", "--check", str(path)])
    code = ("import {parseJson,verifyMerkleProof,errorResult} from "
            "'./implementations/ts-verifier/verifier.ts'; "
            "import {readFileSync} from 'node:fs'; try { "
            "const d=parseJson(readFileSync(process.argv[1],'utf8')); "
            "const r=verifyMerkleProof(d.proof,d.anchor.merkle_root); "
            "console.log(JSON.stringify(r));process.exitCode=r.exit_code; "
            "} catch(e) { console.log(JSON.stringify(errorResult(e)));process.exitCode=2; }")
    run("length/proof-100000/ts", ["node", "--input-type=module", "-e", code, path], (1, 2))


def test_heavy_anchor_log(tmp_path, signed, dispose_large_inputs):
    """100k individually library-signed, linked entries; no quadratic append."""
    path, log, _row, entry, keyfile = signed
    started = time.monotonic()
    for _ in range(1000):
        anchor._sign(KEY, anchor._signature_payload(entry))
    estimate = (time.monotonic() - started) * 100
    if estimate > 3:
        pytest.skip(f"slow host: signing 100k anchors estimated at {estimate:.2f}s "
                    "(>3s generation budget)")
    started = time.monotonic()
    previous = None
    with log.open("w", encoding="utf-8", newline="\n") as out:
        for _ in range(100_000):
            row = {**entry, "prev_anchor_signature": previous}
            row["signature"] = anchor._sign(KEY, anchor._signature_payload(row))
            out.write(json.dumps(row) + "\n")
            previous = row["signature"]
    assert log.stat().st_size <= 80_000_000
    journal({"size_case": "anchors-100000", "bytes": log.stat().st_size,
             "generation_seconds": round(time.monotonic() - started, 4)})
    cli("length/anchors-100000/python",
        ["verify", "--store", str(path), "--anchors", str(log)], (0, 2))
    ts("length/anchors-100000/ts", path, (0, 2),
       "--anchors", log, "--key-file", keyfile)
