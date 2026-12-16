# SIEM export of verified anchor events — spec

## Problem

Assessors and security teams do not read JSONL anchor logs; they
read their SIEM. AgentTrace's anchors are exactly the events a SIEM
should see — a signed chain head, taken at a point in time, under a
named key — but only if the export carries the *verification
verdict* with it. An export that forwards anchor records without
checking them would let a rewritten history arrive in the SIEM
looking identical to a verified one. This export therefore verifies
first, exports second, and never hides a failure.

## Design

`agenttrace/siem.py` (stdlib only):

### Events — `anchor_events(store_path, anchors_path)`

One normalized dict per `kind == "anchor"` entry in the anchor log
(failure records and any other kinds are not anchor events and are
not exported):

| field | source |
|---|---|
| `ts` | the entry's `anchored_at` |
| `head` | the entry's signed chain-head hash |
| `event_count` | the entry's signed event count |
| `key_id` | the entry's key fingerprint |
| `sig_alg` | `ed25519` for v3 entries, `hmac` for v1/v2 |
| `environment` | the entry's environment (may be `""`) |
| `trace_ids` | the anchor's scope: `[trace_id]` or its `trace_ids` list |
| `verdict` | `OK` or `FAILED` (see below) |
| `verdict_detail` | why — the failing check, in plain language |

### The verdict — reuse, never reimplement

The verdict comes from the repo's existing verification machinery
(`agenttrace/store.py`, `agenttrace/anchor.py`); this module
contains no cryptography of its own. An anchor's verdict is `OK`
only when ALL of these hold:

1. the store's hash chain verifies (`store.verify`);
2. the anchor's own signature verified as part of
   `anchor.verify_anchor_log` (Ed25519 entries verify with the
   public key in the record; HMAC entries need the signing key,
   resolved exactly as the CLI resolves it — env var, then the
   saved key file; without it an HMAC anchor cannot be `OK`);
3. the store still contains the anchored head: the event at the
   anchor's `event_count` has the anchor's `head` hash and the
   prefix's trace scope equals the anchor's scope (the same prefix
   check `verify_against_anchors` performs).

**Honesty rule.** An anchor that fails any check — broken chain,
bad signature, substituted key, head no longer in the store, log
chaining broken at or before it — is exported with verdict
`FAILED` and the reason in `verdict_detail`. It is never silently
dropped and never marked `OK`. A broken chain fails every anchor
in the export: once the chain beneath the signatures cannot be
checked, no individual anchor can honestly claim `OK`.

### CEF — `to_cef(ev)`

One ArcSight CEF line per event:

```
CEF:0|AgentTrace|AgentTrace|1.0|anchor|<name>|<severity>|<extensions>
```

- signature id is the literal `anchor`; name is `AnchorVerified`
  (verdict `OK`, severity 5) or `AnchorFailed` (verdict `FAILED`,
  severity 9).
- Extensions: `head`, `keyId`, `eventCount`, `verdict`, `sigAlg`.
- Escaping, per the CEF standard: header fields escape `\` as
  `\\` and `|` as `\|` (CR/LF are stripped — a header field may
  never contain a raw newline); extension values escape `\` as
  `\\`, `=` as `\=`, newline as the two characters `\n`, CR as
  `\r`.

### Splunk HEC — `to_hec(ev)`

```json
{"time": <epoch float>, "host": <this host>, "source": "agenttrace",
 "sourcetype": "agenttrace:anchor",
 "event": {"ts": ..., "head": ..., "event_count": ..., "key_id": ...,
           "sig_alg": ..., "environment": ..., "trace_ids": [...],
           "verdict": ..., "verdict_detail": ...}}
```

`time` is the anchor's `anchored_at` converted to epoch seconds.

### Export — `export_siem(store_path, anchors_path, fmt, out=None, webhook=None)`

- `fmt` is `"cef"` or `"hec"` (anything else is a `ValueError`).
  CEF output is one line per event; HEC output is one JSON object
  per line (the HEC newline-delimited form).
- With `out`, the rendered lines are written to that file. Without
  it, they are returned in the summary under `"lines"` — one or the
  other, never both silently.
- Returns a summary dict: `{"exported": N, "verdicts":
  {"OK": x, "FAILED": y}, ...}`. Exporting FAILED events is not an
  error; the counts say so plainly.
- Webhook: when `webhook` is set, the events are additionally
  POSTed to that URL as one HEC payload (newline-delimited HEC
  JSON, `Content-Type: application/json`) via `urllib.request` —
  regardless of `fmt`, because a webhook receiver is a HEC
  endpoint. An HTTP error or transport failure raises a clean
  `RuntimeError` naming the URL and the failure; the local export
  (file/`lines`) has already happened and is not rolled back.

## Honest limits

The verdict is only as strong as the verification behind it: HMAC
anchors exported from a machine without the signing key read
`FAILED` with the reason stated, not `OK` on trust. The export
proves what verification found at export time; it does not make
the SIEM itself tamper-evident.
