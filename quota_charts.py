"""The hover panel's quota curves and the window logic behind them (a
QuotaTray mixin): which windows a source has, which are in use, and the
burn-down chart of their history and forecast."""
from __future__ import annotations

import dataclasses
import time
from datetime import datetime

import agent_panel
import forecast as forecast_module
import providers as provider_registry
import usage_store
from reset_watch import by_card, planning_deadline
from quota_sources import mimo_tracker
from quota_windows import LOW_BALANCE, binding_window, pool_series, window_series, window_tones, planned_reset, percent_number
from tray_icons import locked_slots, locked_windows, quota_depleted, quota_exhausted


def provider_letter(provider: str) -> str:
    try:
        return provider_registry.get(provider).letter
    except KeyError:
        return "?"


def window_label(minutes: int | None) -> str:
    if not minutes:
        return ""
    if minutes == 10080:
        return "每周"
    if 524_000 <= minutes <= 528_000:
        return "年度"
    if minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟"


def pool_row(provider, pool, window, *, detail=False):
    label = pool.get("label") or pool.get("key") or "额度"
    minutes = window.get("window_minutes")
    period = "7 天" if minutes == 10080 else window_label(minutes)
    return (f"{label} · {period}" if detail and period else label, window.get("remaining_percent"),
            window.get("resets_at"), minutes, (pool_series(provider, pool, window),))


def pool_windows(pool, now):
    windows = pool.get("windows") or (pool,)
    locked = locked_windows([(w.get("remaining_percent"), w.get("resets_at"), w.get("window_minutes"))
                             for w in windows], now)
    return [w for index, w in enumerate(windows) if index not in locked]


def detail_windows(snapshot, now=None) -> list[tuple]:
    """All usable quota windows, with a separate history key for each."""
    provider = snapshot.provider
    if snapshot.pools:
        return [pool_row(provider, pool, window, detail=True)
                for pool in snapshot.pools for window in pool_windows(pool, now)]
    rows = [(window_label(snapshot.window_minutes) or "额度", snapshot.remaining_percent,
             snapshot.resets_at, snapshot.window_minutes, (window_series(provider, snapshot.window_minutes),))]
    if snapshot.secondary_window_minutes or snapshot.secondary_remaining_percent is not None:
        rows.append((window_label(snapshot.secondary_window_minutes) or "第二窗口", snapshot.secondary_remaining_percent,
                     snapshot.secondary_resets_at, snapshot.secondary_window_minutes, (provider + ":secondary",)))
    locked = locked_slots(snapshot, now)
    return [row for slot, row in enumerate(rows) if slot not in locked]


def chart_windows(provider, pool, tones):
    return [w for w in pool.get("windows") or (pool,)
            if tones.get(pool_series(provider, pool, w)) != "muted"]


def summary_windows(snapshot, now, history=None):
    """Rows for compact surfaces, retaining the original keys for history and details."""
    tones = window_tones(snapshot, now, history)
    return [row for row in detail_windows(snapshot, now) if tones.get(row[4][0]) != "muted"]


SHORT_ONLY_POOLS = {"claude_gpt"}     # the user wants only the 5 hours of these on the panel


def shown_windows(provider, pool, tones, now) -> list[dict]:
    """The windows of a pool the Windows panel shows: the usable ones, or only
    the 5 hours. Its week still takes over once that is what stops the work."""
    usable = [w for w in pool_windows(pool, now) if tones.get(pool_series(provider, pool, w)) != "muted"]
    if pool.get("key") in SHORT_ONLY_POOLS:
        return [w for w in usable if w.get("window_minutes") == 300 and w.get("remaining_percent") is not None] or usable
    return usable


def pool_columns(snapshot, now, tones) -> list[tuple]:
    """A column per shown window of every pool; the lowest of each pool when
    they do not all fit."""
    shown = [(pool, shown_windows(snapshot.provider, pool, tones, now)) for pool in snapshot.pools]
    if len(shown) < sum(len(windows) for _, windows in shown) <= agent_panel.MAX_COLUMNS:
        return [pool_row(snapshot.provider, pool, window, detail=True) for pool, windows in shown for window in windows]
    return [pool_row(snapshot.provider, pool, binding_window({"windows": windows})) for pool, windows in shown[:3]]


def panel_windows(snapshot, now=None, history=None, *, periods=False) -> list[tuple]:
    """One column per independent pool, or the source's ordinary windows.
    `periods`: a column for each of a pool's shown windows where they fit."""
    if snapshot is None:
        return []
    if snapshot.provider == "mimo":
        return [("套餐额度", snapshot.display_remaining, snapshot.resets_at, snapshot.window_minutes, ("mimo",))]
    now = time.time() if now is None else now
    if snapshot.pools:
        tones = window_tones(snapshot, now, history)
        if periods:
            return pool_columns(snapshot, now, tones)
        return [pool_row(snapshot.provider, pool, binding_window({"windows": chart_windows(snapshot.provider, pool, tones)}))
                for pool in snapshot.pools[:3]]
    rows = summary_windows(snapshot, now, history)
    if rows and rows[0][0] == "额度":
        rows[0] = ("当前", *rows[0][1:])
    return rows


def _clock(stamp, now):
    """Local calendar time, including the day across midnight (also across DST)."""
    at = datetime.fromtimestamp(stamp)
    days = (at.date() - datetime.fromtimestamp(now).date()).days
    prefix = "" if days == 0 else "明天 " if days == 1 else at.strftime("%m/%d ")
    return prefix + at.strftime("%H:%M")


def _short_exhaustion(end, reset, now):
    """A bare clock is the next time it reads so: today, or the day of the reset
    in the heading within 24 hours. Any other day is named."""
    if end - now < 60:
        return "即将用完"
    at = datetime.fromtimestamp(end)
    today = datetime.fromtimestamp(now)
    same_day = at.date() == datetime.fromtimestamp(reset).date()
    if at.date() == today.date() or (same_day and end - now < 86400 and at.time() < today.time()):
        return "约 " + at.strftime("%H:%M") + " 用完"
    return _clock(end, now) + " 左右用完"


def reset_plan(snapshot, windows, deadline, now, history, state):
    """Put the deadline in the quota heading. Keep the full notice and estimates
    for help and accessibility. The history still uses the real cycle.
    A reset card resets nothing by itself: its headings stay empty, which
    leaves each column its usual countdown, tagged 重置卡 where it runs to
    the card's last moment (reset_watch.deadline_tag)."""
    if (not deadline or deadline <= now or not windows or not snapshot or snapshot.provider not in ("codex", "claude")
            or snapshot.stale or snapshot.held or snapshot.error or snapshot.pools
            or state not in (None, "near", "near_working")):
        return None
    names = {300: "5h 限额", 10080: "周额度"}
    if any(minutes not in names or left is None or left <= 0 or (left < 100 if not reset else reset <= now)
           for _, left, reset, minutes, _ in windows):
        return None
    affected = [names[minutes] for _, _, reset, minutes, _ in windows if reset == deadline]
    if not affected:
        return None
    scope = "、".join(affected) + " · " if len(affected) < len(windows) else ""
    notice = _clock(deadline, now) + " 前重置"
    card = by_card(snapshot.provider)
    shared = len(affected) > 1 and not card
    rows, runouts = [], []
    for _, left, reset, minutes, series in windows:
        period = "5h" if minutes == 300 else "每周"
        if reset == deadline:
            heading = period if shared else ("5h · " if minutes == 300 else "") + notice
            hint = names[minutes] + (f" · 重置卡 {_clock(deadline, now)} 前有效，需手动使用" if card
                                     else " · 官方预告 " + notice)
        elif not reset:                     # not started: no time to count down to, nothing to estimate
            heading, hint = period, names[minutes] + " · 下次使用时开始计时"
        else:
            regular = _clock(reset, now) + " 重置"
            heading = period + " · " + regular
            hint = names[minutes] + " · " + regular
        estimate, short = "", ""
        exhausts_at = None
        if history is not None and reset:
            secondary = series[0] == snapshot.provider + ":secondary"
            projection = history.forecast_for(snapshot, now, secondary=secondary, deadline=deadline)
            end = projection.exhausts_at
            if projection.before_reset and end and now < end < reset:
                estimate = "即将用完" if end - now < 60 else "预计" + _clock(end, now) + " 用完"
                short = _short_exhaustion(end, reset, now)
                exhausts_at = end
                runouts.append((end, len(rows)))
            elif (balance := forecast_module.left_at_reset(projection, now, left, reset)) is not None:
                value = percent_number(balance)
                estimate = f"重置时约剩 {value}%"
                if value != percent_number(left):
                    short = f"届时约剩 {value}%"
        rows.append(agent_panel.PlanReading("" if card else heading, hint, short, estimate, exhausts_at))
    return agent_panel.QuotaPlan(scope + notice, tuple(rows), shared, min(runouts)[1] if runouts else None)


def menu_summary(snapshot, now: float, history=None) -> str:
    """One line for both tray menus. Keep diagnostics and extra metrics in details."""
    rows = panel_windows(snapshot, now, history)
    parts = [snapshot.label]
    known = [(name, left) for name, left, *_ in rows if left is not None]
    if not known:
        parts.append("读取中" if snapshot.error == "正在读取…" else "额度未知")
    elif snapshot.pools:
        name, left = min(known, key=lambda row: row[1])
        label = "最低" if len(known) > 1 else name if name != snapshot.label else "剩余"
        parts.append(f"{label} {percent_number(left)}%")
    else:
        for name, left in known:
            label = "剩余" if name in ("当前", "套餐额度") else name
            parts.append(f"{label} {percent_number(left)}%")
    if snapshot.held:
        parts.append("待核对")
    elif snapshot.stale or (known and snapshot.error):
        parts.append("旧数据")
    elif snapshot.provider == "codex" and any(left <= 0 for _, left in known) and (snapshot.credits_balance or 0) > 0:
        parts.append("有购买额度")
    return " · ".join(parts)


SPARE_HINTS = 2                 # "use it before it resets" rows in the hint, at most
SPARE_FRESH_SECONDS = 2 * 3600  # a reading older than this says nothing about the quota left
SPARE_OTHER_EMPTY = LOW_BALANCE  # Don’t suggest a source with a low 5 h balance.
SPARE_NAMES = {"codex": "Codex", "claude": "Claude", "grok": "Grok", "gemini": "Gemini", "mimo": "MiMo"}


def weekly_series_name(snapshot) -> str | None:
    """The quota-history series of a source's weekly window: its only window
    (Grok) or its second one (Codex, Claude Code); None without one."""
    if snapshot is None:
        return None
    if snapshot.pools:
        return None
    if snapshot.window_minutes == 10080:
        return window_series(snapshot.provider, snapshot.window_minutes)
    if snapshot.secondary_window_minutes == 10080:
        return f"{snapshot.provider}:secondary"
    return None


class ChartData:
    """Needs from the tray: snapshots, performance, agents, tps_monitor,
    history."""

    CHART_VIEW_MAX = 5 * 3600        # The solid line: the live window, at most its last 5 hours.
    CHART_POINTS = 160
    CHART_RECENT_SECONDS = 30 * 60  # keep completed work visible long enough to inspect its trend

    def source_working(self, provider: str) -> bool:
        data = (getattr(self, "performance", None) or {}).get("providers", {}).get(provider, {})
        return bool(data.get("active_sessions", 0) or any(
            agent.get("live") and agent.get("provider") == provider for agent in getattr(self, "agents", [])))

    def exhausted_state(self, provider: str) -> tuple[str | None, tuple[int, ...]]:
        """Low-quota warnings versus genuinely depleted subscription windows."""
        snapshot = self.snapshots.get(provider)
        if snapshot is None or snapshot.stale or snapshot.held or snapshot.error or provider == "mimo" or snapshot.pools:
            return None, ()
        values = (snapshot.remaining_percent, snapshot.secondary_remaining_percent)
        locked = locked_slots(snapshot)          # both empty: only the longer one decides when work goes on
        empty = tuple(slot for slot, value in enumerate(values) if quota_depleted(value) and slot not in locked)
        if not empty:
            near = tuple(slot for slot, value in enumerate(values) if quota_exhausted(value, provider))
            return (("near_working" if self.source_working(provider) else "near"), near) if near else (None, ())
        if provider == "codex" and snapshot.credits_balance is not None and snapshot.credits_balance > 0:
            return "paid", empty
        if self.source_working(provider):
            now = time.time()
            events = getattr(getattr(self, "tps_monitor", None), "events", ())
            if provider == "claude" and snapshot.updated_at and any(
                    event.provider == "claude" and event.output_tokens > 0 and
                    max(now-120, snapshot.updated_at-5) <= event.ended_at <= now+5 for event in events):
                return "inferred", empty
            return "working", empty
        return "blocked", empty

    def codex_quota_mode(self, snapshot=None, now=None) -> bool:
        snapshot = snapshot or self.snapshots.get("codex")
        if snapshot is None or snapshot.stale or snapshot.held or snapshot.error or not self.source_working("codex"):
            return False
        windows = panel_windows(snapshot, now)
        five = next((w for w in windows if w[3] == 300 and w[1] is not None), None)
        week = next((w for w in windows if w[3] == 10080 and w[1] is not None), None)
        # A countdown icon is only an early warning. Keep the real five-hour
        # curve until that window reaches zero and work continues.
        return bool(five and quota_depleted(five[1]) and week and not quota_depleted(week[1]))

    def active_sources(self, now: float) -> dict[str, set[str]]:
        """Sources working now or with real output in the last half hour, and
        the (lower-cased) models they ran."""
        active: dict[str, set[str]] = {}
        for agent in getattr(self, "agents", []):
            if agent.get("live") and agent.get("provider") in self.snapshots:
                active.setdefault(agent["provider"], set()).add(str(agent.get("model") or "").lower())
        for key, data in self.performance.get("providers", {}).items():
            if data.get("active_sessions", 0) > 0 and key in self.snapshots:
                active.setdefault(key, set())
        monitor = getattr(self, "tps_monitor", None)
        for event in getattr(monitor, "events", ()):
            if (event.provider in self.snapshots and event.output_tokens > 0
                    and now - self.CHART_RECENT_SECONDS <= event.ended_at <= now + 5):
                active.setdefault(event.provider, set()).add((event.model or "").lower())
        desktop_use = getattr(monitor, "claude_desktop_last_use", 0.0)
        if "claude" in self.snapshots and desktop_use > 0 and now - self.CHART_RECENT_SECONDS <= desktop_use <= now + 5:
            active.setdefault("claude", set())
        return active

    def live_models(self, provider: str) -> set[str]:
        """Only models tied to current work; recent completed sessions do not mark a pool active."""
        return {str(agent.get("model") or "").lower() for agent in getattr(self, "agents", [])
                if agent.get("live") and agent.get("provider") == provider and agent.get("model")}

    @staticmethod
    def pool_keys(models) -> set[str]:
        """Gemini pools the given models draw from."""
        keys = set()
        for model in models:
            model = model.lower()
            if "argon" in model:
                keys.add("argon")
            elif any(name in model for name in ("claude", "opus", "sonnet", "haiku", "gpt", "anthropic", "openai")):
                keys.add("claude_gpt")
            elif "gemini" in model:
                keys.add("gemini")
        return keys

    def _chart_rows(self, snapshot, now, active):
        """A stable series per window. The overview picks one per model,
        while inspection can reach the other periods without changing it."""
        provider = snapshot.provider
        tones = window_tones(snapshot, now, self.history)
        if snapshot.pools:
            live = self.pool_keys(active.get(provider, ()))
            for slot, pool in enumerate(snapshot.pools):
                visible = [w for w in pool_windows(pool, now)
                           if tones.get(pool_series(provider, pool, w)) != "muted"]
                # The overview's line is a window the header shows too.
                header = shown_windows(provider, pool, tones, now) if getattr(self, "pool_periods", False) else visible
                binding = binding_window({"windows": header})
                for w in visible:
                    row = pool_row(provider, pool, w)
                    name = row[0]
                    label = name if name == "Gemini" else f"Gemini · {name}"
                    idle = provider not in active or (pool.get("key") not in live and
                                                     (len(snapshot.pools) > 1 or bool(live)))
                    yield slot, row, name, label, idle, w is binding
            return
        rows = detail_windows(snapshot, now) if "muted" in tones.values() else panel_windows(snapshot, now, self.history)
        weekly_low = any(tones.get(row[4][0]) == "muted" for row in rows)
        quota_mode = provider == "codex" and self.codex_quota_mode(snapshot, now)
        preferred = 10080 if quota_mode or weekly_low else 300
        selected = None
        if provider in ("codex", "claude"):
            selected = next((i for i, row in enumerate(rows) if row[3] == preferred and row[1] is not None), None)
        for slot, row in enumerate(rows):
            if tones.get(row[4][0]) == "muted":
                continue
            name = SPARE_NAMES.get(provider, provider)
            label = name if provider in ("mimo", "grok") else f"{provider_registry.get(provider).label} · {row[0]}"
            if quota_mode and slot == selected:
                label += "（5 小时已用完）"
            yield slot, row, name, label, provider not in active, selected is None or slot == selected

    def burn_chart(self, provider: str, now: float) -> "agent_panel.BurnChart | None":
        """Global trends plus the individual selectable windows on every icon."""
        if self.history is None:
            return None
        active = self.active_sources(now)
        candidates, options = [], []
        snapshots = dict(self.snapshots)
        for key in provider_registry.tray_positions(snapshots):
            snapshot = snapshots[key]
            if snapshot is None:
                continue
            deadline = planning_deadline(self, key, now)
            pooled = len(panel_windows(snapshot, now, self.history)) > 1
            for slot, row, group, label, idle, included in self._chart_rows(snapshot, now, active):
                _, remaining, reset, minutes, names = row
                if remaining is None:
                    continue
                series_key = names[0]
                recorded = self.history.samples(series_key)
                updated = snapshot.updated_at
                uncertain = snapshot.stale or snapshot.held or snapshot.error
                if updated:
                    recorded = [s for s in recorded if s.at <= updated]
                rate = None
                if not idle and not uncertain and (not reset or reset > now):
                    rate = forecast_module.forecast(recorded, now, remaining, reset, minutes).rate_per_hour
                    if key == "mimo":
                        view = mimo_tracker().view(now)
                        if view.pace_daily and view.total:
                            rate = view.pace_daily / view.total * 100 / 24
                points, _ = forecast_module.history_curve(recorded, now - self.CHART_VIEW_MAX, now, minutes)
                if not points or (updated and points[-1][0] < updated <= now):
                    points.append((float(min(now, updated or now)), float(remaining)))
                period = window_label(minutes) or "额度"
                reset = planned_reset(reset, deadline)
                series = agent_panel.BurnSeries(label, slot,
                    tuple((round(t, 1), round(r, 2)) for t, r in points),
                    None if rate is None else round(rate, 3), float(reset) if reset else None,
                    provider_letter(key), pooled, idle=bool(idle or uncertain), key=series_key,
                    group=group, period=period, stale=bool(uncertain), window_minutes=minutes)
                options.append(series)
                if included:
                    candidates.append(series)
        if not candidates:
            return None
        minutes = agent_panel.burn_span([s.points for s in candidates], now, getattr(self, "burn_minutes", None))
        self.burn_minutes = minutes
        back = minutes * 60
        step = max(5.0, min(30.0, back / 60))
        shown = float(round(now / step) * step)
        keep = shown - max(back, agent_panel.BURN_DWELL_BEATS[-1][0] * 60)
        fitted = {s.key: self._fit_points(s, keep) for s in options}
        return agent_panel.BurnChart(shown - back, shown + agent_panel.burn_future(back), shown,
                                     tuple(fitted[s.key] for s in candidates), options=tuple(fitted.values()))

    def _fit_points(self, series: "agent_panel.BurnSeries", start: float) -> "agent_panel.BurnSeries":
        """Readings from just before the view on, thinned to CHART_POINTS
        evenly over the view; reset steps and the latest reading stay."""
        points = list(series.points)
        before = [index for index, (t, _r) in enumerate(points) if t < start]
        points = points[before[-1]:] if before else points
        if len(points) > self.CHART_POINTS:
            steps = {i for i in range(1, len(points)) if points[i][1] > points[i - 1][1] + 1}
            steps |= {i - 1 for i in steps}
            # Reserve both ends, then distribute the remaining budget over
            # the whole timeline. A burst of resets must not cut off the tail.
            last = len(points) - 1
            keep = {0, last}
            for candidates in (sorted(steps - keep), [i for i in range(1, last) if i not in steps]):
                count = min(self.CHART_POINTS - len(keep), len(candidates))
                keep.update(candidates[int((i + 0.5) * len(candidates) / count)] for i in range(count))
            keep = sorted(keep)
            points = [points[i] for i in keep]
        return dataclasses.replace(series, points=tuple(points))

    def reset_spares(self, now: float) -> list[dict]:
        """Weekly windows (Gemini: each pool) that will reset with quota
        unused (usage_store.weekly_spare: within a day and a half, at least a
        fifth left at the pace of their own readings), soonest reset first:
        {"provider", "pool", "reset_at", "spare"}. A source whose other
        window is used up cannot take more work now and is left out."""
        found = []
        for provider, snapshot in self.snapshots.items():
            if (snapshot is None or snapshot.stale or snapshot.error or snapshot.held or not snapshot.updated_at
                    or now - snapshot.updated_at > SPARE_FRESH_SECONDS):
                continue
            windows = []
            if snapshot.pools:
                for pool in snapshot.pools:
                    rows = pool_windows(pool, now)
                    if any(w.get("window_minutes") == 300 and (w.get("remaining_percent") or 0) <= SPARE_OTHER_EMPTY for w in rows):
                        continue
                    for w in rows:
                        if w.get("window_minutes") == 10080:
                            label, left, reset, _, names = pool_row(provider, pool, w)
                            windows.append((names[0], label, left, reset))
            elif (name := weekly_series_name(snapshot)) is not None:
                weekly = snapshot.window_minutes == 10080
                other = None if weekly else snapshot.remaining_percent
                if other is not None and other <= SPARE_OTHER_EMPTY:
                    continue
                windows = [(name, "", snapshot.remaining_percent if weekly else snapshot.secondary_remaining_percent,
                            snapshot.resets_at if weekly else snapshot.secondary_resets_at)]
            for name, pool, remaining, resets_at in windows:
                readings = self.history.samples(name) if self.history is not None else []
                if not readings and pool and resets_at and self.history is not None:
                    # A legacy pool mixed periods. Reuse only unambiguously
                    # weekly rows of this cycle, never those near a 5 h reset.
                    readings = [s for s in self.history.samples(name.rsplit(":", 1)[0])
                                if forecast_module.same_window(s.resets_at, resets_at)
                                and resets_at - s.at > 300 * 60 + forecast_module.RESET_TOLERANCE]
                # Do not recommend spending extra on a promise that has not landed.
                if planned_reset(resets_at, planning_deadline(self, provider, now)) != resets_at:
                    continue
                spare = usage_store.weekly_spare(readings, now, remaining, resets_at)
                if spare is not None:
                    found.append({"provider": provider, "pool": pool, "reset_at": spare["reset_at"], "spare": spare["spare"]})
        return sorted(found, key=lambda item: item["reset_at"])

    def codex_reset_hint(self, now: float) -> str:
        """One decision for someone working elsewhere. Only a dated automatic
        reset that advances a real window can change that decision."""
        item = self.snapshots.get("codex")
        if (not item or item.error or item.stale or item.held or item.pools or not item.updated_at
                or not 0 <= now - item.updated_at <= SPARE_FRESH_SECONDS):
            return ""
        restored = getattr(self, "codex_restored", None)
        if (restored and restored[1] == item.account and 0 <= now - restored[0] < 180
                and item.display_remaining and item.display_remaining > 0):
            return f"Codex 已恢复可用，当前剩余 {percent_number(item.display_remaining)}%"
        due = planning_deadline(self, "codex", now)
        if not due or due - now > 86400:
            return ""
        rows = summary_windows(item, now, self.history)
        if not rows or any(left is None for _, left, *_ in rows):
            return ""
        when = _clock(due, now)
        empty = [reset for _, left, reset, *_ in rows if left <= 0]
        if empty:
            if not any(reset and reset > due for reset in empty):
                return ""
            note = "，可用购买额度" if (item.credits_balance or 0) > 0 else ""
            return f"Codex 订阅额度已用完{note}，预告 {when} 前重置"
        # Keep a regular reset that occurs before the announcement.
        affected = [row for row in rows if row[2] and row[2] > due and row[3] in (300, 10080)]
        if not affected:
            return ""
        soon, spare = [], []
        for _, left, _, minutes, keys in affected:
            label = "周额度" if minutes == 10080 else "5h 额度"
            projection = self.history.forecast_for(item, now, secondary=keys[0] == "codex:secondary",
                                                   deadline=due) if self.history else None
            if projection and projection.before_reset:
                end = projection.exhausts_at
                if end and now < end < due and end - now <= 3600:
                    soon.append((end, f"Codex {label}剩 {percent_number(left)}%，约 {_clock(end, now)} 用完，预告 {when} 前重置"))
                continue
            if due - now > 3600 or minutes != 10080:
                continue
            estimate = forecast_module.left_at_reset(projection, now, left, due) if projection else None
            if estimate is not None and estimate >= forecast_module.SPARE_PERCENT:
                spare.append(f"Codex 预告 {when} 前重置，届时周额度约剩 {percent_number(estimate)}%")
            elif estimate is None and left >= 50:
                spare.append(f"Codex 预告 {when} 前重置，周额度现剩 {percent_number(left)}%")
        if soon:
            return min(soon)[1]
        if spare and all(left > SPARE_OTHER_EMPTY for _, left, *_ in rows):
            return spare[0]
        return ""

    def claude_card_hint(self, now: float) -> str:
        """Claude's reset card does nothing by itself: say so once it helps, or on its last day."""
        item = self.snapshots.get("claude")
        due = planning_deadline(self, "claude", now)
        if (not due or item.error or item.stale or item.held or not item.updated_at
                or not 0 <= now - item.updated_at <= SPARE_FRESH_SECONDS):
            return ""
        if any(quota_depleted(left) for left in (item.remaining_percent, item.secondary_remaining_percent)):
            return f"Claude 额度已用完，可用重置卡恢复（{_clock(due, now)} 前有效）"
        return f"Claude 重置卡还没用，{_clock(due, now)} 到期" if due - now <= 86400 else ""

    def spare_hints(self, now: float) -> tuple:
        """Hint rows (kind "spare", provider, text) for reset_spares: which
        quota to use first before it resets unused; at most SPARE_HINTS."""
        rows = []
        for item in self.reset_spares(now)[:SPARE_HINTS]:
            name = SPARE_NAMES.get(item["provider"], item["provider"])
            if item["pool"]:
                name += " 的 " + ("Gemini 模型" if item["pool"] == "Gemini" else item["pool"])
            rows.append(("spare", item["provider"], f"优先用 {name}：{forecast_module.duration_text(item['reset_at'] - now)}"
                                                   f"后重置，照现在的用法还会剩约 {item['spare']:.0f}%"))
        return tuple(rows)

    def weekly_windows(self) -> dict:
        """provider -> (quota readings, remaining %, resets_at) of its weekly
        window: Grok's only window, Codex's and Claude Code's second one."""
        found = {}
        for provider, snapshot in self.snapshots.items():
            name = weekly_series_name(snapshot)
            if name is None:
                continue
            if snapshot.window_minutes == 10080:
                remaining, resets_at = snapshot.remaining_percent, snapshot.resets_at
            else:
                remaining, resets_at = snapshot.secondary_remaining_percent, snapshot.secondary_resets_at
            readings = self.history.samples(name) if self.history is not None else []
            found[provider] = (readings, None if snapshot.stale else remaining, resets_at)
        return found
