"""Window identity and availability, shared by both desktop front ends."""
from __future__ import annotations


LOW_BALANCE = 5.0
SHORT_PLENTIFUL = 50.0
WEEKLY_FOCUS_LIMIT = 15.0


def planned_reset(regular, deadline):
    """Presentation and projections only. History is always keyed by the account
    reset. A window without one has not started: there is nothing to end earlier."""
    return min(regular, deadline) if regular and deadline else regular


def quota_low(value: float | None) -> bool:
    """A small positive balance is actionable, never a reason to hide an icon."""
    return value is not None and 0 < value <= LOW_BALANCE


def quota_depleted(value: float | None) -> bool:
    return value is not None and value <= 0


def percent_number(value: float, digits: int = 0) -> str:
    """Keep a positive balance distinguishable from zero even in small labels."""
    if 0 < value < 0.1:
        return "<0.1"
    if 0 < value < 1:
        digits = 1
    return f"{max(0.0, value):.{digits}f}".removesuffix(".0")


def window_series(provider: str, minutes: int | None, secondary: bool = False) -> str:
    # Codex can switch from 5 h + weekly to weekly only. The primary slot
    # then belongs to a different plan, with a different weekly reset.
    if provider == "codex" and minutes == 10080 and not secondary:
        return "codex:weekly"
    return provider + (":secondary" if secondary else "")


def pool_series(provider: str, pool: dict, window: dict) -> str:
    key = pool.get("key") or pool.get("label") or "unknown"
    period = window.get("window_minutes") or window.get("bucket") or "unknown"
    return f"{provider}:pool:{key}:{period}"


def window_tones(snapshot, now: float, history=None) -> dict[str, str]:
    """Presentation by history key. Never change the samples or availability.

    A weekly cap applies to short periods of its own model only. Empty
    periods keep their actual depletion state and are handled separately.
    """
    if (snapshot is None or getattr(snapshot, "stale", False) or getattr(snapshot, "held", False)
            or getattr(snapshot, "error", None)):
        return {}
    tones = {}

    def classify(rows):
        for key, minutes, left, reset in rows:
            if quota_low(left) and (not reset or reset > now):
                tones[key] = "low"
        short = next((row for row in rows if row[1] == 300), None)
        week = next((row for row in rows if row[1] == 10080), None)
        if not short or not week or short[2] is None or week[2] is None:
            return
        if (short[2] < SHORT_PLENTIFUL or not 0 < week[2] <= WEEKLY_FOCUS_LIMIT
                or any(reset and reset <= now for reset in (short[3], week[3]))):
            return
        # Percentages use different denominators. Without enough aligned
        # samples, only collapse a genuinely low week with a plentiful short window.
        estimate = getattr(history, "week_per_short", None)
        ratio = estimate(short[0], week[0], short[3], week[3], now) if estimate and week[3] else None
        capacity = short[2] * ratio if isinstance(ratio, (int, float)) else LOW_BALANCE
        if week[2] <= capacity + 1e-9:  # include equal consumption despite floating-point rounding
            tones[short[0]] = "muted"

    provider = snapshot.provider
    if getattr(snapshot, "pools", None):
        for pool in snapshot.pools:
            classify([(pool_series(provider, pool, w), w.get("window_minutes"), w.get("remaining_percent"),
                       w.get("resets_at")) for w in pool.get("windows") or (pool,)])
    else:
        classify([(window_series(provider, snapshot.window_minutes), snapshot.window_minutes,
                   snapshot.remaining_percent, snapshot.resets_at),
                  (provider + ":secondary", snapshot.secondary_window_minutes,
                   snapshot.secondary_remaining_percent, snapshot.secondary_resets_at)])
    return tones


def binding_window(pool: dict) -> dict:
    """A pool is limited by its lowest balance. If several windows are
    empty, work can resume only after the *last* of them resets."""
    windows = pool.get("windows") or (pool,)
    known = [w for w in windows if w.get("remaining_percent") is not None]
    empty = [w for w in known if quota_depleted(w["remaining_percent"])]
    if empty:
        return max(empty, key=lambda w: w.get("resets_at") or float("inf"))
    return min(known, key=lambda w: w["remaining_percent"], default=pool)


def exhausted_reset(snapshot) -> tuple[bool, float | None]:
    """Independent pools recover separately. Within a pool every limit applies."""
    pools = getattr(snapshot, "pools", None)
    if pools:
        rows = [binding_window(pool) for pool in pools]
        if any(not quota_depleted(row.get("remaining_percent")) for row in rows):
            return False, None
        stamps = [row.get("resets_at") for row in rows]
        return True, min(stamps) if all(stamps) else None
    stamps = [getattr(snapshot, prefix + "resets_at", None) for prefix in ("", "secondary_")
              if quota_depleted(getattr(snapshot, prefix + "remaining_percent", None))]
    if not stamps:
        return False, None
    return True, max(stamps) if all(stamps) else None
