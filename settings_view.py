"""Settings view data shared with macOS, and Pillow charts for the Tk window."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable

from PIL import Image, ImageDraw

from detail_card import MUTED_TEXT, SECONDARY_TEXT, TEXT, ui_font
from forecast import Sample, current_window, duration_text, forecast, pace_text, time_left_share
from pricing import money
from quota_charts import detail_windows
from quota_windows import percent_number, window_tones, planned_reset
from reset_watch import by_card
from icon_art import AMBER, CLAY, accent

# Window palette (Tk wants hex).
# Three depths, each a step lighter: the window (BG), the sidebar and footer
# bar (SIDEBAR), and the cards on them (SURFACE); fields sink below their card.
BG = "#101722"
SIDEBAR = "#111c2a"
SURFACE = "#162231"
SURFACE_HI = "#23344a"
BORDER = "#2b3d51"
INK = "#e9f1fa"
INK_2 = "#a7bacf"
INK_3 = "#8c9eb8"
FIELD = "#121d2a"
GREEN = "#74d9ec"
WARN = "#ffcb80"

CARD_W = 240
CARD_RGB = (22, 34, 49, 255)
CARD_EDGE = (43, 61, 81, 255)
MONITOR_COLORS = {"codex": GREEN, "claude": "#e5a48d", "gemini": "#c0adf2", "grok": "#b9c9dd", "mimo": "#f5a369"}


def monitor_color(provider: str) -> str:
    return MONITOR_COLORS.get(provider, GREEN)


def percent(value: float) -> str:
    return percent_number(value, 1) + "%"


def detail_outlook(tray, snapshot, now):
    """Include comfortable windows, using the same reset and rate as the tray."""
    if snapshot.display_remaining is None or snapshot.stale or snapshot.error or snapshot.held:
        return "", "unknown"
    text, tone = tray.headline_forecast(snapshot.provider)
    if snapshot.provider == "codex" and hasattr(tray, "window_outlooks"):
        items = tray.window_outlooks("codex", now)
        rates = []
        for label, prediction, remaining, reset, minutes in items:
            if not prediction or not prediction.rate_per_hour or not remaining or (reset and reset <= now):
                continue
            per_day = (minutes or 0) >= 1440
            rate = prediction.rate_per_hour * (24 if per_day else 1)
            window = "周额度" if label == "每周" else label + "额度"
            rates.append(f"{window}{'日均' if per_day else '每小时'}约用 {percent(rate)}")
        if rates:
            text = "，".join(rates) + "。" + text
    return text, tone


def credit_details(tray, snapshot, now):
    watch = getattr(tray, "credit_watch", None)
    if snapshot.provider == "codex" and watch is not None:
        return watch.view(snapshot, now)
    return None


def mix(top, amount, base=CARD_RGB):
    """Opaque blend onto the card: draw calls replace pixels, they do not composite."""
    return tuple(round(b + (t - b) * amount) for b, t in zip(base[:3], top[:3])) + (255,)


IVORY_RGB = (240, 238, 230)
TRACK_RGB = mix(IVORY_RGB, .11)
RULE = mix(IVORY_RGB, .07)
TONE_COLORS = {"danger": CLAY, "warn": AMBER, "ok": SECONDARY_TEXT, "idle": MUTED_TEXT, "unknown": MUTED_TEXT}
def hex_color(rgba) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgba[:3])


def countdown(timestamp: float | None, now: float | None = None) -> str:
    if not timestamp:
        return ""
    delta = int(timestamp - (now or time.time()))
    if delta <= 0:
        return "已到重置时间"
    days, rest = divmod(delta, 86400)
    hours, rest = divmod(rest, 3600)
    if days:
        return f"{days} 天 {hours} 小时后重置"
    if hours:
        return f"{hours} 小时 {rest // 60} 分后重置"
    return f"{max(1, rest // 60)} 分钟后重置"


def detail_quota_rows(snapshot, now: float, deadline=None, history=None) -> list[tuple[str, float | None, str, float | None]]:
    """(title, remaining %, when it resets and how that compares with an even pace, share of the window's
    time still left 0..1, None when the reset is unknown)."""
    rows = []
    tones = window_tones(snapshot, now, history)
    for label, remaining, regular, minutes, keys in detail_windows(snapshot, now):
        reset = planned_reset(regular, deadline)
        if reset and reset > now:
            local = time.localtime(reset)
            day = time.strftime("%H:%M", local) if local[:3] == time.localtime(now)[:3] else time.strftime("%m/%d %H:%M", local)
            reset_label = f"{countdown(reset, now)} · {day}"
        elif reset:
            reset_label = "已到重置时间，待读取"
        elif remaining == 100 and not (snapshot.stale or snapshot.error):
            reset_label = "重置尚未排定"
        else:
            reset_label = "重置时间未知"
        tone = tones.get(keys[0])
        share = None if deadline or tone == "muted" else time_left_share(reset, minutes, now)
        note = "受周额度限制" if tone == "muted" else "低额度" if tone == "low" else pace_text(remaining, share)
        if reset != regular:
            # A card resets nothing by itself: its time is how long it can be used.
            reset_label = (f"重置卡 {reset_label.replace('后重置', '内有效')} 前" if by_card(snapshot.provider)
                           else "按预告估算 · " + reset_label)
        rows.append((label, remaining, " · ".join(filter(None, (reset_label, note))), share))
    return rows


@dataclass(frozen=True)
class OverviewMetric:
    label: str
    value: str
    context: str
    tone: str = INK
    provider: str | None = None


IN_USE_SECONDS = 120               # output this recent marks an agent as in use (the tray's own quiet span)


def last_output(events: Iterable[Any], providers: Iterable[str], now: float) -> dict[str, float]:
    """When each source last replied (an output event that counts toward its rate)."""
    keys = set(providers)
    last: dict[str, float] = {}
    for event in events:
        provider, ended = getattr(event, "provider", None), getattr(event, "ended_at", 0) or 0
        if provider in keys and ended <= now and getattr(event, "count_in_rate", True) \
                and (getattr(event, "output_tokens", 0) or 0) > 0 and ended > last.get(provider, 0):
            last[provider] = ended
    return last


def in_use(last: dict[str, float], now: float, window: float = IN_USE_SECONDS) -> tuple[str, ...]:
    """The sources an agent is working in right now, the most recent first."""
    return tuple(sorted((p for p, at in last.items() if now - at <= window), key=lambda p: -last[p]))


def ago_text(seconds: float) -> str:
    if seconds < 90:
        return "刚刚"
    if seconds < 3600:
        return f"{round(seconds / 60)} 分钟前"
    return f"{seconds / 3600:.0f} 小时前"


@dataclass(frozen=True)
class QuotaTrend:
    """One quota window's last 30 minutes and its outlook: the readings behind
    the overview's 额度变化 and 预计用尽 tiles, and the charts on them."""
    provider: str
    slot: int
    label: str
    name: str                       # "Codex · 5 小时"
    remaining: float
    reset: float | None
    points: tuple                   # (time, remaining %) of the last 30 minutes, oldest first
    rate: float | None              # % per hour
    exhausts_at: float | None
    before_reset: bool | None
    basis: str
    paid: bool

    @property
    def first(self) -> float | None:
        return self.points[0][1] if len(self.points) > 1 else None

    @property
    def last(self) -> float | None:
        return self.points[-1][1] if len(self.points) > 1 else None

    @property
    def change(self) -> float | None:
        """Points of quota used in the last 30 minutes (nil without two readings)."""
        return None if self.first is None else self.first - self.last

    @property
    def runs_out(self) -> bool:
        return self.exhausts_at is not None and (self.remaining <= 0 or self.before_reset is True)


TREND_SECONDS = 1800


def quota_trends(snapshots, history, names, now, deadlines=None) -> list[QuotaTrend]:
    """Every window with a fresh reading, as the overview tiles read them."""
    out = []
    for provider, snapshot in snapshots.items():
        if snapshot.stale or snapshot.error or snapshot.held:
            continue
        tones = window_tones(snapshot, now, history)
        deadline = (deadlines or {}).get(provider)
        for slot, (label, remaining, reset, minutes, series) in enumerate(detail_windows(snapshot, now)):
            if series and tones.get(series[0]) == "muted":
                continue
            if remaining is None or (reset and reset <= now):
                continue
            series = series[0] if series else None
            samples = history.samples(series) if history is not None and series else []
            if snapshot.updated_at and (not samples or snapshot.updated_at > samples[-1].at):
                samples = [*samples, Sample(snapshot.updated_at, 100 - remaining, reset)]
            window = current_window((sample for sample in samples if sample.at <= now), reset)
            recent = [sample for sample in window if now - TREND_SECONDS <= sample.at <= now]
            # The panel's own forecast, so the two never name different times.
            prediction = forecast(window, now, remaining, reset, minutes, deadline=deadline)
            reset = planned_reset(reset, deadline)
            out.append(QuotaTrend(
                provider, slot, label, f"{names.get(provider, provider)} · {label}", float(remaining),
                float(reset) if reset else None,
                tuple((float(sample.at), max(0.0, 100.0 - sample.used)) for sample in recent),
                prediction.rate_per_hour, prediction.exhausts_at, prediction.before_reset, prediction.basis,
                bool(snapshot.credits_balance and snapshot.credits_balance > 0)))
    return out


def overview_metrics(snapshots, history, outputs, names, now, active=(), last=None, deadlines=None) -> tuple[OverviewMetric, ...]:
    """Which agent is in use comes first; output and limit changes are separate
    signals. Forecasts use that limit's own history."""
    leaders = [(provider, amount) for provider, amount in outputs.items() if amount > 0]
    total = sum(value for _, value in leaders)
    top = OverviewMetric("近 30 分钟输出", "—", "暂无输出记录")
    active = [provider for provider in active if provider in names]
    if active:
        provider = active[0]
        amount = outputs.get(provider, 0)
        share = f" · 占 {amount / total * 100:.0f}%" if total and 0 < amount < total else ""
        parts = [f"近 30 分钟 {tokens_text(amount)} tokens{share}"]
        if len(active) > 1:
            parts.append("同时在用 " + "、".join(names[p] for p in active[1:]))
        top = OverviewMetric("正在使用", names[provider], " · ".join(parts), monitor_color(provider), provider)
    elif leaders:
        provider, amount = max(leaders, key=lambda item: item[1])
        when = (last or {}).get(provider)
        top = OverviewMetric("最近使用", names[provider],
                             (f"{ago_text(now - when)} · " if when else "") + f"近 30 分钟 {tokens_text(amount)} tokens",
                             INK, provider)

    trends = quota_trends(snapshots, history, names, now, deadlines)
    # Every window with two readings in the 30 minutes: the biggest drop shows,
    # however small ("−0.4%"); none used reads "0%".
    drops = [(t.change, t.name, t.provider, t.first, t.last) for t in trends if t.change is not None]
    runs = [(t.exhausts_at, t.name, t.provider, t.remaining, t.basis, t.paid) for t in trends if t.runs_out]
    resets = [(t.reset, t.name, t.provider) for t in trends if t.reset]

    drop = OverviewMetric("近 30 分钟额度变化", "—", "暂无可比较读数")
    if drops:
        change, name, provider, start, end = max(drops, key=lambda item: item[0])
        # From the readings as shown, so "15.9% → 15.8%" reads −0.1%, not 0%.
        shown = max(round(round(start, 1) - round(end, 1), 1), 0.0)
        drop = OverviewMetric(drop.label, f"−{percent(shown)}" if shown > 0 else "0%",
                              f"{name} · {percent(start)} → {percent(end)}", provider=provider)
    if runs:
        eta, name, provider, remaining, basis, paid = min(runs, key=lambda item: (item[-1], item[0]))
        value = ("套餐额度已用完" if paid else "额度已用完") if remaining <= 0 else f"约 {duration_text(eta - now)}后用完"
        context = (f"{name} · 可用积分" if paid else name) if remaining <= 0 else f"{name} · {basis}"
        focus = OverviewMetric("预计用尽" if remaining > 0 else "额度状态", value, context, WARN, provider)
    elif resets:
        reset, name, provider = min(resets, key=lambda item: item[0])
        stamp = time.localtime(reset)
        value = time.strftime("%H:%M" if stamp[:3] == time.localtime(now)[:3] else "%m/%d %H:%M", stamp)
        planned = reset == (deadlines or {}).get(provider)
        label = "下次重置" if not planned else "重置卡到期" if by_card(provider) else "预告重置"
        focus = OverviewMetric(label, value, name, provider=provider)
    else:
        focus = OverviewMetric("额度状态", "—", "等待读取")
    return top, drop, focus


def overview_summary(snapshots, history, events, now, keys, deadlines=None):
    names = {key: PROVIDER_NAMES.get(key, key) for key in keys}
    recent = activity(events, now, 30, keys)
    last = last_output(events, keys, now)
    active = in_use(last, now)
    metrics = overview_metrics(snapshots, history, dict(zip(keys, recent.totals)), names, now, active, last, deadlines)
    return names, active, metrics


def overview_source_note(snapshot, working: bool, now=None) -> tuple[str, bool]:
    warning = ("待核对" if snapshot.held else
               "缓存" if snapshot.stale and (snapshot.display_remaining is not None or snapshot.pools) else
               "读取失败" if snapshot.error and snapshot.error != "正在读取…" else "")
    if not warning and "low" in window_tones(snapshot, time.time() if now is None else now).values():
        warning = "部分低额度" if snapshot.pools and len(snapshot.pools) > 1 else "低额度"
    return " · ".join(filter(None, ("使用中" if working else "", warning))), bool(warning)


def detail_status(snapshot) -> tuple[str, str]:
    known = snapshot.remaining_percent is not None or snapshot.secondary_remaining_percent is not None
    known = known or any(pool.get("remaining_percent") is not None for pool in snapshot.pools or [])
    stamp = time.strftime("%m/%d %H:%M", time.localtime(snapshot.updated_at)) if known and snapshot.updated_at else ""
    if snapshot.held:
        return ("读数待核对" + (f" · 上次有效读数 {stamp}" if stamp else ""), WARN)
    if snapshot.stale and known:
        return (f"缓存数据 · {stamp}" if stamp else "缓存数据", WARN)
    if snapshot.error == "正在读取…":
        return "等待首次读取", INK_3
    if snapshot.error:
        return "读取失败", WARN
    if not known:
        return "暂无额度数据", INK_3
    return (f"更新于 {stamp}" if stamp else "更新时间未知"), INK_2


def refresh_text(seconds: float | None, reason: str) -> str:
    """"12 秒后刷新 · 悬停" for the card footer."""
    if seconds is None:
        return ""
    if reason == "正在刷新":
        return "正在刷新"
    seconds = round(seconds)
    when = "即将刷新" if seconds <= 1 else (f"{seconds} 秒后刷新" if seconds < 90 else f"{round(seconds / 60)} 分钟后刷新")
    return f"{when} · {reason}" if reason else when


def _rounded(size, radius, fill, outline=None, scale=1.0):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=round(radius * scale), fill=fill,
                                            outline=outline, width=max(1, round(scale)))
    return image


def _fit(draw, text, face, limit):
    if draw.textlength(text, font=face) <= limit:
        return text
    while text and draw.textlength(text + "…", font=face) > limit:
        text = text[:-1]
    return text + "…"


# Output chart: how far back it looks, and how long each bar is. Bars start
# on round clock times so a hovered bar reads "14:20–14:25", not 14:17:43.
CHART_RANGES = {30: 60, 120: 300, 360: 900, 1440: 1800, 10080: 21600}     # 7 days from the hourly totals (usage_store)
ZOOM_STEPS = {10: 15}               # windows only auto-zoom uses, shorter than the picker's
RANGE_NAMES = {10: "10 分钟", 30: "30 分钟", 120: "2 小时", 360: "6 小时", 1440: "24 小时", 10080: "7 天"}
TICK_MINUTES = {10: 2, 30: 5, 120: 20, 360: 60, 1440: 180, 10080: 1440}
PROVIDER_NAMES = {"codex": "Codex", "grok": "Grok", "gemini": "Gemini", "claude": "Claude Code", "mimo": "Xiaomi MiMo"}
CHART_PAD, CHART_GUTTER, CHART_TOP, CHART_FOOT = 16, 34, 40, 30

# Auto-zoom: a clock minute with HIGH_TPS tok/s of output, within the last
# BURST_HOLD minutes, is fast output. The run reaches back to the last
# BURST_QUIET minutes in a row under a quarter of that.
HIGH_TPS, BURST_HOLD, BURST_QUIET = 20.0, 3, 3
ZOOM_CHOICES = (10, 30, 120, 360)


@dataclass(frozen=True)
class Activity:
    """Output tokens per bar, one column per provider, oldest bar first."""
    start: float
    step: int
    minutes: int
    providers: tuple
    buckets: tuple                  # tuple per bar of tokens per provider
    now: float

    @property
    def totals(self) -> tuple:
        return tuple(sum(bar[index] for bar in self.buckets) for index in range(len(self.providers)))

    @property
    def total(self) -> int:
        return sum(self.totals)

    def bar_span(self, index: int) -> tuple[float, float]:
        begin = self.start + index * self.step
        return begin, min(begin + self.step, self.now)


def activity(events: Iterable[Any], now: float, minutes: int, providers: Iterable[str]) -> Activity:
    """Bucket the monitor's output events for the chart."""
    step = CHART_RANGES.get(minutes) or ZOOM_STEPS.get(minutes) or max(60, minutes * 2)
    count = max(1, round(minutes * 60 / step))
    offset = _utc_offset(now)
    end = ((now + offset) // step + 1) * step - offset     # the bar holding "now" ends on the next boundary
    start = end - count * step
    keys = tuple(providers)
    column = {key: index for index, key in enumerate(keys)}
    sums = [[0] * len(keys) for _ in range(count)]
    for event in events:
        ended = getattr(event, "ended_at", 0)
        if not (start <= ended <= now) or not getattr(event, "count_in_rate", True):
            continue
        slot = column.get(getattr(event, "provider", None))
        if slot is not None:
            sums[min(count - 1, int((ended - start) // step))][slot] += int(getattr(event, "output_tokens", 0) or 0)
    return Activity(start, step, minutes, keys, tuple(tuple(bar) for bar in sums), now)


@dataclass(frozen=True)
class Burst:
    """A run of fast output that is still going on."""
    start: float                    # the first busy clock minute of the run
    rate: float                     # tok/s in its busiest recent minute


def burst(events: Iterable[Any], now: float, providers: Iterable[str], look_back: int = 6 * 3600) -> Burst | None:
    """The fast-output run under way now, from clock-minute output totals, or None."""
    keys = set(providers)
    offset = _utc_offset(now)
    current = int((now + offset) // 60)
    per_minute: dict[int, int] = {}
    for event in events:
        ended = getattr(event, "ended_at", 0)
        if not (now - look_back <= ended <= now) or not getattr(event, "count_in_rate", True):
            continue
        if getattr(event, "provider", None) in keys:
            minute = int((ended + offset) // 60)
            per_minute[minute] = per_minute.get(minute, 0) + int(getattr(event, "output_tokens", 0) or 0)
    rate = max(per_minute.get(current - back, 0) for back in range(BURST_HOLD)) / 60
    if rate < HIGH_TPS:
        return None
    busy, first, quiet = HIGH_TPS * 60 / 4, current, 0
    for minute in range(current, current - look_back // 60, -1):
        if per_minute.get(minute, 0) >= busy:
            first, quiet = minute, 0
        else:
            quiet += 1
            if quiet >= BURST_QUIET:
                break
    return Burst(first * 60 - offset, rate)


def zoom_minutes(run: Burst | None, chosen: int, now: float) -> int | None:
    """The shortest window, shorter than the chosen range, that holds the
    whole run with some quiet lead-in for the ramp; None to keep the range."""
    if run is None:
        return None
    length = now - run.start
    for minutes in ZOOM_CHOICES:
        if minutes < chosen and minutes * 60 >= length + max(120, length * .25):
            return minutes
    return None


def _utc_offset(stamp: float) -> int:
    return time.localtime(stamp).tm_gmtoff or 0


def tokens_text(value: float) -> str:
    if value < 1000:
        return f"{value:.0f}"
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= size:
            text = f"{value / size:.1f}".rstrip("0").rstrip(".")
            return text + unit
    return f"{value:.0f}"


def nice_ceiling(value: float) -> float:
    """The next 1 / 2 / 5 × 10ⁿ at or above value, so gridlines get round labels."""
    if value <= 0:
        return 1.0
    power = 10 ** (len(str(int(value))) - 1)
    for factor in (1, 2, 2.5, 5, 10):
        if factor * power >= value:
            return factor * power
    return 10 * power


def time_ticks(chart: Activity) -> list[tuple[float, str]]:
    """Round clock times inside the range: every 5 min for half an hour up to
    every 3 h for a day. Midnight shows the date instead."""
    every = TICK_MINUTES.get(chart.minutes, max(5, chart.minutes // 6)) * 60
    offset = _utc_offset(chart.now)
    first = ((chart.start + offset) // every + 1) * every - offset
    ticks = []
    stamp = first
    while stamp < chart.start + len(chart.buckets) * chart.step:
        local = time.localtime(stamp)
        label = f"{local.tm_mon}/{local.tm_mday}" if (local.tm_hour, local.tm_min) == (0, 0) else time.strftime("%H:%M", local)
        ticks.append((stamp, label))
        stamp += every
    return ticks


def chart_frame(width: float, height: float, count: int) -> tuple[float, float, float, float, float]:
    """(left, right, top, bottom, slot) of the plot, in unscaled pixels."""
    left, right = CHART_PAD + CHART_GUTTER, width - CHART_PAD
    return left, right, CHART_TOP, height - CHART_FOOT, (right - left) / max(1, count)


def chart_index(x: float, width: float, height: float, count: int) -> int | None:
    """Which bar an unscaled x falls on, or None outside the plot."""
    left, right, _top, _bottom, slot = chart_frame(width, height, count)
    if not left <= x < right:
        return None
    return min(count - 1, int((x - left) // slot))


def _span_text(start: float, end: float, step: int) -> str:
    begin = time.localtime(start)
    clock = "%H:%M:%S" if step < 60 else "%H:%M"
    text = time.strftime(clock, begin) + "–" + time.strftime(clock, time.localtime(end))
    if step >= 3600 or begin.tm_yday != time.localtime().tm_yday:
        text = f"{begin.tm_mon}/{begin.tm_mday} " + text
    return text


def activity_chart(chart: Activity, letters: dict[str, str], scale: float = 1.0, width: int = 652, height: int = 150,
                   hover: int | None = None, grow: float = 1.0, trend: bool = False, *, lines=False) -> Image.Image:
    """Stacked output per bar with a clock-time axis underneath. `hover`
    highlights one bar and shows its exact figures; `grow` (0–1) lets the bars
    rise in after the range changes; `trend` runs a line over the bar tops so
    the climb and fall of a fast run read as a slope."""
    s = scale
    px = lambda value: round(value * s)  # noqa: E731
    image = Image.new("RGBA", (px(width), px(height)), CARD_RGB) if lines else _rounded(
        (px(width), px(height)), 12, CARD_RGB, CARD_EDGE, s)
    draw = ImageDraw.Draw(image)
    small, tiny = ui_font(px(11)), ui_font(px(10))
    line = max(1, round(s))
    count = len(chart.buckets)
    left, right, top, bottom, slot = chart_frame(width, height, count)
    totals = chart.totals
    total = sum(totals)

    # Legend: each source with its total over the range, then the sum.
    x = right
    if not lines:
        summary = f"共 {tokens_text(total)} tokens"
        draw.text((px(x), px(16)), summary, font=small, fill=SECONDARY_TEXT, anchor="rm")
        x -= draw.textlength(summary, font=small) / s + 18
    for index in reversed(range(len(chart.providers))):
        if not totals[index]:
            continue
        provider = chart.providers[index]
        text = f"{PROVIDER_NAMES.get(provider, provider)} {tokens_text(totals[index])}"
        w = draw.textlength(text, font=tiny) / s
        if x - w - 12 < CHART_PAD:
            break
        draw.text((px(x), px(16)), text, font=tiny, fill=SECONDARY_TEXT, anchor="rm")
        color = monitor_color(provider) if lines else accent(letters.get(provider, "?"))
        draw.ellipse((px(x - w - 12), px(12), px(x - w - 4), px(20)), fill=color)
        x -= w + 26

    peak = max([sum(bar) for bar in chart.buckets] + [0])
    ceiling = nice_ceiling(peak)
    for fraction in (0.0, 0.5, 1.0):
        y = bottom - (bottom - top) * fraction
        draw.line((px(left), px(y), px(right), px(y)), fill=RULE if fraction else TRACK_RGB, width=line)
        if fraction and total:
            draw.text((px(left - 8), px(y)), tokens_text(ceiling * fraction), font=tiny, fill=MUTED_TEXT, anchor="rm")

    if hover is not None and 0 <= hover < count:
        draw.rectangle((px(left + hover * slot), px(top - 6), px(left + (hover + 1) * slot), px(bottom)), fill=mix(IVORY_RGB, .06))

    if lines:
        for index, provider in enumerate(chart.providers):
            if not totals[index]:
                continue
            points = [(px(left + (bucket + .5) * slot), px(bottom - (bottom - top) * amounts[index] / ceiling * grow))
                      for bucket, amounts in enumerate(chart.buckets)]
            color = monitor_color(provider)
            if len(chart.providers) == 1:
                rgb = tuple(int(color[i:i+2], 16) for i in (1, 3, 5))
                draw.polygon(points + [(points[-1][0], px(bottom)), (points[0][0], px(bottom))], fill=mix(rgb, .14))
            draw.line(points, fill=color, width=max(1, px(1.6)), joint="curve")
    else:
        gap = min(3.0, slot * .25)
        for index, bar in enumerate(chart.buckets):
            x0, x1 = left + index * slot + gap / 2, left + (index + 1) * slot - gap / 2
            base = bottom
            if not any(bar):
                draw.rectangle((px(x0), px(bottom - 2), px(x1), px(bottom)), fill=TRACK_RGB)
                continue
            delay = .35 * index / max(1, count - 1)
            rise = ease(max(0.0, min(1.0, (grow - delay) / .65))) if grow < 1 else 1.0
            dim = hover is not None and hover != index
            for slot_index, amount in enumerate(bar):
                if not amount:
                    continue
                h = max(2.0, (bottom - top) * amount / ceiling) * rise
                if h < .5:
                    continue
                color = accent(letters.get(chart.providers[slot_index], "?"))
                draw.rectangle((px(x0), px(base - h), px(x1), px(base)), fill=mix(color, .55) if dim else color)
                base -= h
    if trend and total:
        _trend_line(image, chart, (left, right, top, bottom, slot), ceiling, grow, s)

    # Clock times under the axis; "现在" closes it on the right.
    now_x = left + (chart.now - chart.start) / chart.step * slot
    draw.text((px(right), px(height - 14)), "现在", font=tiny, fill=SECONDARY_TEXT, anchor="rm")
    reserved = right - draw.textlength("现在", font=tiny) / s - 8
    for stamp, label in time_ticks(chart):
        tx = left + (stamp - chart.start) / chart.step * slot
        half = draw.textlength(label, font=tiny) / s / 2
        if tx - half < CHART_PAD or tx + half > reserved:
            continue
        draw.line((px(tx), px(bottom), px(tx), px(bottom + 4)), fill=RULE, width=line)
        draw.text((px(tx), px(height - 14)), label, font=tiny, fill=MUTED_TEXT, anchor="mm")
    draw.line((px(now_x), px(bottom), px(now_x), px(bottom + 4)), fill=SECONDARY_TEXT, width=line)

    if not total:
        draw.text((px((left + right) / 2), px((top + bottom) / 2)), "这段时间没有输出", font=small, fill=MUTED_TEXT, anchor="mm")
    elif hover is not None and 0 <= hover < count:
        _readout(draw, chart, letters, hover, (left, right, top, bottom, slot), s)
    return image


def ease(t: float) -> float:
    return 1 - (1 - t) ** 3


def trend_points(chart: Activity, frame, ceiling: float, grow: float = 1.0) -> list[tuple[float, float]]:
    """The output rate as a line (unscaled points), from the first bar with
    output to "now". A reply's tokens all land when it finishes, so short bars
    alone zigzag; each point averages the bars of the last minute or so."""
    left, _right, top, bottom, slot = frame
    sums = [sum(bar) for bar in chart.buckets]
    first = next((index for index, value in enumerate(sums) if value), None)
    if first is None:
        return []
    width = max(3, round(60 / chart.step))
    rise = ease(max(0.0, min(1.0, grow))) if grow < 1 else 1.0
    points = []
    for index in range(first, len(sums)):
        window = sums[max(0, index - width + 1):index + 1]
        level = sum(window) / width
        points.append((left + (index + .5) * slot, bottom - (bottom - top) * min(1.0, level / ceiling) * rise))
    return points


def _trend_line(image: Image.Image, chart: Activity, frame, ceiling: float, grow: float, s: float) -> None:
    """The trend over the bars, drawn at 3x and scaled down so it stays smooth."""
    points = trend_points(chart, frame, ceiling, grow)
    if len(points) < 2:
        return
    k = 3 * s
    layer = Image.new("RGBA", (image.width * 3, image.height * 3), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    scaled = [(x * k, y * k) for x, y in points]
    draw.line(scaled, fill=(*CARD_RGB[:3], 170), width=round(5 * k), joint="curve")      # dark edge off the bars
    draw.line(scaled, fill=(*IVORY_RGB, 255), width=round(1.6 * k), joint="curve")
    x, y = scaled[-1]
    draw.ellipse((x - 3.2 * k, y - 3.2 * k, x + 3.2 * k, y + 3.2 * k), fill=(*IVORY_RGB, 255))
    image.alpha_composite(layer.resize(image.size, Image.LANCZOS))


def _readout(draw, chart: Activity, letters, index, frame, s) -> None:
    """The hovered bar's time span and figures in a small box beside it."""
    px = lambda value: round(value * s)  # noqa: E731
    left, right, top, bottom, slot = frame
    bold, tiny = ui_font(px(11), "bold"), ui_font(px(10))
    bar = chart.buckets[index]
    lines = [(chart.providers[i], amount) for i, amount in enumerate(bar) if amount]
    title = _span_text(*chart.bar_span(index), chart.step)
    rows = [f"{PROVIDER_NAMES.get(p, p)}  {amount:,}" for p, amount in lines]
    if len(lines) > 1:
        rows.append(f"合计  {sum(bar):,}")
    if not rows:
        rows = ["没有输出"]
    width = max([draw.textlength(title, font=bold) / s] + [draw.textlength(row, font=tiny) / s + 14 for row in rows]) + 20
    height = 26 + len(rows) * 16
    center = left + (index + .5) * slot
    x0 = center + slot / 2 + 8
    if x0 + width > right:
        x0 = center - slot / 2 - 8 - width
    x0 = max(CHART_PAD, x0)
    y0 = top - 4
    draw.rounded_rectangle((px(x0), px(y0), px(x0 + width), px(y0 + height)), radius=px(7),
                           fill=(52, 51, 46, 255), outline=CARD_EDGE, width=max(1, round(s)))
    draw.text((px(x0 + 10), px(y0 + 13)), title, font=bold, fill=TEXT, anchor="lm")
    for row_index, row in enumerate(rows):
        y = y0 + 31 + row_index * 16
        provider = lines[row_index][0] if row_index < len(lines) else None
        if provider:
            draw.ellipse((px(x0 + 10), px(y - 3), px(x0 + 16), px(y + 3)), fill=accent(letters.get(provider, "?")))
        draw.text((px(x0 + 24 if provider else x0 + 10), px(y)), row, font=tiny, fill=SECONDARY_TEXT if provider else TEXT, anchor="lm")


def agent_rows(agents: list[dict], letters: dict[str, str], scale: float = 1.0, width: int = 652, limit: int = 8) -> Image.Image:
    """The agents the tray currently sees, one line each."""
    s = scale
    px = lambda value: round(value * s)  # noqa: E731
    shown = agents[:limit]
    height = 46 + max(1, len(shown)) * 38 + 10
    image = _rounded((px(width), px(height)), 12, CARD_RGB, CARD_EDGE, s)
    draw = ImageDraw.Draw(image)
    small, tiny = ui_font(px(12)), ui_font(px(10))
    draw.text((px(16), px(14)), "当前任务", font=ui_font(px(13), "bold"), fill=TEXT, anchor="lt")
    live = sum(1 for agent in agents if agent.get("live"))
    draw.text((px(width - 16), px(15)), f"{live} 个工作中 · 共 {len(agents)} 个", font=ui_font(px(11)), fill=SECONDARY_TEXT, anchor="rt")
    if not shown:
        draw.text((px(width / 2), px(46 + 19)), "暂无工作中的 agent", font=small, fill=MUTED_TEXT, anchor="mm")
    for index, agent in enumerate(shown):
        y = 46 + index * 38
        if index:
            draw.line((px(16), px(y), px(width - 16), px(y)), fill=RULE, width=max(1, round(s)))
        color = accent(letters.get(agent.get("provider"), "?"))
        cy = y + 19
        if agent.get("live"):
            draw.ellipse((px(16), px(cy - 6), px(28), px(cy + 6)), fill=mix(color, .25))
        draw.ellipse((px(19), px(cy - 3), px(25), px(cy + 3)), fill=color if agent.get("live") else mix(color, .45))
        title = str(agent.get("title") or agent.get("thread_title") or agent.get("folder") or agent.get("source") or "会话")
        draw.text((px(38), px(cy - 7)), _fit(draw, title, small, px(width * .5)), font=small, fill=TEXT, anchor="lm")
        where = " · ".join(part for part in (agent.get("source"), agent.get("folder"), "herdr " + agent["pane"] if agent.get("pane") else "") if part)
        draw.text((px(38), px(cy + 9)), _fit(draw, where, tiny, px(width * .5)), font=tiny, fill=MUTED_TEXT, anchor="lm")
        doing = str(agent.get("doing") or ("工作中" if agent.get("live") else "刚完成"))
        tps = agent.get("tps")
        if agent.get("provider") != "gemini":
            draw.text((px(width - 16), px(cy - 7)), f"{tps:.0f} tok/s" if tps else "—", font=ui_font(px(11)), fill=color if tps else MUTED_TEXT, anchor="rm")
        draw.text((px(width - 16), px(cy + 9)), _fit(draw, doing, tiny, px(width * .35)), font=tiny,
                  fill=SECONDARY_TEXT if agent.get("live") else MUTED_TEXT, anchor="rm")
    return image


def health_tone(status: str) -> str:
    if status in ("已接入",):
        return "ok"
    if any(word in status for word in ("失败", "不可", "未运行")):
        return "error"
    return "idle"


# ----- daily usage board (概览) ---------------------------------------------------------------
DAILY_DAYS = 14
DAILY_TOP, DAILY_FOOT = 62, 30


def daily_totals(rows) -> tuple[tuple[str, int, bool], ...]:
    """(caption, tokens, every token counted) for today, yesterday and the
    last 7 days, from daily rows, oldest first. A span holding a day with
    output totals only says so in its caption."""
    sums = [(sum(tokens.values()), complete) for _start, tokens, complete in rows]
    spans = (("今日", sums[-1:]), ("昨日", sums[-2:-1]), ("近 7 天", sums[-7:]))
    out = []
    for caption, picked in spans:
        whole = all(complete for _value, complete in picked)
        if not whole:
            caption += " · 仅输出" if len(picked) == 1 else " · 部分仅输出"
        out.append((caption, sum(value for value, _complete in picked), whole))
    return tuple(out)


def daily_frame(width: float, height: float, count: int) -> tuple[float, float, float, float, float]:
    left, right = CHART_PAD + CHART_GUTTER, width - CHART_PAD
    return left, right, DAILY_TOP, height - DAILY_FOOT, (right - left) / max(1, count)


def daily_index(x: float, width: float, height: float, count: int) -> int | None:
    left, right, _top, _bottom, slot = daily_frame(width, height, count)
    if not left <= x < right:
        return None
    return min(count - 1, int((x - left) // slot))


def _day_label(start: float, today: bool) -> str:
    local = time.localtime(start)
    return "今天" if today else f"{local.tm_mon}/{local.tm_mday}"


def daily_usage(app, keys, now):
    """Daily usage and costs, with today's numbers taken from the live monitor."""
    store = getattr(app, "usage", None)
    if store is None or not keys:
        return [], []
    ledger = getattr(app, "usage_ledger", None)
    keys = tuple(keys)
    rows = store.daily(keys, now, DAILY_DAYS, ledger)
    costs = store.daily_costs(keys, now, DAILY_DAYS, ledger) if hasattr(store, "daily_costs") else []
    performance = (getattr(app, "performance", None) or {}).get("providers", {})
    # Before the first complete scan, the live counter contains only the
    # restored tail of replies. Keep the saved total and matching cost if larger.
    if rows and ledger is not None and getattr(getattr(app, "tps_monitor", None), "ledger", None) is None:
        performance = {key: value for key, value in performance.items()
                       if int((value or {}).get("today_tokens") or 0) >= rows[-1][1].get(key, 0)}
    if rows:
        start, tokens, _complete = rows[-1]
        rows[-1] = (start, {key: max(0, int((performance[key] or {}).get("today_tokens") or 0))
                            if key in performance else tokens[key] for key in keys}, True)
    if costs:
        last = costs[-1]
        costs[-1] = {key: float((performance[key] or {}).get("today_cost") or 0)
                     if key in performance else last[key] for key in keys}
    return rows, costs


def daily_spend(costs) -> tuple[float, float, float]:
    """US dollars of today, yesterday and the last 7 days, from daily_costs
    (one {provider: dollars} per row of daily(), oldest first)."""
    sums = [sum(day.values()) for day in costs or ()]
    return sum(sums[-1:]), sum(sums[-2:-1]), sum(sums[-7:])


def daily_chart(rows, letters: dict[str, str], scale: float = 1.0, width: int = 652, height: int = 190,
                hover: int | None = None, costs=None) -> Image.Image:
    """Tokens per local day, stacked by source, today on the right. Each row
    is (midnight, tokens per provider, complete); a day recorded before the
    daily totals existed has output tokens only and is drawn paler. `costs`
    (daily_costs, one per row) adds each figure's dollars at list prices."""
    s = scale
    px = lambda value: round(value * s)  # noqa: E731
    image = _rounded((px(width), px(height)), 12, CARD_RGB, CARD_EDGE, s)
    draw = ImageDraw.Draw(image)
    big, label, small, tiny = ui_font(px(18), "bold"), ui_font(px(10)), ui_font(px(11)), ui_font(px(10))
    line = max(1, round(s))
    count = len(rows)
    left, right, top, bottom, slot = daily_frame(width, height, count)
    providers = tuple(rows[0][1]) if rows else ()

    # Headline: today, yesterday and the last seven days.
    x = CHART_PAD
    spend = daily_spend(costs) if costs and len(costs) == len(rows) else (0.0, 0.0, 0.0)
    for (caption, value, whole), usd in zip(daily_totals(rows) if rows else (), spend):
        draw.text((px(x), px(14)), caption, font=label, fill=MUTED_TEXT, anchor="lt")
        text = tokens_text(value) if value else "—"
        draw.text((px(x), px(30)), text, font=big, fill=TEXT if whole else SECONDARY_TEXT, anchor="lt")
        wide = draw.textlength(text, font=big) / s
        dollars = money(usd) if value else ""
        if dollars:                                  # list-price dollars after the figure, on its baseline
            draw.text((px(x + wide + 6), px(30 + 18)), dollars, font=small, fill=SECONDARY_TEXT, anchor="ls")
            wide += 6 + draw.textlength(dollars, font=small) / s
        x += max(wide, draw.textlength(caption, font=label) / s) + 28

    # Legend: the sources with any use on the board (their figures are in the
    # hover readout), right-aligned.
    used = [provider for provider in providers if any(tokens.get(provider) for _start, tokens, _complete in rows)]
    lx = right
    for provider in reversed(used):
        text = PROVIDER_NAMES.get(provider, provider)
        w = draw.textlength(text, font=tiny) / s
        if lx - w - 12 < x:
            break
        draw.text((px(lx), px(22)), text, font=tiny, fill=SECONDARY_TEXT, anchor="rm")
        draw.ellipse((px(lx - w - 12), px(18), px(lx - w - 4), px(26)), fill=accent(letters.get(provider, "?")))
        lx -= w + 22

    peak = max([sum(tokens.values()) for _start, tokens, _complete in rows] + [0])
    ceiling = nice_ceiling(peak)
    for fraction in (0.0, 0.5, 1.0):
        y = bottom - (bottom - top) * fraction
        draw.line((px(left), px(y), px(right), px(y)), fill=RULE if fraction else TRACK_RGB, width=line)
        if fraction:
            draw.text((px(left - 8), px(y)), tokens_text(ceiling * fraction), font=tiny, fill=MUTED_TEXT, anchor="rm")

    if hover is not None and 0 <= hover < count:
        draw.rectangle((px(left + hover * slot), px(top - 6), px(left + (hover + 1) * slot), px(bottom)), fill=mix(IVORY_RGB, .06))
    gap = min(10.0, slot * .3)
    for index, (start, tokens, complete) in enumerate(rows):
        x0, x1 = left + index * slot + gap / 2, left + (index + 1) * slot - gap / 2
        base = bottom
        if not any(tokens.values()):
            draw.rectangle((px(x0), px(bottom - 2), px(x1), px(bottom)), fill=TRACK_RGB)
        dim = hover is not None and hover != index
        for provider in providers:
            amount = tokens.get(provider, 0)
            if not amount:
                continue
            h = max(2.0, (bottom - top) * amount / ceiling)
            color = accent(letters.get(provider, "?"))
            shade = mix(color, .4) if not complete else mix(color, .55) if dim else color
            draw.rectangle((px(x0), px(base - h), px(x1), px(base)), fill=shade)
            base -= h
        today = index == count - 1
        text = _day_label(start, today)
        if today or count <= 10 or (count - 1 - index) % 2 == 0:
            draw.text((px((x0 + x1) / 2), px(height - 14)), text, font=tiny,
                      fill=SECONDARY_TEXT if today else MUTED_TEXT, anchor="mm")

    if not peak:
        draw.text((px((left + right) / 2), px((top + bottom) / 2)), "还没有用量记录", font=small, fill=MUTED_TEXT, anchor="mm")
    elif hover is not None and 0 <= hover < count:
        spent = costs[hover] if costs and len(costs) == len(rows) else {}
        _daily_readout(draw, rows, letters, hover, (left, right, top, bottom, slot), s, spent)
    return image


def _daily_readout(draw, rows, letters, index, frame, s, spent=None) -> None:
    px = lambda value: round(value * s)  # noqa: E731
    left, right, top, bottom, slot = frame
    bold, tiny = ui_font(px(11), "bold"), ui_font(px(10))
    start, tokens, complete = rows[index]
    local = time.localtime(start)
    title = f"{local.tm_mon} 月 {local.tm_mday} 日" + ("（今天）" if index == len(rows) - 1 else "")
    lines = [(provider, amount) for provider, amount in tokens.items() if amount]
    spent = spent or {}
    def with_money(text: str, usd: float) -> str:
        return f"{text} · {money(usd)}" if money(usd) else text
    rows_text = [with_money(f"{PROVIDER_NAMES.get(p, p)}  {tokens_text(amount)}", spent.get(p, 0.0)) for p, amount in lines]
    if len(lines) > 1:
        rows_text.append(with_money(f"合计  {tokens_text(sum(tokens.values()))}", sum(spent.values())))
    if not rows_text:
        rows_text = ["没有用量"]
    if not complete and lines:
        rows_text.append("仅输出 token（当时未记录输入与缓存）")
    width = max([draw.textlength(title, font=bold) / s] + [draw.textlength(row, font=tiny) / s + 14 for row in rows_text]) + 20
    height = 26 + len(rows_text) * 16
    center = left + (index + .5) * slot
    x0 = center + slot / 2 + 6
    if x0 + width > right:
        x0 = center - slot / 2 - 6 - width
    x0 = max(CHART_PAD, x0)
    y0 = top - 4
    draw.rounded_rectangle((px(x0), px(y0), px(x0 + width), px(y0 + height)), radius=px(7),
                           fill=(52, 51, 46, 255), outline=CARD_EDGE, width=max(1, round(s)))
    draw.text((px(x0 + 10), px(y0 + 13)), title, font=bold, fill=TEXT, anchor="lm")
    for row_index, row in enumerate(rows_text):
        y = y0 + 31 + row_index * 16
        provider = lines[row_index][0] if row_index < len(lines) else None
        if provider:
            draw.ellipse((px(x0 + 10), px(y - 3), px(x0 + 16), px(y + 3)), fill=accent(letters.get(provider, "?")))
        draw.text((px(x0 + 24 if provider else x0 + 10), px(y)), row, font=tiny,
                  fill=SECONDARY_TEXT if provider else MUTED_TEXT if row.startswith("仅输出") else TEXT, anchor="lm")
