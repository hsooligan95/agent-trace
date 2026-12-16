# Per-decision cost sealing — spec

## Problem

Producers can already drop cost figures inside span payloads, and
the evidence pack sums what it finds. Chargeback needs more: a
first-class cost record type (not a field someone happened to
emit), optionally bound to the decision that caused the spend, and
per-customer totals that are *sealed* — committed into the signed
record so a total quoted to a customer can be re-derived and
checked, not just asserted.

## Design

`agenttrace/costing.py`:

- **Cost events** — ordinary chained events, `type="cost_record"`,
  payload: `customer` (required), `amount_usd` (decimal STRING —
  money never travels as a float; sums use `Decimal` and are
  exact), `currency` ("USD"), optional `decision_seq` (the seq of
  the decision record this spend belongs to), `trace_id` of the
  work, `model`, `input_tokens`, `output_tokens`, `note`.
  `record_cost(store, ...)` validates: customer non-empty, amount a
  valid non-negative decimal.
- **Totals** — `customer_totals(events, upto_seq=None)` sums cost
  events per customer with `Decimal`, returning string totals.
- **Sealing** — `seal_totals(store)` appends a `cost_seal` event
  (trace_id "attest", like other attestations) whose payload is:
  the totals per customer, the cost-event count, the seq it seals
  through, the head hash it seals, and a Merkle root over the cost
  events' hashes — so the seal commits to WHICH cost events the
  totals came from, not just the sums. The seal is signed at the
  next anchor like every other event.
- **Verification** — `verify_seal(events, seal_seq=None)` recomputes
  totals + Merkle root from the cost events at or before the sealed
  head and compares; any drift (a cost event edited, added
  retroactively below the seal, or a total altered) is named.

## Surface

- CLI: `agenttrace cost record --customer C --amount 1.25
  [--decision-seq N] [--model M] [--note ...]`;
  `agenttrace cost totals [--customer C]`;
  `agenttrace cost seal`; `agenttrace cost verify`.
- The evidence pack gains a sealed-cost section when cost records
  exist: per-customer totals and the latest seal's status.

## Honest limits

A seal proves the totals match the cost events in the record at
seal time. It cannot prove a producer reported its costs honestly
or completely — the same completeness bound as the whole record.
Amounts are USD-denominated strings; currency conversion is out of
scope.
