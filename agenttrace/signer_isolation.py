"""Signer isolation, MEASURED at anchor time — never self-declared.

Tracekit grades signer isolation (same-user / separate-user /
remote) as a property assigned by its separate signer process.
AgentTrace signs in the operator's own process, so the honest
equivalent is a measurement: when an anchor is taken with grading
enabled, this module inspects the real signing environment (key
class, key file permissions and owner, whether the key lives where
producers run), records the raw measurements in the anchor, and
derives a grade from them with the rubric in grade() below.

Anything not detectable from the anchoring process is recorded as
None / "unknown", never assumed favourable. A same-user dev setup
grades `co-located` — the lowest level — by construction.

See ci/SIGNER_ISOLATION_SPEC.md for the full spec and the honest
limits (a determined same-user attacker can forge measurements at
anchor time; the grade attests the environment as measured by the
anchoring code, nothing more).
"""

from __future__ import annotations

import os
from pathlib import Path

GRADE_CO_LOCATED = "co-located"
GRADE_SEPARATED_USER = "separated-user"
GRADE_REMOTE = "remote"
GRADE_UNKNOWN = "unknown"


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def measure(key_class: str, key_source: str,
            key_path: str | Path | None = None,
            producer_roots: list[str | Path] | None = None) -> dict:
    """Measure the signing environment from the anchoring process.

    key_class: "hmac-shared-secret" | "ed25519-private-key-file" |
    "unknown". key_source: "env" | "file" | "injected-object" |
    "remote". Only facts actually detectable here are filled in;
    the rest stay None.
    """
    if producer_roots is None:
        producer_roots = [Path.home(), Path.cwd()]
    roots = [str(Path(r)) for r in producer_roots]
    m: dict = {
        "key_class": key_class,
        "key_source": key_source,
        "key_path": str(key_path) if key_path else None,
        "key_file_mode": None,
        "key_file_world_readable": None,
        "key_file_group_readable": None,
        "key_file_owner_uid": None,
        "key_file_gid": None,
        "process_euid": os.geteuid() if hasattr(os, "geteuid") else None,
        "process_gids": sorted(
            set(os.getgroups()) | ({os.getegid()} if hasattr(os, "getegid")
                                   else set())) if hasattr(os, "getgroups")
            else None,
        "key_owner_is_process_user": None,
        "producer_roots": roots,
        "key_under_producer_roots": None,
        "signing_process": "same-process",
    }
    if key_path:
        kp = Path(key_path)
        try:
            st = kp.stat()
        except OSError:
            st = None
        if st is not None:
            mode = st.st_mode & 0o777
            m["key_file_mode"] = format(mode, "04o")
            m["key_file_world_readable"] = bool(mode & 0o004)
            m["key_file_group_readable"] = bool(mode & 0o040)
            m["key_file_owner_uid"] = st.st_uid
            m["key_file_gid"] = st.st_gid
            if m["process_euid"] is not None:
                m["key_owner_is_process_user"] = (
                    st.st_uid == m["process_euid"])
            m["key_under_producer_roots"] = any(
                _under(kp, Path(r)) for r in roots)
    m["grade"] = grade(m)
    return m


def grade(measurements: dict) -> str:
    """The published rubric: derive a grade from measurements only.

    co-located      — any measured fact shows the producing
                      environment can reach the key.
    separated-user  — every measured fact shows it cannot (different
                      owner, outside producer roots, not readable
                      via world/group bits).
    remote          — no local key material (reserved; no current
                      code path produces key_source="remote").
    unknown         — the measurements support none of the above.
    """
    if measurements.get("key_source") == "remote":
        return GRADE_REMOTE
    groups = measurements.get("process_gids")
    if groups is None:  # hand-built measurement dicts: fall back to
        groups = set(os.getgroups()) if hasattr(os, "getgroups") else set()
    groups = set(groups)
    group_reachable = (
        measurements.get("key_file_group_readable") is True
        and measurements.get("key_file_gid") in groups)
    if (measurements.get("key_source") == "env"
            or measurements.get("key_owner_is_process_user") is True
            or measurements.get("key_under_producer_roots") is True
            or measurements.get("key_file_world_readable") is True
            or group_reachable):
        return GRADE_CO_LOCATED
    if (measurements.get("key_source") == "file"
            and measurements.get("key_owner_is_process_user") is False
            and measurements.get("key_under_producer_roots") is False
            and measurements.get("key_file_world_readable") is False
            and measurements.get("key_file_group_readable") is False):
        return GRADE_SEPARATED_USER
    return GRADE_UNKNOWN


def build_block(key_class: str, key_source: str,
                key_path: str | Path | None = None) -> dict:
    """The anchor field: {grade, measurements} for one anchor."""
    m = measure(key_class, key_source, key_path)
    g = m.pop("grade")
    return {"grade": g, "measurements": m}


_GRADE_LINES = {
    GRADE_CO_LOCATED:
        "the signing key was reachable from the producing environment "
        "when this anchor was taken",
    GRADE_SEPARATED_USER:
        "the signing key was held by a different OS user, outside the "
        "producing environment's roots and not readable by it, when "
        "this anchor was taken",
    GRADE_REMOTE:
        "the signing key was held by a remote signer with no local key "
        "material when this anchor was taken",
    GRADE_UNKNOWN:
        "the signing environment could not be measured well enough to "
        "grade when this anchor was taken",
}


def summary_line(block: dict) -> str:
    """One honest verify line for a recorded signer_isolation block."""
    g = block.get("grade", GRADE_UNKNOWN)
    detail = _GRADE_LINES.get(g, _GRADE_LINES[GRADE_UNKNOWN])
    return (f"Signer isolation (recorded measurement at anchor time): "
            f"grade {g} — {detail}. A low grade is a property of the "
            f"setup that produced the anchor, not a failure of the "
            f"record.")
