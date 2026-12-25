"""SIEM export of verified anchor events (see ci/SIEM_EXPORT_SPEC.md).

Exports one event per anchor in the anchor log, in ArcSight CEF or
Splunk HEC form, each carrying the LIVE verification verdict for
that anchor. The verdict is produced by the repo's existing
verification machinery (store.verify + anchor.verify_anchor_log +
the anchored-prefix head check from verify_against_anchors); this
module reimplements no cryptography.

Honesty rule: an anchor whose verification fails is exported with
verdict FAILED and the reason attached -- never dropped, never OK.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import anchor as anchor_mod
from . import store as store_mod

CEF_VERSION = "1.0"


def _resolve_key(key: str | None) -> str | None:
    """The signing key, resolved exactly as the CLI resolves it:
    an explicit key wins; otherwise env var / saved key file;
    None when no key is available (Ed25519 anchors still verify)."""
    if key is not None:
        return key
    try:
        return anchor_mod.key_from_env()
    except ValueError:
        return None


def anchor_events(store_path, anchors_path, key: str | None = None, *,
                  require_key=None) -> list[dict]:
    """One normalized dict per anchor entry in the anchors file,
    each with a live verification verdict (see the spec for the
    three checks an OK requires)."""
    key = _resolve_key(key)
    if require_key is None:
        require_key = anchor_mod.required_signers_from_env()
    entries = [e for e in anchor_mod.load_anchor_entries(anchors_path)
               if e.get("kind") == "anchor"]

    chain = store_mod.verify(store_path)
    log = anchor_mod.verify_anchor_log(anchors_path, key,
                                       require_key=require_key)
    events = store_mod.load_events(store_path) if chain.ok else []

    out = []
    for idx, entry in enumerate(entries):
        if not chain.ok:
            verdict, detail = "FAILED", (
                f"store chain broken at seq {chain.broken_seq}: "
                f"{chain.detail}")
        elif idx >= log.anchors_checked:
            # verify_anchor_log stops at the first failure; every
            # anchor at or past that point is unverified, and an
            # unverified anchor is never exported as OK.
            verdict, detail = "FAILED", (
                f"anchor signature/log verification failed: {log.detail}")
        else:
            count = entry.get("event_count", 0)
            prefix = events[:count]
            if prefix and prefix[-1]["hash"] == entry.get("head") and \
                    sorted({e["trace_id"] for e in prefix}) == \
                    anchor_mod._anchor_scope(entry):
                verdict, detail = "OK", "chain, signature and anchored head verified"
            else:
                verdict, detail = "FAILED", (
                    "the store no longer contains this anchor's head "
                    f"at {count} events (history rewritten or wrong store)")
        scope = anchor_mod._anchor_scope(entry)
        out.append({
            "ts": entry.get("anchored_at", ""),
            "head": entry.get("head", ""),
            "event_count": entry.get("event_count", 0),
            "key_id": entry.get("key_id", ""),
            "sig_alg": entry.get("sig_alg", "hmac"),
            "environment": entry.get("environment", ""),
            "trace_ids": scope if scope is not None else [],
            "verdict": verdict,
            "verdict_detail": detail,
        })
    return out


# ------------------------------------------------------------------
# CEF (ArcSight)

def _cef_header_escape(value) -> str:
    text = str(value).replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("\r", "").replace("\n", "")


def _cef_ext_escape(value) -> str:
    text = str(value).replace("\\", "\\\\").replace("=", "\\=")
    return text.replace("\r", "\\r").replace("\n", "\\n")


def to_cef(ev: dict) -> str:
    """One ArcSight CEF line for a normalized anchor event."""
    ok = ev["verdict"] == "OK"
    name = "AnchorVerified" if ok else "AnchorFailed"
    severity = 5 if ok else 9
    extensions = " ".join([
        f"head={_cef_ext_escape(ev['head'])}",
        f"keyId={_cef_ext_escape(ev['key_id'])}",
        f"eventCount={_cef_ext_escape(ev['event_count'])}",
        f"verdict={_cef_ext_escape(ev['verdict'])}",
        f"sigAlg={_cef_ext_escape(ev['sig_alg'])}",
    ])
    header = "|".join([
        "CEF:0", "AgentTrace", "AgentTrace", CEF_VERSION, "anchor",
        _cef_header_escape(name), str(severity),
    ])
    return f"{header}|{extensions}"


# ------------------------------------------------------------------
# Splunk HEC

def to_hec(ev: dict) -> dict:
    """One Splunk HEC event object for a normalized anchor event."""
    try:
        epoch = datetime.fromisoformat(
            str(ev["ts"]).replace("Z", "+00:00")).timestamp()
    except ValueError:
        epoch = 0.0
    return {
        "time": epoch,
        "host": socket.gethostname(),
        "source": "agenttrace",
        "sourcetype": "agenttrace:anchor",
        "event": {
            "ts": ev["ts"],
            "head": ev["head"],
            "event_count": ev["event_count"],
            "key_id": ev["key_id"],
            "sig_alg": ev["sig_alg"],
            "environment": ev["environment"],
            "trace_ids": list(ev["trace_ids"]),
            "verdict": ev["verdict"],
            "verdict_detail": ev["verdict_detail"],
        },
    }


# ------------------------------------------------------------------
# Export

def export_siem(store_path, anchors_path, fmt, out=None, webhook=None,
                key: str | None = None, *, require_key=None) -> dict:
    """Export verified anchor events as CEF lines or HEC JSON.

    Writes the rendered lines to `out` when given; otherwise returns
    them in the summary under "lines". When `webhook` is set, also
    POSTs the events to it as one HEC payload (newline-delimited
    HEC JSON) -- a webhook receiver is a HEC endpoint regardless of
    `fmt`. Returns {"exported": N, "verdicts": {"OK": x,
    "FAILED": y}, ...}.
    """
    if fmt not in ("cef", "hec"):
        raise ValueError(f"unknown SIEM format: {fmt!r} (use 'cef' or 'hec')")
    events = anchor_events(store_path, anchors_path, key,
                           require_key=require_key)
    if fmt == "cef":
        lines = [to_cef(ev) for ev in events]
    else:
        lines = [json.dumps(to_hec(ev)) for ev in events]
    verdicts = {"OK": 0, "FAILED": 0}
    for ev in events:
        verdicts[ev["verdict"]] = verdicts.get(ev["verdict"], 0) + 1
    summary = {"exported": len(events), "verdicts": verdicts, "format": fmt}
    if out is not None:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(line + "\n" for line in lines),
                       encoding="utf-8")
        summary["out"] = str(out)
    else:
        summary["lines"] = lines
    if webhook:
        payload = "\n".join(json.dumps(to_hec(ev)) for ev in events)
        request = urllib.request.Request(
            webhook, data=payload.encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                summary["webhook_status"] = response.status
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"SIEM webhook POST to {webhook} failed: "
                f"HTTP {exc.code} {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"SIEM webhook POST to {webhook} failed: "
                f"{exc.reason}") from exc
    return summary
