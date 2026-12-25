"""Signable PDF evidence pack: a real PDF 1.4 document, written with
only the standard library.

The Markdown/HTML packs are read on a screen; an auditor's sign-off
happens on a document that can be printed, initialled, filed, and
re-opened in twenty years. That is what this renderer is for: the same
substance as `render_markdown` (generated from the same verification
run, so a broken record can only produce a NOT VERIFIED pack), laid
out as a multi-page PDF, ending in an auditor signature block that
prints the record head hash, event count, latest anchor reference and
the generation verdict/timestamp — the values a hand-signer
cross-checks before signing.

No PDF library is used (none is in the dependency set): this is a
minimal, correct PDF 1.4 writer — Helvetica/Courier core fonts,
wrapped text layout with page breaks, literal-string escaping, and a
cross-reference table whose offsets are computed from the actual
bytes. Content streams are left UNCOMPRESSED so the text stays
greppable by auditors' tools (and by the tests).

A NOT VERIFIED pack is labelled prominently on page 1, including a
diagonal watermark: nobody signs a clean-looking pack for a broken
record by accident.
"""

from __future__ import annotations

import textwrap

from . import evidence as evidence_mod

_PAGE_W, _PAGE_H = 612, 792  # US Letter, points
_MARGIN = 54
_USABLE = _PAGE_W - 2 * _MARGIN
_TOP = _PAGE_H - _MARGIN
_BOTTOM = _MARGIN

# Helvetica / Helvetica-Bold / Courier resource names.
_F_BODY, _F_BOLD, _F_MONO = "F1", "F2", "F3"

_REPLACEMENTS = {
    "—": "--", "–": "-", "→": "->", "←": "<-", "·": "-",
    "✓": "[OK]", "✗": "[X]", "“": '"', "”": '"',
    "‘": "'", "’": "'", "…": "...", "≤": "<=", "≥": ">=",
    "×": "x",
}


def _clean(text: str) -> str:
    """Reduce text to what WinAnsi/Helvetica can carry."""
    for src, dst in _REPLACEMENTS.items():
        text = text.replace(src, dst)
    return "".join(c if 32 <= ord(c) < 127 or c in "\n" else "?"
                   for c in text)


def _escape(text: str) -> bytes:
    raw = _clean(text).encode("latin-1", "replace")
    return (raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(")
            .replace(b")", b"\\)"))


def _wrap(text: str, font: str, size: float) -> list[str]:
    # Approximate character widths: Courier is exactly 0.6 em; Helvetica
    # averages ~0.5 em for mixed prose. Wrap a little conservatively.
    char_w = size * (0.6 if font == _F_MONO else 0.50)
    width = max(20, int(_USABLE / char_w))
    if len(text) <= width:
        return [text]
    return textwrap.wrap(text, width=width, break_long_words=True,
                         break_on_hyphens=False) or [""]


class _Layout:
    """Flow text into pages of positioned draw operations."""

    def __init__(self):
        self.pages: list[list[bytes]] = [[]]
        self.y = _TOP

    def _page(self) -> list[bytes]:
        return self.pages[-1]

    def new_page(self):
        self.pages.append([])
        self.y = _TOP

    def line(self, text: str, font: str = _F_BODY, size: float = 10,
             leading: float | None = None, color=None, indent: int = 0):
        leading = leading if leading is not None else size * 1.45
        for part in _wrap(text, font, size):
            if self.y - leading < _BOTTOM:
                self.new_page()
            ops = b""
            if color:
                ops += ("%.3g %.3g %.3g rg " % color).encode()
            ops += (b"BT /" + font.encode() + b" "
                    + ("%.1f" % size).encode() + b" Tf 1 0 0 1 "
                    + str(_MARGIN + indent).encode() + b" "
                    + ("%.1f" % self.y).encode() + b" Tm ("
                    + _escape(part) + b") Tj ET")
            self._page().append(ops)
            self.y -= leading
            if color:
                self._page().append(b"0 0 0 rg")

    def space(self, points: float = 6):
        self.y -= points
        if self.y < _BOTTOM:
            self.new_page()

    def rule(self):
        if self.y - 10 < _BOTTOM:
            self.new_page()
        self._page().append(
            b"0.6 g " + str(_MARGIN).encode() + b" "
            + ("%.1f" % (self.y - 4)).encode() + b" m "
            + str(_PAGE_W - _MARGIN).encode() + b" "
            + ("%.1f" % (self.y - 4)).encode() + b" l S 0 g")
        self.y -= 12


def _head_hash(report: dict) -> str | None:
    events = report.get("events") or []
    if events and events[-1].get("hash"):
        return str(events[-1]["hash"])
    anchor = report.get("anchor") or {}
    if anchor.get("head"):
        return str(anchor["head"])
    return None


def _verification_refs(report: dict) -> list[str]:
    """Independent-verification references a hand-signer can
    cross-check: witness records, Rekor entries, RFC 3161 stamps.
    Reads both the summary fields gather() sets and any raw records a
    caller attached to the report dict."""
    refs: list[str] = []
    if report.get("witness_ok") is not None:
        refs.append(f"Witness log: "
                    f"{'OK' if report['witness_ok'] else 'FAILED'} -- "
                    f"{report.get('witness_detail', '')}")
    records = (report.get("witness_records") or report.get("witness")
               or [])
    if isinstance(records, dict):
        records = [records]
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if rec.get("kind") == "rekor" or rec.get("rekor_uuid"):
            refs.append(
                f"Rekor transparency log: log index "
                f"{rec.get('log_index')}, entry UUID "
                f"{rec.get('rekor_uuid')}, anchor digest "
                f"{str(rec.get('anchor_digest'))[:32]}...")
        elif rec.get("anchor_digest"):
            refs.append(
                f"Witness record: anchor digest "
                f"{str(rec.get('anchor_digest'))[:32]}..., witness "
                f"hash {str(rec.get('witness_hash'))[:32]}..., "
                f"witnessed {rec.get('witnessed_at')}")
    anchor = report.get("anchor") or {}
    tsa = anchor.get("tsa")
    if isinstance(tsa, dict) and tsa:
        if tsa.get("time") or tsa.get("url"):
            refs.append(f"RFC 3161 trusted timestamp: stamped "
                        f"{tsa.get('time', 'time not recorded')} by "
                        f"{tsa.get('url', 'the anchor TSA')}")
        elif tsa.get("error"):
            refs.append(f"RFC 3161 trusted timestamp: FAILED at "
                        f"anchoring ({str(tsa['error'])[:80]})")
    if anchor.get("signature"):
        refs.append(f"Anchor signature ({anchor.get('sig_alg', 'hmac')}, "
                    f"key {anchor.get('key_id')}): "
                    f"{str(anchor['signature'])[:44]}...")
    return refs


def _markdown_flow(layout: _Layout, markdown: str):
    in_code = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            layout.line(line, font=_F_MONO, size=8.5)
            continue
        if line.startswith("# "):
            layout.line(line[2:].replace("**", ""), font=_F_BOLD,
                        size=19, leading=26)
            layout.space(2)
        elif line.startswith("## "):
            layout.space(8)
            layout.line(line[3:].replace("**", "").upper(), font=_F_BOLD,
                        size=12.5, leading=18)
            layout.space(2)
        elif line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue  # table separator row
            layout.line(" | ".join(cells).replace("`", ""),
                        font=_F_MONO, size=7.5, leading=11)
        elif line.startswith("- "):
            layout.line("- " + line[2:].replace("**", "").replace("`", ""))
        elif line.startswith("  - "):
            layout.line("- " + line[4:].replace("**", "").replace("`", ""),
                        indent=14)
        elif not line.strip():
            layout.space(4)
        else:
            layout.line(line.replace("**", "").replace("`", ""))


def _signature_block(layout: _Layout, report: dict):
    ok = evidence_mod.verified(report)
    anchor = report.get("anchor") or {}
    head = _head_hash(report)
    layout.new_page()
    layout.line("AUDITOR SIGNATURE BLOCK", font=_F_BOLD, size=16,
                leading=22)
    layout.rule()
    layout.line("The undersigned auditor has reviewed this evidence pack "
                "and the record it describes, and records the verdict "
                "below. The printed values are the cross-check: they must "
                "match an independent verification run before signing.")
    layout.space(6)
    if not ok:
        layout.line("NOT VERIFIED -- DO NOT SIGN AS VERIFIED",
                    font=_F_BOLD, size=13, leading=19,
                    color=(0.8, 0.05, 0.05))
        layout.space(4)
    layout.line(f"Verification verdict: "
                f"{'VERIFIED' if ok else 'NOT VERIFIED'}",
                font=_F_BOLD, size=11)
    layout.line(f"Generated: {report.get('generated_at', '')}")
    layout.line(f"Record head hash: {head or 'unavailable -- chain broken'}",
                font=_F_MONO, size=8.5)
    layout.line(f"Event count: {report.get('event_count', 0)}")
    if anchor:
        layout.line(f"Latest anchor reference: anchor at "
                    f"{anchor.get('event_count')} events, signed head "
                    f"{anchor.get('head')}", font=_F_MONO, size=8.5)
        layout.line(f"Anchor signed: {anchor.get('anchored_at')} "
                    f"({anchor.get('sig_alg', 'hmac')}, key "
                    f"{anchor.get('key_id')})")
        if report.get("signer_status"):
            layout.line(f"Signer: {report['signer_status']}")
    else:
        layout.line("Latest anchor reference: none -- no anchor log "
                    "was supplied for this pack")
    refs = _verification_refs(report)
    layout.space(6)
    layout.line("Independent verification references:", font=_F_BOLD,
                size=11)
    if refs:
        for ref in refs:
            layout.line("- " + ref, font=_F_MONO, size=8.5)
    else:
        layout.line("- None carried in this pack -- cross-check with "
                    "`agenttrace verify` against the store and anchor "
                    "log from the bundle.", font=_F_MONO, size=8.5)
    layout.space(14)
    for label in ("Auditor name", "Organization", "Date"):
        layout.line(f"{label}: " + "_" * 52)
        layout.space(10)
    layout.line("Verdict (accept / accept with findings / reject): "
                + "_" * 22)
    layout.space(10)
    layout.line("Signature: " + "_" * 56)
    layout.space(12)
    layout.line("Signing attests to review of this pack and its printed "
                "cross-check values. It does not extend the pack's "
                "stated limits: verification proves the record is "
                "intact, not that it was complete.", size=9)


def _watermark_ops() -> bytes:
    return (b"q 0.85 0.25 0.25 rg 0.7071 0.7071 -0.7071 0.7071 90 260 Tm "
            b"/F2 52 Tf (NOT VERIFIED) Tj Q")


def _assemble(pages: list[list[bytes]], watermark_first: bool) -> bytes:
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)  # 1-based object number

    # Placeholder order: 1 catalog, 2 pages, 3-5 fonts, then per page
    # (page object, content object) pairs.
    page_obj_nums = []
    content_obj_nums = []
    next_num = 6
    for _ in pages:
        page_obj_nums.append(next_num)
        content_obj_nums.append(next_num + 1)
        next_num += 2

    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding >>")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
        b"/Encoding /WinAnsiEncoding >>")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier "
        b"/Encoding /WinAnsiEncoding >>")
    for i, ops_list in enumerate(pages):
        stream = b"\n".join(ops_list)
        if i == 0 and watermark_first:
            stream = _watermark_ops() + b"\n" + stream
        add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_W} "
            f"{_PAGE_H}] /Resources << /Font << /F1 3 0 R /F2 4 0 R "
            f"/F3 5 0 R >> >> /Contents {content_obj_nums[i]} 0 R >>"
            .encode())
        add(b"<< /Length " + str(len(stream)).encode()
            + b" >>\nstream\n" + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF").encode()
    return bytes(out)


def render_pdf(report: dict) -> bytes:
    """Render the evidence pack for `report` (from evidence.gather)
    as a signable, multi-page PDF. Pure bytes in, bytes out."""
    ok = evidence_mod.verified(report)
    layout = _Layout()
    if not ok:
        layout.line("NOT VERIFIED", font=_F_BOLD, size=24, leading=32,
                    color=(0.8, 0.05, 0.05))
        layout.line("At least one verification check failed for this "
                    "record. The failure is named in this pack. Do not "
                    "rely on this record, and do not sign this pack as "
                    "verified.", font=_F_BOLD, size=11)
        layout.space(6)
    _markdown_flow(layout, evidence_mod.render_markdown(report))
    _signature_block(layout, report)
    return _assemble(layout.pages, watermark_first=not ok)
