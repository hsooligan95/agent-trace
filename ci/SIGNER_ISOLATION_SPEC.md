# Spec — Signer isolation, measured and recorded in anchors

Status: build (Cycle 5, lane 2, 2026-12-15).
Peer shape: Tracekit records a signer-isolation value
(`same-user` / `separate-user` / `remote`) in its bundles, assigned
by its separate signer process, and its verify prints
"NOT PROOF AGAINST THE AGENT" when the agent can reach the key.
AgentTrace has no separate signer process: `anchor_store()` signs
in the operator's own process. The differentiated equivalent is
therefore not a *declared* isolation level but a *measured* one:
at anchor time the anchoring code inspects the real signing
environment, records the raw measurements, and derives a grade
from them with a rubric published in code
(`agenttrace/signer_isolation.py`). Nothing about the grade is
self-declared by the operator; every input is read from the
operating system at the moment of signing.

## What is measured

`signer_isolation.measure()` runs inside the anchoring process and
records exactly these facts (anything not detectable is recorded
as `null` / `"unknown"`, never assumed favourable):

| field | how it is measured |
|---|---|
| `key_class` | `hmac-shared-secret` when the anchor signs with the HMAC secret; `ed25519-private-key-file` when it signs with an Ed25519 private key; else `unknown` |
| `key_source` | `env` when the HMAC secret came from `AGENTTRACE_SIGNING_KEY`; `file` when key material was loaded from a key file; `injected-object` when a private-key object was handed to `anchor_store()` with no path; `remote` is reserved (see rubric) |
| `key_path` | the key file's path when `key_source` is `file`, else `null` |
| `key_file_mode` | octal mode bits of the key file (e.g. `"0600"`), `null` when there is no key file or it cannot be stat'ed |
| `key_file_world_readable` / `key_file_group_readable` | booleans from those mode bits; `null` when unknown |
| `key_file_owner_uid` / `key_file_gid` | from `stat`, `null` when unknown |
| `process_euid` / `process_gids` | `os.geteuid()` and the group set of the anchoring process (so the rubric's group-readable check is itself a recorded measurement, not a verifier-side guess) |
| `key_owner_is_process_user` | `key_file_owner_uid == process_euid`; `null` when the owner is unknown |
| `producer_roots` | the concrete reachability roots checked: the anchoring process's home directory and current working directory (producers in every current AgentTrace deployment run as the same user, from under the same home/workspace, and write the store there) |
| `key_under_producer_roots` | whether the resolved key path lies under any producer root; `null` when there is no key path |
| `signing_process` | always `"same-process"` today: `anchor_store()` itself signs; there is no separate signer invocation to detect. Recorded so a future separate signer can record a different measured value |

## The rubric (in code, `signer_isolation.grade()`)

Grades, weakest to strongest: `co-located`, `separated-user`,
`remote`, plus `unknown` when the measurements cannot support any
of them.

- **`co-located`** — the honest grade for a same-user dev setup.
  Assigned when ANY measured fact shows the producing environment
  can reach the key:
  - the key came from the environment (`key_source == "env"` —
    whoever runs a producer with that environment can sign), or
  - the key file's owner IS the anchoring process's user, or
  - the key path lies under a producer root, or
  - the key file is world-readable, or group-readable by a group
    the anchoring process belongs to.
- **`separated-user`** — assigned only when ALL of these measured
  facts hold: key material is a file (`key_source == "file"`),
  its owner differs from the anchoring process's user, it is not
  under any producer root, and it is neither world-readable nor
  group-readable by a group the process belongs to.
- **`remote`** — reserved for a signer holding no local key
  material (`key_source == "remote"`). No current code path
  produces it: `anchor_store()` always signs locally. The rubric
  recognises the value so a future remote-signer client grades
  honestly instead of being forced into a local category.
- **`unknown`** — anything else (e.g. an injected key object with
  no path and no measurable facts). Never upgraded by assumption.

Sanity anchor: Andrew's current dev setup (key file mode 600 in
`~/.agenttrace/`, owned by the same user that runs the producers,
under that user's home) MUST grade `co-located`. A rubric that
grades it higher is wrong by construction; the test suite pins
this against a real same-user temporary key.

## Anchor field format

Opt-in: `anchor_store(..., grade_signer_isolation=True)` (CLI:
`agenttrace anchor --signer-isolation`). When enabled, the entry
gains one field, set BEFORE signing:

```json
"signer_isolation": {
  "grade": "co-located",
  "measurements": { ...the table above... }
}
```

## Compatibility argument

- The field is INSIDE the signed payload for new anchors:
  `_signature_payload()` excludes only `signature` and `tsa`, so
  the anchor signature covers `signer_isolation`. Editing the
  recorded grade (or any measurement) in a graded anchor breaks
  its signature and fails `verify_anchor_log()` — pinned by test.
- Old anchors (v1/v2/v3 without the field) are byte-identical to
  before: the field is only added when the opt-in is passed, the
  payload construction is unchanged, and their signatures verify
  exactly as they did. Existing stores (Roth, swarm) and existing
  anchor logs verify unchanged — pinned by tests over the repo's
  existing fixtures and by re-verifying the real Roth log copy.
- Default is OFF in `anchor_store()`, so every existing caller
  (nightly drill, swarm cron, setup flows) produces byte-identical
  entries until it opts in.
- The witness log digests the canonical anchor entry, so a graded
  anchor's witness digest covers the grade as well; ungraded
  anchors are unaffected.

## Verify surface

`agenttrace verify --anchors ...`, when the latest anchor FOR THE
STORE'S HEAD carries the field, prints after the Anchor OK line.
(Latest-for-the-head, not merely the matched anchor: a head first
anchored ungraded and later re-anchored with grading surfaces the
graded record — the Roth proof case.)

```
Signer isolation (recorded measurement at anchor time): grade co-located — the signing key was reachable from the producing environment when this anchor was taken. A low grade is a property of the setup that produced the anchor, not a failure of the record.
```

Anchors without the field print nothing extra (they predate the
measurement; absence is not graded retroactively).

## Honest limits

- The grade attests the environment **as measured by the
  anchoring code at anchor time**, nothing more. A determined
  same-user attacker who controls the anchoring process can forge
  the measurements before they are signed — the signature proves
  the measurements were not altered AFTER signing, not that the
  machine was honest when they were taken. This is the same class
  of limit Tracekit states for its dev mode.
- `producer_roots` is a concrete, stated approximation (home +
  working directory), not a proof of unreachability: a key outside
  those roots can still be reachable by other paths, which is why
  `separated-user` additionally requires a different owner and
  non-readable permission bits, and why no grade here is worded
  as "proof against the agent".
- Process separation is not claimed: signing today happens in the
  anchoring process itself (`signing_process: "same-process"` is
  part of the record), so even a `separated-user` grade means
  "key held by a different OS user", not "signed by an independent
  service". Only a future remote signer earns `remote`.
