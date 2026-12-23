"""Pure helpers for realized grid cost history.

No Home Assistant imports — unit-tested directly (tests/test_cost_history.py).

Each 15-minute slot's realized cost is derived from metered import/export
energy counters and the slot's buy/sell prices:

    bill   = import_kwh * buy_price   (what the grid bills)
    refund = export_kwh * sell_price  (what the grid refunds for feed-in)
    net    = bill - refund            (signed: negative = net refund/profit)

The cost is signed so that a slot where feed-in exceeds purchase records a
negative value (a refund), and the day total sums correctly.
"""

from __future__ import annotations

from datetime import datetime, timedelta

SLOTS_PER_DAY = 96
SLOT_DURATION_HOURS = 0.25

# Rolling retention — 60 days at 96 slots/day = 5760 records.
_HISTORY_MAX_AGE_DAYS = 60
_HISTORY_MAX_RECORDS = SLOTS_PER_DAY * _HISTORY_MAX_AGE_DAYS


def local_slot_index(now: datetime) -> int:
    """Local 15-minute slot index (0..95) for a tz-aware datetime."""
    return min(SLOTS_PER_DAY - 1, now.hour * 4 + now.minute // 15)


def slot_cost(
    import_kwh: float, export_kwh: float, buy: float, sell: float
) -> dict[str, float]:
    """Cost of one 15-minute slot from metered import/export energy.

    Returns ``{bill, refund, net}`` rounded to 4 decimals. ``net`` is signed.
    """
    bill = round(import_kwh * buy, 4)
    refund = round(export_kwh * sell, 4)
    return {
        "bill": bill,
        "refund": refund,
        "net": round(bill - refund, 4),
    }


def prune_history(history: list[dict], now: datetime) -> list[dict]:
    """Drop records older than the retention window and cap the list."""
    cutoff = (now - timedelta(days=_HISTORY_MAX_AGE_DAYS)).isoformat()
    return [r for r in history if r.get("ts", "") >= cutoff][-_HISTORY_MAX_RECORDS:]


def today_records(history: list[dict] | None, today: datetime.date) -> list[dict]:
    """Records whose timestamp falls on ``today`` (local date)."""
    if not history:
        return []
    out: list[dict] = []
    for r in history:
        ts = r.get("ts")
        if not ts:
            continue
        try:
            # isoformat(timespec="seconds") → "2026-08-25T13:45:00[+02:00]"
            parsed = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            continue
        if parsed.date() == today:
            out.append(r)
    return out


def day_totals(records: list[dict]) -> dict[str, float]:
    """Sum bill/refund/net over a set of slot records."""
    net = sum(r.get("net", 0.0) for r in records)
    buy = sum(r.get("bill", 0.0) for r in records)
    sell = sum(r.get("refund", 0.0) for r in records)
    return {
        "net": round(net, 4),
        "buy": round(buy, 4),
        "sell": round(sell, 4),
    }


def compact_records(records: list[dict]) -> list[dict]:
    """Bounded, compact per-slot records for a sensor attribute.

    The full record set is far too heavy to serialize wholesale into a single
    HA sensor attribute: a full day's 96 slots (each with ts/slot/buy/sell/
    import_kwh/export_kwh/bill/refund/net) lands at ~15 KB, right at the
    recorder's 16384-byte per-attribute cap, so even a single duplicate slot
    drops the attribute (and its cost history) from long-term statistics.

    Returns a copy compacted to the 7 chart keys and bounded to the most
    recent SLOTS_PER_DAY records, so the serialized attribute stays under the
    recorder's 16384-byte per-attribute cap.
    """
    if not records:
        return []
    keep = (
        "ts",
        "slot",
        "buy",
        "sell",
        "import_kwh",
        "export_kwh",
        "net",
    )
    return [
        {k: r[k] for k in keep if k in r}
        for r in records[-SLOTS_PER_DAY:]
    ]


__all__ = [
    "SLOTS_PER_DAY",
    "SLOT_DURATION_HOURS",
    "local_slot_index",
    "slot_cost",
    "prune_history",
    "today_records",
    "day_totals",
    "compact_records",
]


def battery_saving(
    import_kwh: float,
    export_kwh: float,
    battery_in_kwh: float,
    battery_out_kwh: float,
    buy: float,
    sell: float,
) -> dict[str, float]:
    """What one slot's grid energy would have cost without the battery.

    The house load and the solar are the same with or without the battery,
    so without it the grid would have carried the battery's net flow too:
    ``battery = out - in`` (AC kWh, positive = the battery supplied energy).

    - Battery supplied energy: without it, the export it caused disappears
      first, and the rest is bought from the grid.
    - Battery took energy: without it, that energy would not have been
      bought first, and the rest (solar surplus) would have been exported.

    Returns ``{import_cf, export_cf, cost_cf, saving}``; ``saving`` is the
    counterfactual cost minus the actual cost (positive = the battery saved
    money). No wear cost is deducted: the battery's price is accounted for
    once, as the investment the savings are compared against.
    """
    battery = battery_out_kwh - battery_in_kwh
    if battery >= 0:
        export_drop = min(export_kwh, battery)
        export_cf = export_kwh - export_drop
        import_cf = import_kwh + (battery - export_drop)
    else:
        taken = -battery
        import_drop = min(import_kwh, taken)
        import_cf = import_kwh - import_drop
        export_cf = export_kwh + (taken - import_drop)
    cost = import_kwh * buy - export_kwh * sell
    cost_cf = import_cf * buy - export_cf * sell
    return {
        "import_cf": round(import_cf, 4),
        "export_cf": round(export_cf, 4),
        "cost_cf": round(cost_cf, 4),
        "saving": round(cost_cf - cost, 4),
    }


def savings_over_days(history: list[dict] | None, now: datetime, days: int) -> tuple[float, float]:
    """Sum of slot savings in the last ``days`` days, and the days covered.

    Only records that carry a ``saving`` count. The covered span runs from
    the oldest such record in the window to ``now``, so a short history gives
    an honest (shorter) span instead of being divided by ``days``.
    """
    if not history:
        return 0.0, 0.0
    cutoff = (now - timedelta(days=days)).isoformat()
    total = 0.0
    oldest: str | None = None
    for r in history:
        if r.get("saving") is None or r.get("ts", "") < cutoff:
            continue
        total += r["saving"]
        if oldest is None or r["ts"] < oldest:
            oldest = r["ts"]
    if oldest is None:
        return 0.0, 0.0
    span = (now - datetime.fromisoformat(oldest)).total_seconds() / 86400
    return round(total, 4), round(max(span, 0.0), 3)
