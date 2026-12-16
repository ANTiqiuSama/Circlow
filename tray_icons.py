"""Tray / menu-bar icon state shared by the Windows tray and the macOS menu bar:
which ring, countdown or TPS disc a source shows, and why its figures are old.
Pure functions of a QuotaSnapshot; no platform UI here."""
from __future__ import annotations

import math
import re
import time
from datetime import datetime

from PIL import Image

from icon_art import live_icon, ring_icon, waiting_icon, window_shade
from quota_sources import QuotaSnapshot


PACED_PROVIDERS = {"mimo"}


def pace_marker(snapshot: QuotaSnapshot, now: float | None = None) -> float | None:
    """For pooled plans (MiMo): where the binding ring should end if Credits
    were spent evenly - the share of its window that is still ahead."""
    if snapshot.provider not in PACED_PROVIDERS or snapshot.display_remaining is None:
        return None
    now = now or time.time()
    use_secondary = (snapshot.secondary_remaining_percent is not None and
                     (snapshot.remaining_percent is None or snapshot.secondary_remaining_percent <= snapshot.remaining_percent))
    minutes = snapshot.secondary_window_minutes if use_secondary else snapshot.window_minutes
    ends = snapshot.secondary_resets_at if use_secondary else snapshot.resets_at
    if not minutes or not ends:
        return None
    return max(0.0, min(100.0, 100.0 * (ends - now) / (minutes * 60)))


def _rounded(value, digits=1):
    return None if value is None else round(float(value), digits)


def icon_windows(snapshot: QuotaSnapshot, letter: str) -> tuple[tuple, tuple | None]:
    """(values, colours) of the ring: left half the short window, right half
    the long one. Model pools (Gemini) show every pool in panel order, each in
    the colour of its panel column: three pools split the ring into equal
    120-degree thirds (Argon top-left, Claude/GPT bottom, Gemini top-right),
    two pools into halves."""
    if snapshot.provider == "mimo":
        return (snapshot.display_remaining,), None
    pools = snapshot.pools or []
    if len(pools) >= 3:
        shown = list(enumerate(pools[:3]))
        if all(pool.get("remaining_percent") is None for _, pool in shown):
            return (None,), None
        values = tuple(pool.get("remaining_percent") for _, pool in shown)
        return values, tuple(window_shade(letter, index, value, True) for index, value in enumerate(values))
    if len(pools) > 1:
        known = [(index, pool) for index, pool in enumerate(pools[:3]) if pool.get("remaining_percent") is not None]
        tight = sorted(sorted(known, key=lambda item: item[1]["remaining_percent"])[:2], key=lambda item: item[0])
        if not tight:
            return (None,), None
        values = tuple(pool["remaining_percent"] for _, pool in tight)
        if len(tight) == 1:
            return values, None
        return values, tuple(window_shade(letter, index, pool["remaining_percent"], True) for index, pool in tight)
    if snapshot.secondary_remaining_percent is not None:
        return (snapshot.remaining_percent, snapshot.secondary_remaining_percent), None
    return (snapshot.remaining_percent,), None


EXHAUSTED_REMAINING = 5.0  # User treats 95% used as exhausted for display.
# Below this the icon shows when the quota comes back (the red countdown)
# instead of a nearly empty ring: Claude, Codex, Grok, and Gemini's own model
# pool (keys are sources, or Antigravity pool keys). Argon, Claude/GPT and
# MiMo keep EXHAUSTED_REMAINING.
COUNTDOWN_BELOW = 15.0
COUNTDOWN_KEYS = frozenset({"claude", "codex", "grok", "gemini"})


def exhaustion_threshold(provider: str, pool: str | None = None) -> float:
    return COUNTDOWN_BELOW if (pool or provider) in COUNTDOWN_KEYS else EXHAUSTED_REMAINING


def quota_exhausted(value: float | None, provider: str = "", pool: str | None = None) -> bool:
    """Treated as used up for display: under 15% for the countdown sources,
    at or under 5% for the rest."""
    if value is None:
        return False
    if (pool or provider) in COUNTDOWN_KEYS:
        return value < COUNTDOWN_BELOW
    return value <= EXHAUSTED_REMAINING


def quota_depleted(value: float | None) -> bool:
    """Actually empty, distinct from the icon's early countdown threshold."""
    return value is not None and value <= 0


def locked_windows(windows, now: float | None = None) -> set[int]:
    """Which of one quota's windows, given as (remaining %, resets_at, minutes),
    cannot be used at all: a longer one is used up and comes back no earlier
    than they reset, so what they have left is never spent (Codex with its week
    used up: the 5-hour window still reads 100 %). They are not shown."""
    now = now or time.time()
    locked = set()
    for index, (_, reset, minutes) in enumerate(windows):
        for left, back, longer in windows:
            if not quota_depleted(left) or not minutes or not longer or longer <= minutes or (back and back <= now):
                continue
            if not reset or reset <= now or not back or back >= reset:
                locked.add(index)
    return locked


def locked_slots(snapshot: QuotaSnapshot, now: float | None = None) -> set[int]:
    """locked_windows of a source's own two windows (0 the short, 1 the long)."""
    if snapshot.pools and len(snapshot.pools) > 1:
        return set()
    return locked_windows(((snapshot.remaining_percent, snapshot.resets_at, snapshot.window_minutes),
                           (snapshot.secondary_remaining_percent, snapshot.secondary_resets_at,
                            snapshot.secondary_window_minutes)), now)


def exhaustion_text(provider: str) -> str:
    """How the panel names that line, e.g. "低于 15%" or "不超过 5%"."""
    below = provider in COUNTDOWN_KEYS
    return f"{'低于' if below else '不超过'} {exhaustion_threshold(provider):g}%"


def countdown_value(seconds: float) -> tuple[int, str]:
    """A compact time unit, rounded up so it never suggests an early reset."""
    if seconds >= 86400:
        return math.ceil(seconds / 86400), "d"
    if seconds >= 3600:
        return math.ceil(seconds / 3600), "h"
    return max(1, math.ceil(seconds / 60)), "m"


ERROR_PREFIX_RE = re.compile(r"^(?:读取 /usage 失败：)?(?:\w+(?:Error|Exception): )*")


def stale_note(snapshot: QuotaSnapshot, now: float) -> str:
    """Why a source shows old figures (its amber corner dot), for the panel."""
    error = ERROR_PREFIX_RE.sub("", snapshot.error or "").strip()
    if not error:
        reason = "未能读取最新额度"
    elif "Timeout" in (snapshot.error or "") or "秒内未" in error:
        reason = "读取超时"
    else:
        reason = error if len(error) <= 24 else error[:23] + "…"
    if not snapshot.updated_at:
        return reason
    moment = datetime.fromtimestamp(snapshot.updated_at)
    when = moment.strftime("%H:%M" if moment.date() == datetime.fromtimestamp(now).date() else "%m-%d %H:%M")
    return f"显示 {when} 的读数；{reason}"


def usable_again_at(snapshot: QuotaSnapshot, now: float) -> float | None:
    """When a used-up source can run again: the last reset among its empty
    windows (all must recover), or the first pool to come back for model
    pools. None while it still has quota or the time is unknown."""
    if snapshot.pools and len(snapshot.pools) > 1:
        # Gemini's own pool under 15% counts down to its reset on its own,
        # even while Argon or Claude/GPT still have quota.
        own = [p.get("resets_at") for p in snapshot.pools if p.get("key") in COUNTDOWN_KEYS
               and quota_exhausted(p.get("remaining_percent"), snapshot.provider, p.get("key"))
               and p.get("resets_at") and p.get("resets_at") > now]
        if own:
            return float(min(own))
        known = [(p.get("remaining_percent"), p.get("resets_at"), p.get("key")) for p in snapshot.pools
                 if p.get("remaining_percent") is not None]
        if not known or len(known) != len(snapshot.pools) or any(
                not quota_exhausted(value, snapshot.provider, key) for value, _, key in known):
            return None
        stamps = [stamp for _, stamp, _ in known if stamp and stamp > now]
        return float(min(stamps)) if stamps else None
    empty = [(value, stamp) for value, stamp in ((snapshot.remaining_percent, snapshot.resets_at),
                                                  (snapshot.secondary_remaining_percent, snapshot.secondary_resets_at))
             if quota_exhausted(value, snapshot.provider)]
    if not empty or any(not stamp or stamp <= now for _, stamp in empty):
        return None
    return float(max(stamp for _, stamp in empty))


def used_up_until(snapshot: QuotaSnapshot | None, now: float) -> float | None:
    """When a source whose plan quota is used up gets it back. Used up means
    0 % left (quota_depleted), not the icon's early countdown threshold: the
    last reset among its empty windows, or, for model pools, the first pool to
    come back once every pool is empty. Purchased credits do not count: a
    Codex plan at 0 % is used up even while credits would let it run on.
    None while quota is left, or when a reset time is unknown or already past
    (the next reading will tell)."""
    if snapshot is None or snapshot.stale or snapshot.held or snapshot.error:
        return None
    if snapshot.pools and len(snapshot.pools) > 1:
        rows = [(pool.get("remaining_percent"), pool.get("resets_at")) for pool in snapshot.pools]
        if any(not quota_depleted(value) for value, _ in rows) or any(not stamp or stamp <= now for _, stamp in rows):
            return None
        return float(min(stamp for _, stamp in rows))
    empty = [stamp for value, stamp in ((snapshot.remaining_percent, snapshot.resets_at),
                                        (snapshot.secondary_remaining_percent, snapshot.secondary_resets_at))
             if quota_depleted(value)]
    if not empty or any(not stamp or stamp <= now for stamp in empty):
        return None
    return float(max(empty))


def reset_clock(timestamp: float, now: float) -> str:
    """A reset time to read at a glance: "21:38" today, else "11-16 21:38"."""
    moment = datetime.fromtimestamp(timestamp)
    same_day = moment.date() == datetime.fromtimestamp(now).date()
    return moment.strftime("%H:%M" if same_day else "%m-%d %H:%M")


def make_provider_icon(snapshot: QuotaSnapshot, letter: str, reset_hint: bool = False, now: float | None = None) -> Image.Image:
    # Icons are cached in icon_art and shared: never draw on them afterwards.
    now = now or time.time()
    until = usable_again_at(snapshot, now)
    if until is not None:
        amount, unit = countdown_value(until - now)
        return waiting_icon(amount, letter, bool(reset_hint), bool(snapshot.stale), unit)
    values, colors = icon_windows(snapshot, letter)
    return ring_icon(tuple(_rounded(value) for value in values), letter, bool(snapshot.stale),
                     _rounded(pace_marker(snapshot)), bool(reset_hint), colors)


def make_tps_icon(performance: dict, letter: str, reset_hint: bool = False) -> Image.Image:
    return live_icon(_rounded(performance.get("display_tps", 0) or 0), letter, bool(reset_hint))


def make_display_icon(snapshot: QuotaSnapshot, letter: str, performance: dict, reset_hint: bool = False) -> Image.Image:
    provider = getattr(snapshot, "provider", None)
    if provider in ("claude", "codex", "grok") and usable_again_at(snapshot, time.time()) is not None:
        return make_provider_icon(snapshot, letter, reset_hint)    # the countdown wins over a live TPS disc
    if provider == "gemini":
        return make_provider_icon(snapshot, letter, reset_hint)
    if performance.get("active_sessions", 0) and performance.get("display_tps") is not None:
        return make_tps_icon(performance, letter, reset_hint)
    return make_provider_icon(snapshot, letter, reset_hint)
