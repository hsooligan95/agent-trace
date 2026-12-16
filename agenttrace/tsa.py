"""RFC 3161 trusted timestamping for anchor signatures.

An anchor signature proves WHO signed the chain head; a timestamp
token from an independent Time Stamping Authority proves the
signature existed at a stated time — proof that does not depend on
the operator's clock or word. halo-record ships this; now so does
AgentTrace.

The token is requested over the anchor signature bytes (SHA-256
imprint), and stored on the anchor entry in a `tsa` field. That field
is deliberately OUTSIDE the signed payload (see anchor.py): the token
can only be obtained after signing, and it is self-authenticating —
the TSA signed the imprint of our signature, so a swapped or forged
token fails its own imprint check.

Implementation: the `openssl ts` command does the DER work (it is the
reference implementation and it is everywhere); this module is a thin,
careful wrapper. Verification has two tiers, reported honestly:
- with the TSA's CA file: full chain verification (`openssl ts
  -verify`);
- without: the token's imprint and stated time are parsed and the
  imprint is checked against the signature — the token's own chain of
  trust is then explicitly reported as unchecked.
"""

from __future__ import annotations

import base64
import hashlib
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_TSA_URL = "https://freetsa.org/tsr"


class TSAError(Exception):
    pass


def _openssl(args: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["openssl", *args], capture_output=True,
                              text=True, timeout=30, **kw)
    except FileNotFoundError:
        raise TSAError("openssl is not installed; RFC 3161 timestamping "
                       "needs it")
    except subprocess.TimeoutExpired:
        raise TSAError("openssl timed out")


def signature_bytes(entry: dict) -> bytes:
    """The raw bytes of an anchor entry's signature — what the TSA
    imprint is taken over."""
    sig = entry.get("signature", "")
    if entry.get("sig_alg") == "ed25519":
        return base64.b64decode(sig)
    return bytes.fromhex(sig)


def build_request(sig_bytes: bytes, workdir: Path) -> bytes:
    digest = hashlib.sha256(sig_bytes).hexdigest()
    req = workdir / "req.tsq"
    r = _openssl(["ts", "-query", "-digest", digest, "-cert",
                  "-out", str(req)])
    if r.returncode != 0 or not req.exists():
        raise TSAError(f"could not build timestamp request: "
                       f"{r.stderr.strip()[:200]}")
    return req.read_bytes()


def send_request(req_bytes: bytes, url: str, timeout: int = 20) -> bytes:
    request = urllib.request.Request(
        url, data=req_bytes, method="POST",
        headers={"Content-Type": "application/timestamp-query"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            body = resp.read()
    except Exception as e:  # network errors are data here, not crashes
        raise TSAError(f"TSA request to {url} failed: {e}")
    if not body:
        raise TSAError(f"TSA at {url} returned an empty response")
    return body


def _parse_reply_text(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Time stamp:"):
            raw = " ".join(line.split(":", 1)[1].split())
            out["time"] = _parse_stamp_time(raw)
        elif line.startswith("Status:"):
            out["status"] = line.split(":", 1)[1].strip()
    return out


def _parse_stamp_time(raw: str) -> str:
    """Parse openssl's `Time stamp:` value into ISO 8601.

    Real FreeTSA replies carry fractional seconds
    ("Dec 16 03:06:54.83 2026 GMT"), which a bare
    "%b %d %H:%M:%S %Y %Z" strptime cannot parse — the raw string
    used to be stored instead of ISO. Try the known layouts
    (fraction/no-fraction, year before/after the zone); fall back
    to the raw string only when none matches, so a novel layout is
    visible rather than silently normalised wrong.
    """
    for fmt in ("%b %d %H:%M:%S.%f %Y %Z", "%b %d %H:%M:%S %Y %Z",
                "%b %d %H:%M:%S.%f %Z %Y", "%b %d %H:%M:%S %Z %Y"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return raw


def parse_response(resp_bytes: bytes, workdir: Path) -> dict:
    tsr = workdir / "resp.tsr"
    tsr.write_bytes(resp_bytes)
    r = _openssl(["ts", "-reply", "-in", str(tsr), "-text"])
    if r.returncode != 0:
        raise TSAError(f"could not parse TSA response: "
                       f"{r.stderr.strip()[:200]}")
    info = _parse_reply_text(r.stdout)
    if info.get("status", "Granted").lower().startswith("granted"):
        info.pop("status", None)
    elif "status" in info:
        raise TSAError(f"TSA refused the request: {info['status']}")
    if "time" not in info:
        raise TSAError("TSA response carried no timestamp")
    return info


def timestamp_signature(sig_bytes: bytes, url: str = DEFAULT_TSA_URL,
                        timeout: int = 20) -> dict:
    """Full round trip: build the request, send it, parse the grant.
    Returns the dict stored on the anchor entry."""
    with tempfile.TemporaryDirectory() as td:
        workdir = Path(td)
        req = build_request(sig_bytes, workdir)
        resp = send_request(req, url, timeout)
        info = parse_response(resp, workdir)
    return {"url": url, "time": info["time"],
            "token": base64.b64encode(resp).decode()}


def _extract_imprint(reply_text: str) -> str | None:
    """Pull the message imprint (the digest the TSA stamped) out of
    `openssl ts -reply -text` output. OpenSSL 3 renders it as a hex
    dump under 'Message data:'; older layouts label it directly."""
    import re
    lines = reply_text.splitlines()
    for i, line in enumerate(lines):
        if "Message digest:" in line:  # older openssl layout
            return line.split(":", 1)[1].strip().replace(" ", "").lower()
        if line.strip().startswith("Message data:"):
            hexpart = ""
            for follow in lines[i + 1:]:
                m = re.match(r"\s*[0-9a-f]{4} - ([0-9a-f -]+?)(?:\s{2,}|$)",
                             follow)
                if not m:
                    break
                hexpart += m.group(1).replace(" ", "").replace("-", "")
                if len(hexpart) >= 64:
                    break
            return hexpart.lower() or None
    return None


def verify_timestamp(entry: dict, cafile: str | None = None) -> tuple[str, str]:
    """Check the `tsa` field of an anchor entry. Returns (state,
    detail): state is 'verified' (CA chain checked), 'imprint-ok'
    (token belongs to this signature; chain unchecked), 'mismatch',
    'error', or 'absent'."""
    tsa = entry.get("tsa")
    if not tsa:
        return "absent", "no timestamp on this anchor"
    if "token" not in tsa:
        return "error", f"timestamping failed when anchoring: {tsa.get('error', 'unknown')}"
    sig = signature_bytes(entry)
    digest = hashlib.sha256(sig).hexdigest()
    token = base64.b64decode(tsa["token"])
    with tempfile.TemporaryDirectory() as td:
        workdir = Path(td)
        tsr = workdir / "token.tsr"
        tsr.write_bytes(token)
        if cafile:
            r = _openssl(["ts", "-verify", "-digest", digest,
                          "-in", str(tsr), "-CAfile", cafile])
            if r.returncode == 0:
                return "verified", f"TSA chain verified; stamped {tsa.get('time')}"
            return "mismatch", f"openssl rejected the token: {(r.stdout + r.stderr).strip()[:160]}"
        r = _openssl(["ts", "-reply", "-in", str(tsr), "-text"])
        if r.returncode != 0:
            return "error", "stored token does not parse as an RFC 3161 response"
        imprint = _extract_imprint(r.stdout)
        if imprint is None:
            return "error", "could not read the token's message imprint"
        if imprint != digest:
            return "mismatch", "token was issued for a different signature"
        return "imprint-ok", (f"token imprint matches this signature; "
                              f"stamped {tsa.get('time')} by {tsa.get('url')} "
                              f"(TSA chain not checked — pass its CA file "
                              f"for full verification)")
