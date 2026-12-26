# Who signed this record?

`Anchor OK` means the record agrees with its signatures. It does not
mean the right person signed. An Ed25519 anchor carries its own public
key, so someone who rewrites a record, rebuilds every hash and re-signs
every anchor with a **new** key produces files that agree with each
other perfectly. Checking them needs no secret, and that is exactly why
a passing check says nothing about the signer.

To check the signer, tell the verifier which key you require:

```bash
agenttrace verify --store store.jsonl --anchors anchors.jsonl \
    --require-key KEY_ID
```

| Output | Meaning | Exit |
|---|---|---|
| `Signer OK` | Every anchor is signed by a key you required. | 0 |
| `Signer NOT AUTHENTICATED` | You did not say which key to require. The record is consistent; its author is unchecked. | 0 |
| `Signer MISMATCH` | The signatures are valid but another key made them. Not damage: a different signer. | 4 |
| `Anchor FAILED` | Ordinary damage: something was altered after signing. | 1 |

`--require-key` takes a 16-character key id or the full public key
(base64 or 64 hex). The full key is the stronger choice, because a key
id is only the first 64 bits of the key's hash. Repeat the flag to
accept an old and a new key after a rotation: every anchor in the log must
be signed by a key you listed. `--require-key-id` is the same flag. Set
`AGENTTRACE_REQUIRE_KEY` (comma-separated) to require a key everywhere:
`verify`, `witness`, `evidence`, `bundle`, `questionnaire`, `prove`,
`export-siem` and the dashboard all honour it. The TypeScript verifier
takes the same values as `--key-id`.

One thing this cannot catch: an **older genuine copy**. If the newest
events and anchors were cut off, what remains was still signed by the
right key. Look at the `anchored` date, and compare the event count with
the operator's published witness log or Rekor entries.

**The key must reach you by another route** than the files: the
operator's website, a contract, a phone call. A key read out of the
record you are checking proves nothing.

## The maintainer's key

Records signed by this project's maintainer use this key:

| | |
|---|---|
| Key id | `ca63fca17234f85f` |
| Public key (base64) | `+GPSXsVShfWqXLHkGP2A8obOP+VTQSpKUZya3HdeKuc=` |

It signed the production anchor in the public Rekor log (below) and the
record in [`conformance/`](../conformance/README.md). The nightly drill's anchor
log, `ci/chain-anchors.jsonl`, is **not** signed by it: that log uses
HMAC under a separate CI secret (key id `5c465163df895e4b`), so only the
holder of that secret can check it.

### Check it against a witness the maintainer does not control

One production anchor is in Sigstore's public Rekor log at index
4430772253, accepted on 2026-12-16 UTC. The entry holds the public key
that signed it:

```bash
curl -s 'https://rekor.sigstore.dev/api/v1/log/entries?logIndex=4430772253' |
python3 -c '
import base64, hashlib, json, sys
entry = next(iter(json.load(sys.stdin).values()))
spec = json.loads(base64.b64decode(entry["body"]))["spec"]
pem = base64.b64decode(spec["signature"]["publicKey"]["content"]).decode()
raw = base64.b64decode("".join(pem.splitlines()[1:-1]))[-32:]
print(hashlib.sha256(raw).hexdigest()[:16], base64.b64encode(raw).decode())'
```

What this shows: that key existed and signed an AgentTrace anchor by
that date, and nobody here can edit or remove the entry. A key invented
later to re-sign an altered record cannot match it. What it does not
show: whose key it is. Rekor accepts anyone's signature, so that link
rests on this page and on whatever the maintainer tells you directly.
