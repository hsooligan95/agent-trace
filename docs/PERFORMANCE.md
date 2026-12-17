# AgentTrace performance — measured, at two store sizes

Status: measured (Cycle 6, 2026-12-16). Every number below was
measured on the project's development VM, 2026-12-16 (Linux x86_64,
4 vCPUs on an AMD EPYC 9D25 host, 8 GB RAM, Python 3.12.3). These
numbers describe **this machine and these two store sizes only**.
Nothing here is extrapolated to larger stores or other hardware.

## The two stores

| Store | Events | Bytes | What it is |
|---|---:|---:|---|
| baseline | 1,982 | 959,554 | an unmodified copy of the production swarm pilot store |
| scale | 50,000 | 24,307,215 | the baseline's events, amplified (see disclosure) |

**Derivation disclosure.** The 50,000-event store does **not**
contain 50,000 distinct production events. It was built by cycling
through the 1,982 real production events in their original order
until 50,000 was reached, reusing each event's payload as-is. Only
the store-managed fields (`seq`, `prev_hash`, `hash`) were
regenerated — by the repo's own machinery
(`agenttrace.store.append_events`, one call), so the result is a
fresh, valid hash chain: `agenttrace verify` passes it cleanly
("Chain OK — 50000 events, every hash verified"). The production
store itself was opened read-only and never modified (its SHA-256
was taken before and after the work and did not change). The build
script is kept with the measurement record
(`build_scale_store.py`, cycle-6 scale lane).

What this measures honestly: the cost of the chain machinery
(parsing, schema validation, hashing, Merkle trees, rendering) as a
function of event count. What it does not measure: performance on
50,000 *distinct* events with different payload shapes or sizes —
payload mix affects parse and hash cost, and the amplified store's
mix is the production store's mix repeated.

## Method

Each operation is a CLI invocation (`python -m agenttrace.cli …`)
timed wall-clock with `time.perf_counter` around the subprocess, so
interpreter start-up (~0.12 s on this machine) is included in every
number — that is what a user at a terminal pays. Three runs per
operation per store; the table gives the median, with the full range
in parentheses. Anchoring used a scratch Ed25519 key created for
these measurements (the same key setup the repo's tests use);
`anchor` runs each signed to a fresh anchor log. `prove` targets a
mid-store event (seq 991 of 1,982; seq 25,000 of 50,000), and
`prove --check` was timed separately on the generated proof file.
`evidence` is the Markdown pack written to a file, against the
store's anchor log.

## Results (seconds, median of 3, range in parentheses)

| Operation | 1,982 events | 50,000 events | Growth (×25.2 events) |
|---|---:|---:|---:|
| `verify` | 0.158 (0.154–0.162) | 1.796 (1.663–1.940) | ×11.4 |
| `anchor` (Ed25519) | 0.213 (0.206–0.275) | 3.965 (3.346–4.010) | ×18.6 |
| `prove` (generate, mid-store) | 0.133 (0.132–0.136) | 1.390 (0.969–1.977) | ×10.5 |
| `prove --check` | 0.124 (0.112–0.160) | 0.183 (0.162–0.220) | ×1.5 |
| `evidence` (Markdown pack) | 0.368 (0.337–0.399) | 6.678 (5.979–7.126) † | — † |

† The `evidence` row's 50k figure was re-measured after the
hotspot fix described below landed (same method, same machine,
later the same day); the other rows are the original measurement.
Before the fix, 50k `evidence` measured 10.659 (9.876–11.309).

Reading the table:

- `verify` is a single linear pass (parse + schema-validate +
  re-hash per event, ≈33 µs/event of work once start-up is excluded
  at the 50k size). Its wall-clock growth looks sub-linear only
  because the small store's number is mostly interpreter start-up.
- `anchor` does about two passes (verify + load inside
  `store_head`, then a second load to collect hashes for the Merkle
  root) plus the O(n) Merkle tree. Linear.
- `prove` generation loads the store and rebuilds the Merkle tree
  up to the covering anchor: linear in store size. `prove --check`
  touches only the proof file — O(log n) siblings plus one signature
  check — and is effectively flat (×1.5 is start-up noise), which is
  the property an assessor verifying one event actually relies on.
- `evidence` is the outlier, and the reason is mundane, not
  algorithmic — see the hotspot note.

## Hotspot: `evidence` re-reads the store seven times

Profiling the 50,000-event `evidence` run (cProfile) shows
350,006 `json.loads` calls — the store is fully read and parsed
**seven times** in one invocation, three of them full re-hash
verifications:

1. `evidence.gather` — `store.verify` (parse + hash)
2. `evidence.gather` — `store.load_events`
3. `anchor.verify_against_anchors` — `store.verify` again
4. `anchor.store_head` (called by 3) — `store.verify` a third time
5. `anchor.store_head` — `store.load_events`
6. `anchor.verify_against_anchors` — `store.load_events` again
7. `cli._record_access` → `accesslog._store_head_and_count` —
   `store.load_events` once more, just to write the access receipt

Every pass is O(n); nothing here is quadratic, and the chain,
anchor, and Merkle code all scale linearly. But the constant factor
was ~7× the necessary work: the events parsed in pass 2 are exactly
what passes 3–6 re-derived from disk.

**Fix applied (cycle 6, same day).** The contained fix was landed:
`evidence.gather` now threads its own verify result and loaded
events through `verify_against_anchors` / `store_head` (new
optional `events=` / `verified=` parameters — default behaviour
for every other caller is unchanged, and the parameters carry the
documented contract that the caller has just verified the chain),
and the access receipt reuses the head/count the evidence run
already computed. Passes 3–6 and the receipt's pass 7 are gone;
what remains is one verify, one load, the anchor-log check, and
rendering. Re-measured with the same method: 50k `evidence`
**6.678 s median (5.979–7.126)**, down from 10.659 s — a ~37%
reduction, less than the profile arithmetic suggested (~3–4 s)
because at 50k events the Markdown rendering itself and the two
remaining full passes are real work. That remainder is the honest
floor of the current design; going below it means streaming
verification/loading, which is a redesign, not a fix, and is not
claimed here.

## Addendum (2026-12-17): the last duplicate parse is gone

The cycle-6 fix left `evidence.gather` itself doing two full
passes — `store.verify` and then `store.load_events` — so one
full parse remained duplicated. A follow-up profile (laptop,
cProfile, 50k store amplified from the conformance record by the
same cycling derivation) counted 100,002 `json.loads` calls per
evidence run before the fix and 50,009 after: one full store
parse plus the anchor/access-log records.

**Fix.** `store.verify_and_load_events` verifies and retains the
validated events in a single pass; on a broken chain it returns
the identical `VerifyResult` and discards the events, so no
caller can inspect unverified content. `evidence.gather` uses
it. A regression test pins the helper's equivalence with the
separate verify + load calls, and the generated pack is
byte-identical to the pre-fix pack except its timestamp.

**Measured effect** (this document's method — CLI wall-clock,
median of 3, anchored configuration — on the development VM,
2026-12-17, against the cycle-6 scale store with a scratch
Ed25519 anchor log): 50k `evidence` **2.217 s before → 1.901 s
after** (−14%). These two numbers are a paired comparison under
identical conditions; they are not comparable to the table
above, which was measured on 2026-12-16 under different machine
load, and the table is left as originally recorded. The
remaining passes — one verify-and-load, the anchor-log check,
rendering — are the floor the cycle-6 note described; the
profile's per-hotspot verdicts agree (every remaining hotspot
is the required single pass or the required rendering work).

## Stated limits

- Two sizes were measured (1,982 and 50,000 events). Growth between
  them is reported as observed ratios only; no claim is made about
  500k or 1M events — among other things, `load_events`-based
  operations hold the whole store in memory (≈24 MB on disk at 50k),
  and memory behaviour at larger sizes was not measured.
- One machine, one payload mix (the production store's, repeated).
  Different hardware, disk, or payload shapes will give different
  numbers.
- Timings include Python interpreter start-up; on the 1,982-event
  store that is the majority of the `verify` and `prove --check`
  numbers.
