"""Per-decision cost records and sealed per-customer totals.

Cost figures dropped inside span payloads are assertions. A
``cost_record`` is a first-class chained event: the amount travels as
a decimal STRING (money never travels as a float), sums are computed
with ``Decimal`` and are exact, and a record may be bound to the
decision that caused the spend via ``decision_seq``.

``seal_totals`` appends a ``cost_seal`` event (an attestation, like
the ones in attest.py) committing to the per-customer totals, the
cost-event count, the seq and head hash it seals through, and a
Merkle root over the cost events' hashes — so the seal commits to
WHICH cost events the totals came from, not just the sums.
``verify_seal`` re-derives all of it from the sealed prefix and names
any drift.

Honest limit (same as the spec): a seal proves the totals match the
cost events in the record at seal time. It cannot prove a producer
reported its costs honestly or completely.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from . import merkle
from . import store as store_mod
from .schema import new_event

CURRENCY = "USD"
# docs/FORMAT.md §10. The exponent cap keeps an exact sum finite in size.
_AMOUNT_RE = re.compile(r"[+-]?[0-9]+(\.[0-9]*)?([eE][+-]?[0-9]+)?")
_MAX_SCALE = 1000


class CostRecordError(ValueError):
    """A stored cost_record whose amount the format does not allow."""

    def __init__(self, seq, detail):
        super().__init__(f"cost record at seq {seq} is unusable: {detail}")
        self.seq = seq


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_amount(amount_usd) -> Decimal:
    """Parse an amount into a Decimal, or raise ValueError.

    Only str / int / Decimal are accepted — a float is rejected
    outright, because a float amount has already lost exactness
    before it reaches the record.
    """
    if isinstance(amount_usd, bool) or isinstance(amount_usd, float):
        raise ValueError(
            f"amount_usd must be a decimal string, int, or Decimal, "
            f"got {type(amount_usd).__name__}")
    if not isinstance(amount_usd, (str, int, Decimal)):
        raise ValueError(
            f"amount_usd must be a decimal string, int, or Decimal, "
            f"got {type(amount_usd).__name__}")
    try:
        amount = Decimal(amount_usd)
    except InvalidOperation:
        raise ValueError(
            f"amount_usd {amount_usd!r} is not a valid decimal") from None
    if not amount.is_finite():
        raise ValueError(f"amount_usd {amount_usd!r} is not finite")
    if isinstance(amount_usd, str) and \
            not _AMOUNT_RE.fullmatch(amount_usd.strip()):
        raise ValueError(f"amount_usd {amount_usd!r} is not a plain decimal")
    if abs(amount.as_tuple().exponent) > _MAX_SCALE:
        raise ValueError(f"amount_usd {amount_usd!r} exponent is out of range")
    if amount < 0:
        raise ValueError(f"amount_usd must be >= 0, got {amount_usd!r}")
    return amount


def record_cost(store_path, *, customer, amount_usd, decision_seq=None,
                trace_id="cost", model=None, input_tokens=None,
                output_tokens=None, note="") -> dict:
    """Append one cost_record event; return the event AS STORED
    (with its seq / prev_hash / hash assigned by the store)."""
    if not isinstance(customer, str) or not customer.strip():
        raise ValueError("customer must be a non-empty string")
    amount = _validate_amount(amount_usd)
    payload = {
        "customer": customer,
        "amount_usd": str(amount),
        "currency": CURRENCY,
    }
    if decision_seq is not None:
        payload["decision_seq"] = decision_seq
    if model is not None:
        payload["model"] = model
    if input_tokens is not None:
        payload["input_tokens"] = input_tokens
    if output_tokens is not None:
        payload["output_tokens"] = output_tokens
    if note:
        payload["note"] = note
    event = new_event(trace_id=trace_id, ts=_now(), source="agenttrace",
                      agent="agenttrace-cli", type="cost_record",
                      payload=payload)
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]


def _cost_events(events, upto_seq=None) -> list[dict]:
    return [e for e in events
            if e.get("type") == "cost_record"
            and (upto_seq is None or e.get("seq", 0) <= upto_seq)]


def customer_totals(events, upto_seq=None) -> dict:
    """Sum cost events per customer with Decimal (exact).

    Returns {customer: {"total_usd": str, "events": int,
    "decision_seqs": sorted list}} over cost_record events with
    seq <= upto_seq when upto_seq is given.

    Stored amounts must meet the same rule the producer enforces
    (docs/FORMAT.md §10): one negative line would quietly shrink a
    customer's total, so it raises CostRecordError naming the seq.
    """
    totals: dict[str, dict] = {}
    for e in _cost_events(events, upto_seq):
        payload = e.get("payload", {})
        customer = payload.get("customer")
        slot = totals.setdefault(
            customer, {"total": Decimal(0), "events": 0,
                       "decision_seqs": []})
        try:
            amount = _validate_amount(payload.get("amount_usd"))
        except ValueError as exc:
            raise CostRecordError(e.get("seq"), exc) from None
        with localcontext() as ctx:
            # the default 28 digits would round; totals are exact
            ctx.prec = len(slot["total"].as_tuple().digits) + \
                len(amount.as_tuple().digits) + 2 * _MAX_SCALE + 2
            slot["total"] += amount
        slot["events"] += 1
        if "decision_seq" in payload:
            slot["decision_seqs"].append(payload["decision_seq"])
    return {
        customer: {
            "total_usd": str(slot["total"]),
            "events": slot["events"],
            "decision_seqs": sorted(slot["decision_seqs"]),
        }
        for customer, slot in totals.items()
    }


def _load_or_empty(store_path) -> list[dict]:
    path = Path(store_path)
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return []
    return store_mod.load_events(path)


def seal_totals(store_path) -> dict:
    """Append a cost_seal event committing to the current totals.

    The seal covers every event already in the store: it records the
    seq and hash of the current head, the per-customer totals, the
    cost-event count, and a Merkle root over the cost events' hashes
    in seq order (None when there are no cost events). Returns the
    seal event AS STORED.
    """
    events = _load_or_empty(store_path)
    totals = customer_totals(events)
    costs = _cost_events(events)
    if events:
        sealed_through_seq = events[-1]["seq"]
        sealed_head = events[-1]["hash"]
    else:
        sealed_through_seq = 0
        sealed_head = store_mod.GENESIS
    payload = {
        "totals": {c: t["total_usd"] for c, t in totals.items()},
        "cost_events": len(costs),
        "sealed_through_seq": sealed_through_seq,
        "sealed_head": sealed_head,
        "merkle_root": (merkle.root([e["hash"] for e in costs])
                        if costs else None),
    }
    event = new_event(trace_id="attest", ts=_now(), source="agenttrace",
                      agent="agenttrace-cli", type="cost_seal",
                      payload=payload)
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]


def verify_seal(events, seal_seq=None) -> tuple[bool, str]:
    """Re-derive a cost seal from the events at or below its head.

    Finds the latest cost_seal event (or the one at ``seal_seq``),
    recomputes the totals, cost-event count, and Merkle root from the
    cost events with seq <= the seal's sealed_through_seq, and checks
    that the event at sealed_through_seq carries the sealed head
    hash. Returns (True, summary) or (False, detail naming the
    drift).
    """
    seals = [e for e in events if e.get("type") == "cost_seal"]
    if seal_seq is not None:
        seals = [e for e in seals if e.get("seq") == seal_seq]
        if not seals:
            return False, f"no cost seal at seq {seal_seq} in this record"
    if not seals:
        return False, "no cost seal in this record"
    seal = max(seals, key=lambda e: e.get("seq", 0))
    payload = seal.get("payload", {})
    through = payload.get("sealed_through_seq")

    by_seq = {e.get("seq"): e for e in events}
    if through == 0:
        if payload.get("sealed_head") != store_mod.GENESIS:
            return False, (
                f"sealed head drift: seal of an empty prefix claims head "
                f"{payload.get('sealed_head')!r}, expected the genesis "
                f"hash {store_mod.GENESIS!r}")
    else:
        head_event = by_seq.get(through)
        if head_event is None:
            return False, (
                f"sealed head drift: no event at sealed_through_seq "
                f"{through} in this record")
        if head_event.get("hash") != payload.get("sealed_head"):
            return False, (
                f"sealed head drift: event at seq {through} has hash "
                f"{head_event.get('hash')!r}, seal claims "
                f"{payload.get('sealed_head')!r}")

    prefix = [e for e in events if e.get("seq", 0) <= through]
    costs = _cost_events(prefix)
    if len(costs) != payload.get("cost_events"):
        return False, (
            f"cost event count drift: seal claims "
            f"{payload.get('cost_events')}, recomputed {len(costs)} "
            f"at or below seq {through}")

    try:
        recomputed = {c: t["total_usd"]
                      for c, t in customer_totals(prefix).items()}
    except CostRecordError as exc:
        return False, str(exc)
    sealed_totals = payload.get("totals", {})
    for customer in sorted(set(sealed_totals) | set(recomputed)):
        if customer not in recomputed:
            return False, (
                f"total drift for customer {customer!r}: seal claims "
                f"{sealed_totals[customer]!r} but no cost events for "
                f"this customer exist at or below seq {through}")
        if customer not in sealed_totals:
            return False, (
                f"total drift for customer {customer!r}: recomputed "
                f"{recomputed[customer]!r} from cost events at or below "
                f"seq {through} but the seal has no total for this "
                f"customer")
        if sealed_totals[customer] != recomputed[customer]:
            return False, (
                f"total drift for customer {customer!r}: seal claims "
                f"{sealed_totals[customer]!r}, recomputed "
                f"{recomputed[customer]!r}")

    root = (merkle.root([e["hash"] for e in
                         sorted(costs, key=lambda e: e.get("seq", 0))])
            if costs else None)
    if root != payload.get("merkle_root"):
        return False, (
            f"merkle root drift: seal claims "
            f"{payload.get('merkle_root')!r}, recomputed {root!r} over "
            f"the cost events at or below seq {through}")

    return True, (
        f"cost seal at seq {seal.get('seq')} verified: "
        f"{len(costs)} cost events, totals match through seq {through}")
