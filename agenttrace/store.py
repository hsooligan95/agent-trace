"""The AgentTrace store: one append-only, hash-chained JSONL file.

Each stored event carries ``seq`` (1-based position), ``prev_hash`` (the
previous event's hash, or the genesis value), and ``hash`` (SHA-256 over
the canonical JSON of the event without its ``hash`` field). Rewriting,
deleting, or reordering any historical event breaks the chain at that
link, and the verifier names the exact ``seq`` where it breaks.

The store is deliberately just a file: no server, no account. That is
the portfolio contract -- a reviewer can run the verifier in seconds.

Scope note: this chain proves internal consistency. Provenance --
proof that a chain was produced by the fleet and not rewritten
wholesale by someone who recomputed every hash -- comes from the
signed, externally anchored chain heads in anchor.py (the F1 fix).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from .redact import redact_events
from .schema import parse_record, validate_event

GENESIS = "0" * 64

LOCK_TIMEOUT_SECONDS = 30.0


class StoreLockError(RuntimeError):
    """The store lock could not be obtained within the timeout."""


class TornStoreError(ValueError):
    """The store's final line is a partial write (torn tail)."""


@contextlib.contextmanager
def store_lock(path: str | Path, timeout: float = LOCK_TIMEOUT_SECONDS):
    """Inter-process exclusive lock guarding a store/anchors file.

    Writers serialise on a sidecar ``<path>.lock`` file (flock on POSIX,
    msvcrt.locking on Windows). Acquisition waits up to ``timeout``
    seconds, then raises StoreLockError -- a clean, named failure, never
    a hang and never a traceback from a half-read line.
    """
    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StoreLockError(
                        f"could not acquire lock on {path} within "
                        f"{timeout:.0f}s; another writer holds it") from None
                time.sleep(0.05)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            else:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()


def _is_torn_candidate(i: int, lines: list, text: str) -> bool:
    """Only an unterminated final line can be a torn write: every writer
    appends line + "\\n" in one write, so a newline-terminated line is
    complete by construction and its parse failure is corruption."""
    return i == len(lines) and not text.endswith("\n")


def _parse_line(line: str, *, is_last: bool, position: int) -> dict:
    """Parse one stored line; a torn FINAL line is a named, clean error."""
    try:
        return parse_record(line)
    except json.JSONDecodeError:
        if is_last:
            raise TornStoreError(
                f"torn final line at position {position}: partial write "
                f"(a writer is mid-append or crashed); preceding lines "
                f"are unaffected -- retry") from None
        raise


def canonical(obj) -> str:
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"))
    except RecursionError:
        raise ValueError("JSON nesting exceeds the supported depth") from None


def event_hash(event_without_hash: dict) -> str:
    return hashlib.sha256(canonical(event_without_hash).encode()).hexdigest()


@dataclass
class VerifyResult:
    ok: bool
    count: int
    broken_seq: int | None = None
    detail: str = ""


def load_events(path: str | Path) -> list[dict]:
    """Load and schema-validate every event in a store file.

    Raises UnknownSchemaVersionError if any event carries a schema
    version this build does not support -- loudly, never silently.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    raw = [l for l in text.split("\n") if l.strip()]
    events = []
    for i, line in enumerate(raw, start=1):
        events.append(validate_event(
            _parse_line(line, is_last=_is_torn_candidate(i, raw, text),
                        position=i),
            stored=True))
    return events


def verify(path: str | Path) -> VerifyResult:
    """Verify the hash chain end-to-end.

    Returns ok=True only if every event's seq, prev_hash linkage, and
    recomputed hash check out. On failure, ``broken_seq`` is the exact
    stored position where the chain breaks and ``count`` is the number
    of preceding valid events (FORMAT.md E08); on success ``count``
    is the full length. Raises UnknownSchemaVersionError on an
    unsupported schema version.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    lines = [l for l in text.split("\n") if l.strip()]
    prev = GENESIS
    for i, line in enumerate(lines, start=1):
        try:
            entry = _parse_line(
                line, is_last=_is_torn_candidate(i, lines, text), position=i)
        except TornStoreError as exc:
            return VerifyResult(False, i - 1, i, str(exc))
        # Schema gate first: an unknown version must fail loudly even here.
        validate_event(entry, stored=True)
        if entry["seq"] != i:
            return VerifyResult(False, i - 1, entry.get("seq", i),
                                f"seq discontinuity: position {i} holds seq {entry['seq']}")
        if entry["prev_hash"] != prev:
            return VerifyResult(False, i - 1, entry["seq"],
                                "prev_hash does not match the previous event's hash")
        body = {k: v for k, v in entry.items() if k != "hash"}
        if event_hash(body) != entry["hash"]:
            return VerifyResult(False, i - 1, entry["seq"],
                                "hash mismatch: stored event content was altered")
        prev = entry["hash"]
    return VerifyResult(True, len(lines), None, "chain intact")


def verify_and_load_events(path: str | Path) -> tuple[VerifyResult, list[dict]]:
    """Verify a store while retaining its validated events in one pass.

    This is for consumers, such as evidence generation, that need both
    the chain verdict and all events from the same just-read store.  On a
    broken chain the events are deliberately discarded: callers must not
    inspect unverified record content.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    lines = [l for l in text.split("\n") if l.strip()]
    events = []
    prev = GENESIS
    for i, line in enumerate(lines, start=1):
        try:
            entry = _parse_line(
                line, is_last=_is_torn_candidate(i, lines, text), position=i)
        except TornStoreError as exc:
            return (VerifyResult(False, i - 1, i, str(exc)), [])
        validate_event(entry, stored=True)
        if entry["seq"] != i:
            return (VerifyResult(
                False, i - 1, entry.get("seq", i),
                f"seq discontinuity: position {i} holds seq {entry['seq']}"),
                [])
        if entry["prev_hash"] != prev:
            return (VerifyResult(
                False, i - 1, entry["seq"],
                "prev_hash does not match the previous event's hash"),
                [])
        body = {k: v for k, v in entry.items() if k != "hash"}
        if event_hash(body) != entry["hash"]:
            return (VerifyResult(
                False, i - 1, entry["seq"],
                "hash mismatch: stored event content was altered"),
                [])
        events.append(entry)
        prev = entry["hash"]
    return VerifyResult(True, len(lines), None, "chain intact"), events


def append_events(path: str | Path, events: list[dict]) -> int:
    """Append under the inter-process store lock (see store_lock)."""
    with store_lock(path):
        return _append_events_unlocked(path, events)


def _append_events_unlocked(path: str | Path, events: list[dict]) -> int:
    """Validate and append pre-store events, extending the chain.

    The existing store (if any) is verified first: appending to a broken
    chain would launder tampered history into a longer chain, so a
    broken existing store is refused. Returns the number appended.
    """
    path = Path(path)
    prev = GENESIS
    start_seq = 1
    if path.exists() and path.read_text(encoding="utf-8").strip():
        result = verify(path)
        if not result.ok:
            raise ValueError(
                f"refusing to append: existing store fails verification "
                f"at seq {result.broken_seq} ({result.detail})"
            )
        existing = load_events(path)
        prev = existing[-1]["hash"]
        start_seq = len(existing) + 1
    # Redaction at capture: scrub secret/PII patterns from payloads
    # before anything is hashed or written, so the store never holds
    # the raw values (see redact.py). Idempotent -- ingestors already
    # applied it; this pass guarantees no caller bypasses it.
    events = redact_events(events)
    for event in events:
        validate_event(event)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as fh:
        for offset, event in enumerate(events):
            entry = {**event, "seq": start_seq + offset, "prev_hash": prev}
            entry["hash"] = event_hash(entry)
            validate_event(entry, stored=True)
            prev = entry["hash"]
            fh.write(json.dumps(entry) + "\n")
    return len(events)
