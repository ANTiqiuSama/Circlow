"""Event-driven quota refresh instead of a fixed 5-minute poll.

Triggers, per provider:
* startup / manual refresh / wake from sleep  -> now
* the pointer comes to its icon or panel        -> now, every time (a read
                                                  still running is followed by
                                                  one more), then every HOVER s
* a generation just finished                   -> after a short settle delay
* an agent of this source works                -> every ACTIVE seconds
* the reset time of any window passes          -> a few seconds after it
* read failed                                  -> 30 s, 1, 2, 5 min backoff
* otherwise idle                               -> IDLE seconds (long)
* idle, the last QUIET_AFTER readings the same -> QUIET seconds (Gemini: each
                                                  read starts agy's server)
* idle on battery                              -> BATTERY_IDLE seconds (longer),
                                                  back to IDLE in the last
                                                  BATTERY_NEAR_RESET seconds
                                                  before any of its resets
* quota used up (Grok)                         -> rarely, then every couple of
                                                  minutes shortly before the reset
* no such quota on this account (Claude without a subscription), or repeated
  failures with no figure ever read            -> every GIVE_UP seconds; manual
                                                  refresh still reads at once
Hover < active < idle for every source. Grok's reader launches a whole CLI
session, so its intervals are the widest, and no source is read again sooner
than DURATION_GAP times its last read took.
"""
from __future__ import annotations

import math
import threading
from typing import Any, Iterable

from quota_windows import exhausted_reset

from providers import SPECS

# Per-provider intervals come from the registry (providers.py).
IDLE = {spec.key: spec.idle_seconds for spec in SPECS}
ACTIVE = {spec.key: spec.active_seconds for spec in SPECS}
HOVER = {spec.key: spec.hover_seconds for spec in SPECS}
SETTLE = {spec.key: spec.settle_seconds for spec in SPECS}
EXHAUSTED = {spec.key: spec.exhausted_seconds for spec in SPECS}
NEAR_RESET = {spec.key: (spec.near_reset_seconds, spec.near_reset_poll) for spec in SPECS}
GIVE_UP = {spec.key: spec.give_up_seconds for spec in SPECS}
BATTERY_IDLE = {spec.key: spec.battery_idle_seconds for spec in SPECS}
QUIET = {spec.key: spec.quiet_idle_seconds for spec in SPECS}
QUIET_AFTER = 3              # readings in a row repeating the figures before them, then QUIET applies
BATTERY_NEAR_RESET = 10 * 60  # on battery, the normal idle cadence again this long before a reset
RETRY = (30, 60, 120, 300)
GIVE_UP_AFTER = 3            # consecutive failures before GIVE_UP applies
DURATION_GAP = 2             # a read that took 20 s waits at least 40 s before the next
HOVER_REPEAT = 3             # pointer out and back within this many seconds: the same look
HELD_RECHECK = 10            # a reading set aside as doubtful is checked again this soon
# Sources whose set-aside readings are checked that soon. Gemini's (another
# agy account) only change when the login swaps back, so it keeps its pace.
HELD_SOON = frozenset({"claude"})
# Signed out: reading again cannot help until someone signs in, and is read
# at once then (local_sync.follow_accounts, the settings window's sign-in).
# agy's sign-in shows only in its reads, so Gemini looks again sooner.
SIGNED_OUT_MARKERS = ("未登录", "登录已过期", "not logged in", "not signed in", "authentication required", "登录未成功")
SIGNED_OUT = {spec.key: 30 * 60 if spec.key == "gemini" else 6 * 3600 for spec in SPECS}


def signed_out(error: str | None) -> bool:
    text = (error or "").lower()
    return any(marker.lower() in text for marker in SIGNED_OUT_MARKERS)


# Errors meaning "this account has no such quota": retrying cannot help.
NO_PLAN_MARKERS = ("未找到订阅额度", "API Key 计费", "未找到 Claude Code", "未登录", "登录已过期", "not logged in", "no subscription")


def no_plan(error: str | None) -> bool:
    text = (error or "").lower()
    return any(marker.lower() in text for marker in NO_PLAN_MARKERS)


FINAL_LEAD = 5 * 60          # last minutes before a reset: check every FINAL_POLL
FINAL_POLL = 60
CONFIRM_FAST = 10 * 60       # after the reset time, until the numbers come back
CONFIRM_SLOW = 60 * 60


def exhausted_schedule(now: float, reset: float | None, window_minutes: int | None, idle: int,
                       exhausted: int | None, lead: int, poll: int) -> tuple[float, str] | None:
    """When to read a used-up quota next.  Far from the reset: rarely
    (`exhausted`, only for providers that opt in).  Closer: every `poll`
    seconds, every minute in the final minutes, and every minute right after
    the reset time until the server shows the quota back (it may lag)."""
    if reset is None or (window_minutes and reset > now + window_minutes * 60 + 86400):
        # No usable reset time (or an implausible one): never wait long.
        return (now + idle, "额度用尽（重置时间未知）") if exhausted else None
    left = reset - now
    if left <= -CONFIRM_SLOW:
        return now + idle, "等待重置生效"
    if left <= -CONFIRM_FAST:
        return now + min(poll, idle), "等待重置生效"
    if left <= FINAL_LEAD:
        return now + min(FINAL_POLL, idle), "临近重置" if left > 0 else "等待重置生效"
    if left <= lead:
        return min(now + min(poll, idle), reset - FINAL_LEAD), "临近重置"
    if exhausted:
        return min(now + exhausted, reset - lead), "额度用尽"
    return None


def figures(snapshot: Any) -> tuple:
    """What a reading shows, to the tenth of a percent: its windows and pools."""
    def tenth(value):
        return None if value is None else round(float(value), 1)
    pools = tuple((pool.get("key") or pool.get("label"),
                   tuple((w.get("window_minutes"), tenth(w.get("remaining_percent")), w.get("resets_at"))
                         for w in pool.get("windows") or (pool,)))
                  for pool in getattr(snapshot, "pools", None) or [] if isinstance(pool, dict))
    return (tenth(getattr(snapshot, "remaining_percent", None)),
            tenth(getattr(snapshot, "secondary_remaining_percent", None)), pools)


RESET_DELAY = 5
MAX_SLEEP = 30.0


class RefreshScheduler:
    def __init__(self, providers: Iterable[str], now: float):
        self.lock = threading.Lock()
        self.providers = list(providers)
        self.due = {p: now for p in self.providers}
        self.reason = {p: "启动" for p in self.providers}
        self.last_done = {p: 0.0 for p in self.providers}
        self.failures = {p: 0 for p in self.providers}
        self.active = {p: False for p in self.providers}
        self.hovered = {p: False for p in self.providers}
        self.duration = {p: 0.0 for p in self.providers}     # how long the last read took
        self.dormant = {p: False for p in self.providers}     # no quota on this account
        self.running: set[str] = set()
        # Track explicit reads separately from the earliest due time: a
        # click can coincide with a scheduled read or arrive during one.
        self.manual: set[str] = set()
        self.forced: set[str] = set()
        self.generation = {p: 0 for p in self.providers}
        self.settling: dict[str, float] = {}
        self.started = {p: 0.0 for p in self.providers}       # when the running read began
        self.again: set[str] = set()                           # hovered during a read: read once more
        self.pending: dict[str, tuple[float, str]] = {}         # explicit requests during a read
        self.battery = False                                    # battery saver (set_battery)
        self.resets: dict[str, tuple[float, ...]] = {p: () for p in self.providers}   # from the last reading
        self.shown: dict[str, tuple | None] = {p: None for p in self.providers}     # figures of the last reading
        self.unchanged = {p: 0 for p in self.providers}         # readings in a row with those figures

    def _gap(self, provider: str, interval: float) -> float:
        return max(interval, DURATION_GAP * self.duration[provider])

    def _tier(self, provider: str, now: float) -> tuple[float, str]:
        """(interval, reason) for the current attention: hover < active < idle.
        Idle on battery waits BATTERY_IDLE instead, except within
        BATTERY_NEAR_RESET of a reset, and never past the start of that span."""
        if self.hovered[provider]:
            return self._gap(provider, HOVER[provider]), "悬停"
        if self.active[provider]:
            return self._gap(provider, ACTIVE[provider]), "使用中"
        idle = self._gap(provider, IDLE[provider])
        # Nothing changed for a while (an idle Gemini account sat at the same
        # figures for 500 reads a day): read less often until it does. A
        # hover, an agent at work or a reset still reads at once.
        quiet = QUIET.get(provider) if self.unchanged[provider] >= QUIET_AFTER else None
        base = max(quiet or 0, IDLE[provider])
        saver = BATTERY_IDLE.get(provider)
        if not (self.battery and saver):
            return (self._gap(provider, base), "读数未变") if quiet else (idle, "空闲")
        starts = [reset - BATTERY_NEAR_RESET for reset in self.resets.get(provider, ()) if reset > now]
        if any(start <= now for start in starts):
            return idle, "临近重置"
        interval = self._gap(provider, max(saver, base))
        if starts:
            interval = max(1.0, min(interval, min(starts) - now))
        return interval, "省电"

    def set_battery(self, on: bool, now: float) -> bool:
        """Battery saver on or off. Back on mains power, no idle source waits
        longer than its normal idle interval. Returns True when a read moved
        earlier."""
        with self.lock:
            if bool(on) == self.battery:
                return False
            self.battery = bool(on)
            moved = False
            if not self.battery:
                for provider in self.providers:
                    if provider not in self.running and self.reason.get(provider) == "省电":
                        gap, reason = self._tier(provider, now)
                        moved |= self._forward(provider, max(now, self.last_done[provider] + gap), reason)
            return moved

    def _forward(self, provider: str, when: float, reason: str) -> bool:
        if when < self.due[provider]:
            self.due[provider] = when
            self.reason[provider] = reason
            return True
        return False

    def request(self, providers: Iterable[str] | None, now: float, reason: str = "手动刷新") -> None:
        with self.lock:
            for provider in providers or self.providers:
                if reason in ("手动刷新", "设置页刷新", "账号", "已重新登录", "账号已切换"):
                    self.manual.add(provider)
                if provider in self.running:
                    previous = self.pending.get(provider)
                    if previous is None or now < previous[0]:
                        self.pending[provider] = (now, reason)
                else:
                    self._forward(provider, now, reason)

    def clock_jump(self, now: float) -> None:
        self.request(None, now, "唤醒后刷新")

    def take_due(self, now: float) -> list[str]:
        with self.lock:
            ready = [p for p in self.providers if p not in self.running and self.due[p] <= now]
            for provider in ready:
                self.generation[provider] += 1
                self.running.add(provider)
                if provider in self.manual:
                    self.forced.add(provider)
                    self.manual.discard(provider)
                self.started[provider] = now
                self.due[provider] = math.inf
            return ready

    def forced_read(self, provider: str) -> bool:
        with self.lock:
            return provider in self.forced

    def claim(self, provider: str) -> int | None:
        with self.lock:
            return self.generation[provider] if provider in self.running else None

    def completed(self, provider: str, snapshot: Any, now: float, duration: float | None = None,
                  *, generation: int | None = None) -> None:
        with self.lock:
            if generation is not None and (provider not in self.running or generation != self.generation[provider]):
                return
            self.running.discard(provider)
            self.forced.discard(provider)
            self.last_done[provider] = now
            if duration is not None and duration >= 0:
                self.duration[provider] = duration
            error = getattr(snapshot, "error", None)
            stale = getattr(snapshot, "stale", False)
            self.dormant[provider] = False
            if not error and not stale:
                stamps = [getattr(snapshot, "resets_at", None), getattr(snapshot, "secondary_resets_at", None)]
                stamps += [window.get("resets_at") for pool in getattr(snapshot, "pools", None) or []
                           if isinstance(pool, dict) for window in pool.get("windows") or (pool,)]
                self.resets[provider] = tuple(float(stamp) for stamp in stamps if stamp)
            if getattr(snapshot, "held", False):
                # A doubtful reading set aside is not a failure: no backoff and
                # never the long "no quota" pause; check again shortly.
                interval, reason = self._tier(provider, now)
                soon = provider in HELD_SOON
                self.due[provider] = now + (min(interval, HELD_RECHECK) if soon else interval)
                self.reason[provider] = "核对读数" if soon else reason
            elif error or stale:
                self.failures[provider] += 1
                delay = min(RETRY[min(self.failures[provider], len(RETRY)) - 1], IDLE[provider])
                reason = "重试"
                if signed_out(error):
                    delay, reason = max(SIGNED_OUT[provider], GIVE_UP[provider] or 0), "未登录"
                    self.dormant[provider] = True
                elif error and GIVE_UP[provider] and (no_plan(error) or (
                        self.failures[provider] > GIVE_UP_AFTER and figures(snapshot)[:2] == (None, None))):
                    # Repeated failures alone say "no quota here" only while
                    # none was ever read: a source still showing its last
                    # figures has one, and keeps the normal retries.
                    delay, reason = GIVE_UP[provider], ("无可用额度" if no_plan(error) else "多次失败")
                    self.dormant[provider] = True
                self.due[provider] = now + delay
                self.reason[provider] = reason
            else:
                self.failures[provider] = 0
                shown = figures(snapshot)
                self.unchanged[provider] = self.unchanged[provider] + 1 if shown == self.shown[provider] else 0
                self.shown[provider] = shown
                interval, reason = self._tier(provider, now)
                self.due[provider] = now + interval
                self.reason[provider] = reason
                used_up, reset = exhausted_reset(snapshot)
                if used_up:
                    lead, poll = NEAR_RESET[provider]
                    windows = [getattr(snapshot, "window_minutes", None), getattr(snapshot, "secondary_window_minutes", None)]
                    longest = max([w for w in windows if w] or [0]) or None
                    plan = exhausted_schedule(now, reset, longest, IDLE[provider], EXHAUSTED[provider], lead, poll)
                    if plan is not None:
                        self.due[provider], self.reason[provider] = plan
                        if self.hovered[provider]:      # someone is looking: hover cadence wins
                            self._forward(provider, now + interval, reason)
            resets = self.resets[provider] if not error else (
                getattr(snapshot, "resets_at", None), getattr(snapshot, "secondary_resets_at", None))
            for reset in resets:
                if reset and reset > now:
                    self._forward(provider, reset + RESET_DELAY, "额度重置")
            if provider in self.again:
                self.again.discard(provider)
                if not error and not stale and self.hovered[provider]:
                    self._forward(provider, now, "悬停")
            settled = self.settling.pop(provider, None)
            if settled is not None and not error and not stale:
                self._forward(provider, max(now, settled), "生成结束")
            pending = self.pending.pop(provider, None)
            if pending is not None:
                self._forward(provider, max(now, pending[0]), pending[1])

    def activity(self, provider: str, active: bool, finished: bool, now: float) -> bool:
        """Feed live generation state; returns True when a refresh moved earlier."""
        with self.lock:
            was = self.active[provider]
            self.active[provider] = active
            moved = False
            if self.dormant[provider] or self.failures[provider]:
                return False   # automatic activity must not bypass a retry delay
            if active and not was:
                # Not at once (the read would still show the old figure), but
                # within one active interval rather than the idle one.
                gap = self._gap(provider, ACTIVE[provider])
                moved |= self._forward(provider, max(now + gap, self.last_done[provider] + gap), "使用中")
            if finished or (was and not active):
                due = now + SETTLE[provider]
                if provider in self.running:
                    self.settling[provider] = min(due, self.settling.get(provider, due))
                moved |= self._forward(provider, due, "生成结束")
            return moved

    def hover(self, provider: str, on: bool, now: float) -> bool:
        """Pointer comes to this source's icon or panel: every hover reads now.
        A read already under way that began before the pointer came is followed
        by one more; one finished HOVER_REPEAT seconds ago counts as this look.
        Returns True when a read moved earlier."""
        with self.lock:
            was = self.hovered.get(provider, False)
            self.hovered[provider] = on
            if not on or was or self.dormant[provider] or self.failures[provider]:
                return False
            if provider in self.running:
                if now - self.started[provider] >= HOVER_REPEAT:
                    self.again.add(provider)
                return False
            return self._forward(provider, max(now, self.last_done[provider] + HOVER_REPEAT), "悬停")

    def next_wake(self, now: float) -> float:
        with self.lock:
            pending = [self.due[p] for p in self.providers if p not in self.running]
        if not pending:
            return MAX_SLEEP
        return max(0.2, min(MAX_SLEEP, min(pending) - now))

    def plan(self, provider: str, now: float) -> tuple[float | None, str]:
        """(seconds until the next read, reason); (0, "正在刷新") while reading,
        (None, "") when nothing is scheduled."""
        with self.lock:
            if provider not in self.due:
                return None, ""
            if provider in self.running:
                return 0.0, "正在刷新"
            due, reason = self.due[provider], self.reason[provider]
        return (None, "") if due == math.inf else (max(0.0, due - now), reason)

    def last_completed(self, provider: str) -> float:
        with self.lock:
            return self.last_done.get(provider, 0.0)

    def live_plans(self) -> dict[str, tuple[float | None, str, float]]:
        with self.lock:
            return {provider: (None if self.due[provider] == math.inf else self.due[provider],
                               "正在刷新" if provider in self.running else self.reason[provider],
                               self.last_done[provider]) for provider in self.providers}

    def describe(self, provider: str, now: float) -> str:
        with self.lock:
            if provider in self.running:
                return "正在刷新"
            due, reason = self.due[provider], self.reason[provider]
        if due == math.inf:
            return "等待刷新"
        left = due - now
        if left <= 1:
            return f"即将刷新（{reason}）"
        minutes = left / 60
        when = f"{int(left)} 秒" if left < 60 else (f"{minutes:.0f} 分钟" if minutes < 90 else f"{minutes / 60:.1f} 小时")
        return f"下次刷新约 {when}后（{reason}）"
