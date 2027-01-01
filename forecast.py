"""Quota exhaustion forecast from the app's own refresh history.

Each successful refresh stores (time, used %, reset time) per window. The burn
rate is a least-squares slope over the current reset window only, so a reset
never looks like negative usage. Nothing beyond these numbers is stored.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Any, Iterable

from quota_windows import pool_series as pool_window_series, planned_reset, quota_depleted, window_series
from local_files import replace_settings

HISTORY_PATH = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Circlow" / "history.json"
KEEP_SECONDS = 31 * 86400       # The retention period is independent of the live forecast horizon.
KEEP_SAMPLES = 12000            # Per series. Thin older samples before evicting whole days.
LOOKBACK_SECONDS = 3 * 3600     # Recent pace matters more than the whole window.
MIN_SPAN_SECONDS = 10 * 60      # Do not extrapolate from a few seconds.
FAST_LOOKBACK_SECONDS = 20 * 60 # A sustained burst can justify an earlier, conditional forecast.
FAST_MIN_SPAN_SECONDS = 60
FAST_MIN_SPEND = 3.0             # percentage points, across at least three readings
FAST_MAX_AGE_SECONDS = 270       # longer than the widest gap between reads in use (~200 s), or the outlook flips in between
LOW_SPARE_PERCENT = 5.0
CLAUDE_DROP_TOLERANCE = 5.0   # same reset: reject partial recovery, retain >=95% full resets
RESET_TOLERANCE = 180           # Reset timestamps jitter a little between reads.
IDLE_RATE = 0.05                # %/hour treated as "no measurable use".
# Windows a day long or more (weekly) are paced by the last day's average,
# idle hours included: their use comes in bursts with nights in between, and
# a three-hour burst carried across days ran out the week in hours.
DAY_PACE_MINUTES = 1440
DAY_LOOKBACK_SECONDS = 24 * 3600
DAY_MIN_SPAN_SECONDS = 6 * 3600
# A plan of a month or more (MiMo's year) is paced by its last week.
LONG_PACE_MINUTES = 30 * 1440
LONG_LOOKBACK_SECONDS = 7 * 86400


@dataclass(frozen=True)
class Sample:
    at: float
    used: float
    resets_at: int | None


@dataclass(frozen=True)
class Forecast:
    tone: str                       # "ok" | "warn" | "danger" | "idle" | "unknown"
    text: str
    rate_per_hour: float | None = None
    exhausts_at: float | None = None
    before_reset: bool | None = None
    basis: str = ""                 # what the pace was taken from, for a tile's second line


def duration_text(seconds: float) -> str:
    """Compact, one unit only: whole days (rounded) from a day up, whole hours
    from an hour up, minutes below an hour, e.g. "2 天", "3 小时", "35 分钟"."""
    seconds = max(0, int(seconds))
    if seconds < 3570:
        return f"{max(1, round(seconds / 60))} 分钟"
    hours = round(seconds / 3600)
    if hours >= 24:
        return f"{max(1, round(seconds / 86400))} 天"
    return f"{hours} 小时"


def reset_distance(timestamp: float | None, now: float) -> str | None:
    """Time left until a reset as a column label: "4小时32分钟", "3天7小时",
    "323天". None when the reset is unknown or already due."""
    if not timestamp or timestamp <= now:
        return None
    minutes = max(1, int((timestamp - now + 59) // 60))   # round up: never "0分钟" before a reset
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    if days >= 30:
        return f"{days}天"
    if days:
        return f"{days}天{hours}小时" if hours else f"{days}天"
    if hours:
        return f"{hours}小时{minutes}分钟" if minutes else f"{hours}小时"
    return f"{minutes}分钟"


def time_left_share(resets_at: float | None, window_minutes: float | None, now: float) -> float | None:
    """How much of a quota window's time is left (0..1): what would be left of
    the quota at an even pace, the middle of its bar. None when the
    reset or the window's length is unknown, or the reset has passed."""
    if not resets_at or not window_minutes or window_minutes <= 0 or resets_at <= now:
        return None
    return min(1.0, (resets_at - now) / (window_minutes * 60))


PACE_EVEN = 0.5                # the middle of a quota bar: an even pace
PACE_SPARE_FULL = 0.30         # this much of the quota to spare fills the bar's right half


def pace_bar(remaining: float | None, share: float | None) -> float | None:
    """How far a quota bar is filled from its left end (0..1), its middle
    being an even pace. Behind the clock the fill stops short of the middle,
    as far as the quota left keeps up with the window's time left (`share`);
    with time to spare it runs past the middle by what is to spare. None
    (no bar) when the quota or the time left is unknown."""
    if remaining is None or share is None:
        return None
    left = min(100.0, max(0.0, remaining)) / 100
    if left < share:
        return PACE_EVEN * left / share
    if left <= 0:
        return 0.0
    return PACE_EVEN + PACE_EVEN * min(1.0, (left - share) / PACE_SPARE_FULL)


def pace_text(remaining: float | None, share: float | None) -> str:
    """The same in words, in % of the whole quota: "宽裕 7%" to spare, "超前 23%"
    used ahead of the clock. Empty when even, used up or unknown."""
    if not remaining or remaining <= 0 or share is None:
        return ""
    points = math.floor(min(100.0, remaining) - share * 100 + 0.5)
    return f"宽裕 {points}%" if points > 0 else f"超前 {-points}%" if points < 0 else ""


def same_window(a: int | None, b: int | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= RESET_TOLERANCE


def current_window(samples: Iterable[Sample], resets_at: int | None) -> list[Sample]:
    """Samples belonging to the live window, cut at the last visible reset."""
    ordered = sorted(samples, key=lambda s: s.at)
    if resets_at is not None:
        ordered = [s for s in ordered if same_window(s.resets_at, resets_at)]
    window: list[Sample] = []
    for sample in ordered:
        if window and sample.used < window[-1].used - 1.0:
            window = []  # Usage dropped: a reset happened inside the series.
        window.append(sample)
    return window


BLIP_POINTS = 5.0        # a reading this far off both neighbours, which agree, is a glitch
BLIP_RUN = 3             # at most this many such readings in a row


def _far(sample: Sample, reference: Sample) -> bool:
    return abs(sample.used - reference.used) >= BLIP_POINTS or not same_window(sample.resets_at, reference.resets_at)


def _backwards(sample: Sample, reference: Sample) -> bool:
    """Another window than `reference`, or BLIP_POINTS less used in the same
    one, which use within a window cannot do."""
    return not same_window(sample.resets_at, reference.resets_at) or sample.used < reference.used - BLIP_POINTS


def without_blips(samples: Iterable[Sample]) -> list[Sample]:
    """Readings with one-off glitches taken out. A glitch is up to BLIP_RUN
    readings in a row that went backwards from the reading before them (see
    _backwards) and are BLIP_POINTS off the reading after them, while those
    two agree (same window, use not going back); or a single reading that
    jumped BLIP_POINTS above both of its agreeing neighbours. A Claude status
    line from an idle session, or a /usage read that caught another window,
    shows up like this; a real reset does not, because the readings after it
    stay in the new window. The latest reading is not judged until the next."""
    out = sorted(samples, key=lambda s: s.at)
    index = 1
    while index < len(out) - 1:
        before = out[index - 1]
        end = index
        while end < len(out) and end - index < BLIP_RUN and _backwards(out[end], before):
            end += 1
        if index < end < len(out):
            after = out[end]
            if same_window(before.resets_at, after.resets_at) and after.used >= before.used - 1.0 \
                    and all(_far(item, after) for item in out[index:end]):
                del out[index:end]
                continue
        item, after = out[index], out[index + 1]
        if same_window(before.resets_at, after.resets_at) and same_window(item.resets_at, before.resets_at) \
                and after.used >= before.used - 1.0 and item.used >= max(before.used, after.used) + BLIP_POINTS:
            del out[index]
            continue
        index += 1
    return out


def history_curve(samples: Iterable[Sample], floor: float, now: float,
                  minutes: int | None = None) -> tuple[list[tuple[float, float]], set[int]]:
    """Remaining-% points from `floor` to `now` across windows, and the
    indices of the reset steps (to keep when thinning). An earlier window runs
    to its reset, where the line steps back up to 100%; a window of known
    length also starts at 100% from the moment it began."""
    rows = sorted((s for s in samples if s.at <= now), key=lambda s: s.at)
    ordered = [s for s in rows if s.at >= floor]
    # Equal readings are folded to their first and last timestamps. Preserve
    # that flat interval when the first one has scrolled out of the chart.
    if ordered and ordered[0].at > floor and len(rows) > len(ordered):
        previous, first = rows[-len(ordered)-1], ordered[0]
        if previous.used == first.used and same_window(previous.resets_at, first.resets_at):
            ordered.insert(0, Sample(floor, first.used, first.resets_at))
    segments: list[list[Sample]] = []
    for sample in ordered:
        last = segments[-1][-1] if segments else None
        if last is None or not same_window(last.resets_at, sample.resets_at) or sample.used < last.used - 1.0:
            segments.append([sample])
        else:
            segments[-1].append(sample)
    points: list[tuple[float, float]] = []
    steps: set[int] = set()
    for index, segment in enumerate(segments):
        first = segment[0]
        after = floor
        if index:
            last = segments[index - 1][-1]
            after = last.at
            if last.resets_at and last.at <= last.resets_at <= first.at:
                steps.update((len(points), len(points) + 1))
                points += [(float(last.resets_at), 100.0 - last.used), (float(last.resets_at), 100.0)]
                after = last.resets_at
            elif same_window(last.resets_at, first.resets_at) and last.used - first.used >= CLAUDE_DROP_TOLERANCE \
                    and first.used <= 5:
                # Claude may report a genuine full recovery before it updates
                # the reset timestamp. Draw a step only at >=95% remaining.
                steps.update((len(points), len(points) + 1))
                points += [(first.at, 100.0 - last.used), (first.at, 100.0 - first.used)]
                after = first.at
        begun = first.resets_at - minutes * 60 if first.resets_at and minutes else None
        if begun and after < begun < first.at:
            steps.add(len(points))
            points.append((float(begun), 100.0))    # a window starts unused: draw from there
        points += [(s.at, 100.0 - s.used) for s in segment]
    return points, steps


def slope_per_hour(samples: list[Sample]) -> float:
    n = len(samples)
    mean_t = sum(s.at for s in samples) / n
    mean_u = sum(s.used for s in samples) / n
    var = sum((s.at - mean_t) ** 2 for s in samples)
    if var <= 0:
        return 0.0
    cov = sum((s.at - mean_t) * (s.used - mean_u) for s in samples)
    return cov / var * 3600


def idle_rate(window_minutes: int | None) -> float:
    """%/hour under which a window counts as unused. IDLE_RATE is a few percent
    of a week; in a year's plan it would be over four times the whole quota."""
    return IDLE_RATE * min(1.0, 10080 / window_minutes) if window_minutes else IDLE_RATE


def day_pace(window: list[Sample], now: float, lookback: float = DAY_LOOKBACK_SECONDS) -> float | None:
    """%/hour over the last day (`lookback`) of a window's readings (from its
    start when younger), idle time included; None with under DAY_MIN_SPAN_SECONDS."""
    day = [s for s in window if s.at >= now - lookback]
    if len(day) < 2 or day[-1].at - day[0].at < DAY_MIN_SPAN_SECONDS:
        return None
    return max(0.0, day[-1].used - day[0].used) / ((day[-1].at - day[0].at) / 3600)


def forecast(samples: Iterable[Sample], now: float, remaining: float | None, resets_at: int | None,
             window_minutes: int | None = None, *, deadline: float | None = None) -> Forecast:
    """When `remaining` runs out at the window's pace, against its reset.
    The pace is the last three hours' (a sustained burst can raise it) or,
    for windows of a day or more, the last day's average."""
    cycle = resets_at
    resets_at = planned_reset(cycle, deadline)
    if remaining is None:
        return Forecast("unknown", "额度未知，暂无法预测")
    if quota_depleted(remaining):
        tail = f"，{duration_text(resets_at - now)}后重置" if resets_at and resets_at > now else ""
        return Forecast("danger", f"额度已用完{tail}", exhausts_at=now, before_reset=True)
    window = current_window(samples, cycle)
    if window_minutes and window_minutes >= DAY_PACE_MINUTES:
        long = window_minutes >= LONG_PACE_MINUTES
        rate = day_pace(window, now, LONG_LOOKBACK_SECONDS if long else DAY_LOOKBACK_SECONDS)
        if rate is not None:
            span = "按近一周" if long else "按近一天"
            return _project(rate, span + "的平均用量", now, remaining, resets_at, idle_rate(window_minutes), span)
    recent = [s for s in window if s.at >= now - LOOKBACK_SECONDS]
    if len(recent) < 2 or recent[-1].at - recent[0].at < MIN_SPAN_SECONDS:
        recent = window  # Fall back to the whole window when recent data is thin.
    regular = len(recent) >= 2 and recent[-1].at - recent[0].at >= MIN_SPAN_SECONDS
    fast = [s for s in window if s.at >= now - FAST_LOOKBACK_SECONDS]
    fast_ready = (len(fast) >= 3 and fast[-1].at - fast[0].at >= FAST_MIN_SPAN_SECONDS
                  and fast[-1].used - fast[0].used >= FAST_MIN_SPEND
                  and now - fast[-1].at <= FAST_MAX_AGE_SECONDS
                  and all(right.used >= left.used - 0.1 for left, right in zip(fast, fast[1:])))
    if not regular and not fast_ready:
        return Forecast("unknown", "正在积累用量记录，稍后给出预测")
    regular_rate = slope_per_hour(recent) if regular else 0.0
    fast_rate = slope_per_hour(fast) if fast_ready else 0.0
    short_pace = fast_ready and fast_rate > regular_rate * 1.2
    rate = fast_rate if short_pace else regular_rate
    return _project(rate, "按近期较快用量估算，" if short_pace else "按当前速度", now, remaining, resets_at,
                    idle_rate(window_minutes), "按近 20 分钟" if short_pace else "按近期用量")


def _project(rate: float, pace: str, now: float, remaining: float, resets_at: int | None,
             idle: float = IDLE_RATE, basis: str = "") -> Forecast:
    return replace(_projected(rate, pace, now, remaining, resets_at, idle), basis=basis)


def _projected(rate: float, pace: str, now: float, remaining: float, resets_at: int | None, idle: float) -> Forecast:
    if rate < idle:
        return Forecast("idle", "近期几乎没有消耗，重置前够用", rate)
    exhausts_at = now + remaining / rate * 3600
    if resets_at and resets_at > now and exhausts_at >= resets_at:
        spare = remaining - rate * (resets_at - now) / 3600
        if spare <= LOW_SPARE_PERCENT:
            return Forecast("warn", f"{pace}重置前可能接近用尽，预计剩余 {max(0, spare):.0f}%", rate, exhausts_at, False)
        return Forecast("ok", f"{pace}重置前够用，约剩 {spare:.0f}%", rate, exhausts_at, False)
    left = exhausts_at - now
    if resets_at and resets_at > now:
        gap = resets_at - exhausts_at
        tone = "danger" if left < 3600 else "warn"
        return Forecast(tone, f"{pace}约 {duration_text(left)}后用完，早于重置 {duration_text(gap)}", rate, exhausts_at, True)
    return Forecast("warn" if left < 3 * 3600 else "ok", f"{pace}约 {duration_text(left)}后用完", rate, exhausts_at, None)


def left_at_reset(outlook: Forecast, now: float, remaining: float | None, resets_at: int | None) -> float | None:
    """% expected to be left when the window resets, at the outlook's pace;
    None when unknown or the window runs out first."""
    if remaining is None or not resets_at or resets_at <= now or outlook.tone == "unknown" or outlook.before_reset:
        return None
    rate = max(0.0, outlook.rate_per_hour or 0.0)
    return max(0.0, remaining - rate * (resets_at - now) / 3600)


SPARE_AHEAD = 36 * 3600         # a weekly reset this close with this much to spare: say "可多用"
SPARE_PERCENT = 20.0


def outlook(windows: Iterable[tuple], now: float, *, deadline: float | None = None, card: bool = False) -> tuple[str, str]:
    """One forecast line for a source's quota windows, each (label, Forecast,
    remaining %, resets_at, minutes), and its tone:

    - a window on course to run out before its reset: the earliest of them,
      "5 小时额度：按当前速度约 49 分钟后用完，早于重置 26 分钟";
    - otherwise the window that resets next and what will be left of it,
      "每周额度 12 分钟后重置，预计剩 34%"; "，可多用" when it is a weekly
      window resetting within SPARE_AHEAD with at least SPARE_PERCENT to
      spare; and, after it, any other window expected to end nearly empty.

    Every window is judged by the same forecast, so the line, the chart's
    dashed lines and the usage tips never disagree."""
    rows = [row for row in windows if row[1] is not None]
    single = len(rows) == 1
    name = lambda label: f"{label}额度" if label else "额度"           # noqa: E731
    running_out = sorted((row for row in rows if row[1].before_reset or row[1].tone == "danger"),
                         key=lambda row: row[1].exhausts_at or now)
    if running_out:
        label, chosen = running_out[0][0], running_out[0][1]
        if deadline and running_out[0][3] == deadline and chosen.exhausts_at and chosen.exhausts_at > now:
            span = duration_text(chosen.exhausts_at - now)
            return f"按近期用量，{name(label)}约 {span}后用完", chosen.tone
        return (chosen.text if single else f"{name(label)}：{chosen.text}"), chosen.tone
    known = [(row, left_at_reset(row[1], now, row[2], row[3])) for row in rows]
    known = [(row, left) for row, left in known if left is not None]
    if not known:
        rest = [row[1] for row in rows]
        if not rest:
            return "", "unknown"
        chosen = next((item for item in rest if item.tone != "unknown"), rest[0])
        return chosen.text, chosen.tone
    (label, _chosen, _remaining, resets_at, minutes), left = min(known, key=lambda item: (item[0][3], item[1]))
    text = f"{name(label)} {duration_text(resets_at - now)}后重置，预计剩 {left:.0f}%"
    tone = "ok"
    if left <= LOW_SPARE_PERCENT:
        text, tone = f"{name(label)} {duration_text(resets_at - now)}后重置，到时可能接近用尽（约剩 {left:.0f}%）", "warn"
    elif deadline is None and (minutes or 0) >= DAY_PACE_MINUTES and resets_at - now <= SPARE_AHEAD and left >= SPARE_PERCENT:
        text += "，可多用"
    if deadline and resets_at == deadline:
        when = "到重置卡到期时" if card else "按预告时间" if left > LOW_SPARE_PERCENT else "到预告重置时"
        text = f"{when}，{name(label)}预计{'' if left > LOW_SPARE_PERCENT else '仅'}剩 {left:.0f}%"
    tight = [(other_label, other_left) for (other_label, _f, _r, other_reset, _m), other_left in known
             if other_reset != resets_at and other_left <= LOW_SPARE_PERCENT]
    for other_label, other_left in tight[:1]:
        text += f"；{name(other_label)}到重置时约剩 {other_left:.0f}%"
        tone = "warn"
    return text, tone


# Claude's windows have fixed lengths, so a reading whose reset is further
# off than that, or already past, cannot be of the live window (a /usage
# still showing a window that just ended, read as the same hour tomorrow).
CLAUDE_WINDOW_MINUTES = {"claude": 300, "claude:secondary": 10080}


def _claude_window_possible(name: str, at: float, resets_at: int | None) -> bool:
    minutes = CLAUDE_WINDOW_MINUTES.get(name)
    if minutes is None or resets_at is None:
        return True
    return at - RESET_TOLERANCE <= resets_at <= at + minutes * 60 + RESET_TOLERANCE


CLAUDE_CARD_DROP = 10.0        # an early reset (reset card) drops at least this much


def _back_to_reset_level(clean: list[Sample], item: Sample) -> bool:
    """Whether `item` jumps back up to where its window stood before an early
    reset inside it (a reset card: down CLAUDE_CARD_DROP or more, to 5% or
    less, same reset time). That is a session that has not heard of the
    reset; use after it climbs step by step, never CLAUDE_CARD_DROP at once."""
    if not clean or not same_window(clean[-1].resets_at, item.resets_at) or \
            item.used - clean[-1].used < CLAUDE_CARD_DROP:
        return False
    for index in range(len(clean) - 1, 0, -1):
        before, after = clean[index - 1], clean[index]
        if not same_window(after.resets_at, item.resets_at) or not same_window(before.resets_at, after.resets_at):
            return False
        if before.used - after.used >= CLAUDE_CARD_DROP and after.used <= 5:
            return item.used >= before.used - 2
    return False


# history.json is written whole (a few hundred KB); with every source read
# every few seconds while a panel is open, saving each new sample wrote
# ~100 KB/s (8.6 GB a day; macOS reported the app for it). New samples are
# kept in memory and written at most this often, and on quitting.
HISTORY_SAVE_SECONDS = 60


def _retained(rows: list[Sample]) -> list[Sample]:
    if not rows:
        return []
    cutoff = rows[-1].at - KEEP_SECONDS
    if rows[0].at < cutoff:
        rows = [s for s in rows if s.at >= cutoff]
    while len(rows) > KEEP_SAMPLES:
        # Keep the recent half at full resolution. Older sections preserve
        # endpoints and both sides of resets, even during very dense polling.
        mid = len(rows) // 2
        head = [s for index, s in enumerate(rows[:mid])
                if index % 2 == 0 or not same_window(s.resets_at, rows[index-1].resets_at)
                or not same_window(s.resets_at, rows[index+1].resets_at)]
        if len(head) == mid:     # pathological input: a different cycle on every reading
            head = rows[:mid:2]
        rows = head + rows[mid:]
    return rows


class QuotaHistory:
    """Small persisted series keyed by "provider" and "provider:secondary"."""

    def __init__(self, path: Path = HISTORY_PATH):
        self.path = path
        self.lock = Lock()
        self.write_lock = Lock()
        self.series: dict[str, list[Sample]] = {}
        self._ratios = {}
        self.dirty = False
        self.saved_at = -math.inf
        self.read_only = False
        self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(payload, dict) or not isinstance(payload.get("series"), dict):
                raise ValueError("unknown history format")
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.read_only = True     # never replace unreadable history with an empty chart
            return
        for name, items in payload["series"].items():
            if not isinstance(items, list):
                self.dirty = True
                continue
            readings = []
            for row in items:
                try:
                    at, used, reset = row
                    sample = Sample(float(at), float(used), None if reset is None else int(reset))
                    if not math.isfinite(sample.at) or not math.isfinite(sample.used):
                        raise ValueError
                    readings.append(sample)
                except (ValueError, TypeError, OverflowError):
                    self.dirty = True
            readings.sort(key=lambda s: s.at)
            cleaned = without_blips(self._without_false_claude_recoveries(name, readings))
            self.series[name] = cleaned
            if len(cleaned) != len(readings):
                self.dirty = True
        self._split_codex_history()

    def _split_codex_history(self) -> None:
        """Earlier builds wrote weekly-only plans into the 5 h series.
        Only move cycles identifiable by a reset well beyond five hours.
        Keep the entire cycle together, including its final five hours."""
        rows = self.series.get("codex", [])
        weeks = {s.resets_at for s in rows if s.resets_at and
                 300 * 60 + RESET_TOLERANCE < s.resets_at - s.at <= 10080 * 60 + RESET_TOLERANCE}
        if not weeks:
            return
        weekly = [s for s in rows if s.resets_at in weeks]
        self.series["codex"] = [s for s in rows if s.resets_at not in weeks]
        self.series["codex:weekly"] = _retained(sorted(weekly + self.series.get("codex:weekly", []),
                                                       key=lambda s: s.at))
        self.dirty = True

    @staticmethod
    def _without_false_claude_recoveries(name: str, readings: list[Sample]) -> list[Sample]:
        """Repair old saved spikes (false recoveries, readings of no live
        window, returns to the level before an early reset) without erasing
        real new reset windows."""
        if name not in ("claude", "claude:secondary"):
            return readings
        clean: list[Sample] = []
        for item in sorted(readings, key=lambda row: row.at):
            if not _claude_window_possible(name, item.at, item.resets_at):
                continue
            if clean and same_window(clean[-1].resets_at, item.resets_at) and \
                    clean[-1].used - item.used >= CLAUDE_DROP_TOLERANCE and item.used > 5:
                continue
            if _back_to_reset_level(clean, item):
                continue
            clean.append(item)
        return clean

    def save(self, force: bool = False, now: float | None = None) -> bool:
        """Write what changed, unless the last write was under
        HISTORY_SAVE_SECONDS ago (`force`: regardless). True when written."""
        # Shutdown and account changes can force a write during a periodic
        # save. Serialize both snapshotting and the atomic file replacement.
        with self.write_lock:
            return self._save(force, time.monotonic() if now is None else now)

    def _save(self, force: bool, now: float) -> bool:
        with self.lock:
            if self.read_only or not self.dirty or (not force and now - self.saved_at < HISTORY_SAVE_SECONDS):
                return False
            payload = {"series": {k: [[s.at, s.used, s.resets_at] for s in v] for k, v in self.series.items()}}
            self.dirty, self.saved_at = False, now
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            replace_settings(temporary, self.path)
        except OSError:
            with self.lock:
                self.dirty = True
            return False
        return True

    def add(self, name: str, at: float | None, used: float | None, resets_at: int | None) -> bool:
        if at is None or used is None:
            return False
        with self.lock:
            series = self.series.setdefault(name, [])
            if series and abs(series[-1].at - at) < 1 and series[-1].used == used and same_window(series[-1].resets_at, resets_at):
                return False
            sample = Sample(float(at), float(used), resets_at)
            if not _claude_window_possible(name, sample.at, resets_at):
                return False
            if name in ("claude", "claude:secondary") and series and \
                    same_window(series[-1].resets_at, resets_at) and \
                    series[-1].used - sample.used >= CLAUDE_DROP_TOLERANCE and sample.used > 5:
                return False
            if name in CLAUDE_WINDOW_MINUTES and _back_to_reset_level(series, sample):
                return False
            if series and series[-1].at == at:
                series[-1] = sample
            elif len(series) >= 2 and series[-1].at < at and all(
                    s.used == sample.used and same_window(s.resets_at, resets_at) for s in series[-2:]):
                # A run of equal readings keeps its first and latest only: hovering
                # reads every few seconds, and those repeats used to push the
                # older curve out of the kept samples.
                series[-1] = sample
            else:
                series.append(sample)
                series.sort(key=lambda s: s.at)
            self.series[name] = _retained(series.copy())
            self.dirty = True
        return True

    def clear(self, provider: str, *, aggregate_only: bool = False) -> None:
        """Discard an incompatible provider/pool history before recording a new scope."""
        with self.lock:
            self._ratios.clear()
            for name in list(self.series):
                if name == provider or (not aggregate_only and name.startswith(provider + ":")):
                    self.series.pop(name)
                    self.dirty = True

    def record(self, snapshot: Any) -> bool:
        """Store a fresh snapshot (stale or failed reads are ignored)."""
        if getattr(snapshot, "stale", False) or getattr(snapshot, "held", False) or getattr(snapshot, "error", None):
            return False
        primary = window_series(snapshot.provider, getattr(snapshot, "window_minutes", None))
        changed = self.add(primary, snapshot.updated_at, snapshot.used_percent, snapshot.resets_at)
        if getattr(snapshot, "secondary_used_percent", None) is not None:
            changed |= self.add(f"{snapshot.provider}:secondary", snapshot.updated_at,
                                snapshot.secondary_used_percent, snapshot.secondary_resets_at)
        for pool in getattr(snapshot, "pools", None) or []:
            # Independent model pools (Antigravity) each get their own series for the chart.
            for window in pool.get("windows") or (pool,):
                used = window.get("used_percent")
                if used is None and window.get("remaining_percent") is not None:
                    used = 100 - window["remaining_percent"]
                changed |= self.add(pool_window_series(snapshot.provider, pool, window), snapshot.updated_at,
                                    used, window.get("resets_at"))
        return changed

    def samples(self, name: str) -> list[Sample]:
        """Saved readings without one-off glitches (see without_blips)."""
        with self.lock:
            return without_blips(self.series.get(name, []))

    def week_per_short(self, short_key: str, weekly_key: str, short_reset, week_reset, now: float) -> float | None:
        """Conservative weekly points per short point in the same model and week.

        Flat runs are compacted independently, so compare only matched timestamps.
        Each completed 5 h window votes once, regardless of the polling rate.
        """
        if not week_reset or week_reset <= now:
            return None
        key = (short_key, weekly_key)
        with self.lock:
            short = self.series.get(short_key)
            week = self.series.get(weekly_key)
            if not short or not week:
                return None
            # add() replaces each series list. Most panel frames read the same pair.
            cached = self._ratios.get(key)
            if (cached and cached[0] is short and cached[1] is week
                    and cached[2:4] == (short_reset, week_reset) and now < cached[4]):
                return cached[5]
            # An early grant can refill a week without moving its deadline.
            current = current_window((w for w in without_blips(week) if w.at <= now), week_reset)
            pairs = {w.at: w.used for w in current}
            cycles = {}
            previous_reset = None
            expire = week_reset
            for s in without_blips(short):
                end = s.resets_at
                if not end or s.at not in pairs or s.at > end or end - s.at > 18000 + RESET_TOLERANCE:
                    continue
                if end > now:
                    expire = min(expire, end)
                    continue
                if same_window(end, short_reset):
                    continue
                if not same_window(end, previous_reset):
                    previous_reset = end
                segment = cycles.setdefault(previous_reset, [])
                weekly_used = pairs[s.at]
                if segment and (s.used < segment[-1][0] - 1 or weekly_used < segment[-1][1] - 1):
                    segment.clear()  # discontinuity, never measure consumption across it
                segment.append((s.used, weekly_used))
            ratios = []
            for segment in cycles.values():
                used = segment[-1][0] - segment[0][0]
                weekly = segment[-1][1] - segment[0][1]
                if used >= 15 and 0 <= weekly <= used:
                    ratios.append(weekly / used)
            # Lower quartile limits false positives from concurrent workloads.
            value = sorted(ratios)[(len(ratios) - 1) // 4] if len(ratios) >= 3 else None
            self._ratios[key] = (short, week, short_reset, week_reset, expire, value)
            return value

    def forecast_for(self, snapshot: Any, now: float, secondary: bool = False, *, deadline=None) -> Forecast:
        if secondary:
            return forecast(self.samples(f"{snapshot.provider}:secondary"), now,
                            snapshot.secondary_remaining_percent, snapshot.secondary_resets_at,
                            snapshot.secondary_window_minutes, deadline=deadline)
        return forecast(self.samples(window_series(snapshot.provider, snapshot.window_minutes)), now, snapshot.remaining_percent, snapshot.resets_at,
                        snapshot.window_minutes, deadline=deadline)
