"""The macOS engine: the quota readers behind the SwiftUI app (mac/).

`circlow-engine --engine` runs the same QuotaTray the Windows tray runs,
headless, and talks to the Swift app over its stdin/stdout in JSON lines
(mac/PROTOCOL.md). It sends what the menu bar, the panel and the settings
window show, display-ready, only when it changed; it takes the app's
commands (a panel opened, a switch flipped) and applies them directly.
Nothing goes to disk for the exchange. When stdin closes (the app quit or
crashed) the engine saves and ends.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import os
import queue
import re
import sys
import threading
import time

import app_identity
from providers import tray_positions
from quota_windows import percent_number, window_tones, planned_reset
from reset_watch import deadline_tag, planning_deadline

PROTOCOL = 1
EXIT_RUNNING = 3                     # another copy of 环流 holds the instance lock
SETTINGS_EVERY = 2.0                 # seconds between settings rebuilds while nothing changed
DAILY_EVERY = 30.0                   # the daily board reads the usage store at most this often
log = logging.getLogger(app_identity.APP_NAME)

STATUS_COLORS = {"low": "#ffbf70", "live": "#6fd3a0", "idle": "#8c9eb8", "stale": "#ffcb80", "error": "#ef8a7f",
                 "paid": "#9fd6a8", "blocked": "#ef8a7f"}
HINT_COLORS = {"wait": "#ffcb80", "stuck": "#ef8a7f", "spare": "#6fd3a0"}
RANGES = (30, 120, 360, 1440, 10080)
LATER = object()                     # a command whose `result` a worker sends when it is done


# ----- output --------------------------------------------------------------------------------

class Output:
    """JSON lines to the app, one writer at a time (readers post notices from their threads)."""

    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()
        self.closed = False

    def send(self, kind: str, **fields) -> bool:
        line = json.dumps({"type": kind, **fields}, ensure_ascii=False, separators=(",", ":"), default=str)
        with self.lock:
            if self.closed:
                return False
            try:
                self.stream.write(line + "\n")
                self.stream.flush()
            except (OSError, ValueError):
                self.closed = True               # the app is gone; stdin's end follows
                return False
        return True


def protocol_stream():
    """The real stdout for the protocol; fd 1 then points at stderr, so a
    stray print() or a child process cannot corrupt the stream."""
    stream = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return stream


def hex_rgb(color) -> str:
    """"#rrggbb" from an RGBA tuple or a hex string."""
    if isinstance(color, str):
        return color[:7]
    red, green, blue = (int(part) for part in tuple(color)[:3])
    return f"#{red:02x}{green:02x}{blue:02x}"


def png_base64(image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def clean(value):
    """Drop None, empty strings and empty containers from dicts (the app hides them anyway)."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            item = clean(item)
            if item is None or item == "" or item == [] or item == {}:
                continue
            out[key] = item
        return out
    if isinstance(value, (list, tuple)):
        return [clean(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


# ----- the menu bar --------------------------------------------------------------------------

def item_order(keys) -> list[str]:
    """Left-to-right order of the menu bar items (mac_menu.bar_order is creation order)."""
    import mac_menu
    return list(reversed(mac_menu.bar_order(list(keys))))


def item_view(tray, key: str, shown: bool, now: float, sync: str = "") -> dict:
    import mac_menu
    import providers
    import settings_view as view
    import tray_app
    snapshot = tray.snapshots[key]
    performance = dict(tray.performance.get("providers", {}).get(key, {}))
    model = mac_menu.menu_model(key, snapshot, performance, tray.scheduler.describe(key, now), now,
                                planning_deadline(tray, key, now), getattr(tray, "history", None))
    panel = bool(tray_app.has_panel(key, snapshot))
    tip = "" if panel else "\n".join(part for part in (model["summary"], model["speed"]) if part)
    spec = providers.BY_KEY.get(key)
    return {"key": key, "name": view.PROVIDER_NAMES.get(key, spec.label if spec else key),
            "color": view.monitor_color(key), "visible": shown, "panel": panel, "tip": tip,
            "menu": {"compact": model["compact"], "summary": model["summary"], "lines": list(model["quota"][:8]), "speed": model["speed"],
                     "updated": model["updated"], "error": model["error"], "sync": sync}}


# ----- the panel -----------------------------------------------------------------------------

def letter_keys() -> dict[str, str]:
    import providers
    return {spec.letter: spec.key for spec in providers.SPECS}


def future_time(value, now: float) -> float | None:
    """A reset time still ahead (Unix seconds), else None."""
    try:
        moment = float(value)
    except (TypeError, ValueError):
        return None
    return round(moment, 1) if moment > now else None


def window_seconds(minutes) -> int | None:
    """A window's length for the app, which works out the time left itself: the state stays the same
    between readings instead of changing with the clock."""
    return round(minutes * 60) if minutes and minutes > 0 else None


RESET_FLOOR = 50       # % in 24 h: a lower Codex reset chance is not shown on the panel
RESET_PERCENT_RE = re.compile(r"(\d+)%")
STALE_FORECAST_RE = re.compile(r"^显示 [\d:\- ]+ 的读数；")


def panel_banner(banner: str, alert: str) -> tuple[str, str]:
    """Apply the probability floor only to ordinary community forecasts."""
    if banner and alert:
        return banner, alert
    match = RESET_PERCENT_RE.search(banner or "")
    return (banner, alert) if match and int(match.group(1)) >= RESET_FLOOR else ("", "")


def panel_forecast(model, snapshot) -> tuple[str, str]:
    """The forecast line. Old figures are not announced ("显示 HH:MM 的读数；…");
    the one reading failure that is said is this agent being signed out."""
    from refresh_scheduler import signed_out
    from tray_icons import ERROR_PREFIX_RE
    error = (getattr(snapshot, "error", None) or "") if snapshot is not None else ""
    if signed_out(error):
        return ERROR_PREFIX_RE.sub("", error).strip(), "warn"
    if model.quota_plan or (snapshot is not None and snapshot.stale) or STALE_FORECAST_RE.match(model.forecast or ""):
        return "", "unknown"
    return model.forecast, model.forecast_tone


# Each source's models, by the IQ board's maker names (model_iq.maker).
SOURCE_MAKERS = {"claude": ("anthropic",), "codex": ("openai",), "gemini": ("google",), "grok": ("xai",),
                 "mimo": ("xiaomi",)}
INTEL_SHOWN = 3        # models on the panel's IQ line, as on Windows


def usable_makers(tray) -> set[str]:
    """Makers whose models can be used now: an enabled source not waiting for
    a reset (bought credit or work still going counts), and not signed out
    unless it is plainly at work."""
    from refresh_scheduler import signed_out
    makers: set[str] = set()
    for key, snapshot in tray.snapshots.items():
        state, _empty = tray.exhausted_state(key)
        if state == "blocked":
            continue
        if signed_out(snapshot.error) and not tray.source_working(key):
            continue
        makers.update(SOURCE_MAKERS.get(key, ()))
    return makers


def usable_intel(tray, model, now: float | None = None) -> list[dict] | None:
    """Show only the highest scoring usable providers, with the same AA index as Windows."""
    import aa_iq
    import settings_view as view
    if not model.intel:
        return None
    running = {item[0] for item in model.intel if len(item) > 3 and item[3]}
    best, _ = aa_iq.panel(tray.aa_state, now if now is not None else time.time(), usable_makers(tray), INTEL_SHOWN)
    return [{"name": name, "score": score, "color": view.GREEN if name in running else view.INK_2,
             "running": name in running} for name, score, *_ in best]


def panel_view(model, now: float, snapshot=None, intel: list[dict] | None = None) -> dict:
    """mac/PROTOCOL.md `panel` from tray_app's PanelModel (and the source's
    snapshot, which says whether it is signed out; the IQ line when the
    engine chose it)."""
    import agent_panel
    import settings_view as view
    from icon_art import RESET_GOLD, window_shade
    keys = letter_keys()
    color_of = lambda letter: view.monitor_color(keys.get(letter, ""))  # noqa: E731
    pooled = agent_panel.pooled(model)
    columns = []
    for slot, item in enumerate(model.quota[:3]):
        label, remaining = item[0], item[1]
        note = item[2] if len(item) > 2 else ""
        figure = model.figure_of(slot)
        if figure is not None:
            value, unit = figure
        elif remaining is None:
            value, unit = "—", ""
        else:
            value, unit = percent_number(remaining), "%"
        fraction = None if remaining is None else max(0.0, min(1.0, float(remaining) / 100))
        name = model.quota_names[slot] if slot < len(model.quota_names) else ""
        reset_at = future_time(model.quota_resets[slot] if slot < len(model.quota_resets) else None, now)
        shade = (RESET_GOLD if slot in model.announced_slots and model.tone_of(slot) == "scheduled" else
                 window_shade(model.letter, slot, remaining, pooled))
        columns.append({"label": label, "name": name if name != label else "", "reset_at": reset_at,
                        "window_seconds": window_seconds(model.quota_minutes[slot] if slot < len(model.quota_minutes) else None),
                        "value": value, "unit": unit, "fraction": fraction, "note": note,
                        "color": hex_rgb(shade),
                        "tone": model.tone_of(slot),
                        "tag": model.quota_tags[slot] if slot < len(model.quota_tags) else ""})
        plan = model.quota_plan
        if plan and slot < len(plan.rows):
            row = plan.rows[slot]
            columns[-1].update(plan_label=row.heading, plan_hint=row.hint, estimate=row.estimate,
                               estimate_short=row.compact, estimate_first=plan.urgent == slot,
                               exhausts_at=future_time(row.exhausts_at, now),
                               lasts_until_reset=bool(row.estimate and row.exhausts_at is None))
    tps = None
    if model.tps_label:
        total = f"{float(model.tps or 0.0):.1f}"
        local = f"{model.local_tps:.1f}" if model.local_tps is not None else ""
        tps = {"label": model.tps_label, "value": total, "unit": "tok/s",
               "note": f"本机 {local}" if local and local != total else "", "delay": model.tps_note}
    extra = None
    if model.credit_meter:
        meter = model.credit_meter
        number, unit = agent_panel.compact_usage(meter.balance)
        extra = {"label": model.extra_label, "value": number, "unit": unit, "note": meter.note,
                 "tone": "credits", "fraction": meter.fraction, "color": "#F28A72" if meter.urgent else "#F2BE5C"}
    elif model.provider == "mimo" and model.today_figure is not None:
        number, unit = agent_panel.compact_usage(model.today_figure)
        extra = {"label": model.today_label, "value": number, "unit": unit, "note": model.today_note}
    elif model.column_iq:
        label, figure, caption, unit = (tuple(model.column_iq) + ("", "", "", ""))[:4]
        extra = {"label": agent_panel.score_title(model.column_iq), "name": " · ".join(filter(None, (label, caption))),
                 "glyph": "scores", "value": figure, "unit": unit, "note": ""}
    if intel is None:
        intel = [{"name": name, "score": score, "color": view.GREEN if running else view.INK_2, "running": bool(running)}
                 for name, score, _tone, running in ((tuple(item) + ("", "", "", False))[:4] for item in model.intel)]
    hints = [{"kind": kind, "text": text, "color": HINT_COLORS.get(kind, color_of(letter))}
             for kind, letter, text in (tuple(row)[:3] for row in model.hints) if text]
    bubbles = [{"key": bubble.key, "title": bubble.title, "doing": bubble.doing, "detail": bubble.detail,
                "color": color_of(bubble.letter), "live": bubble.live, "waiting": bubble.waiting,
                "count": max(1, len(bubble.members)), "focus": bubble.focus} for bubble in model.bubbles]
    tone = model.status_tone if model.status_tone in STATUS_COLORS else "idle"
    forecast, forecast_tone = panel_forecast(model, snapshot)
    forecast_tone = forecast_tone if forecast_tone in view.TONE_COLORS else "unknown"
    banner, banner_alert = panel_banner(model.banner, model.banner_alert)
    identity = hex_rgb(RESET_GOLD) if model.reset_announced else view.monitor_color(model.provider)
    return {"provider": model.provider, "title": model.title, "color": identity,
            "status": model.status, "tone": tone, "tone_color": STATUS_COLORS[tone], "tokens": model.tokens_text,
            "banner": banner, "banner_alert": banner_alert, "intel": intel, "intel_note": model.intel_note if intel or not model.intel else "",
            "columns": columns, "tps": tps, "extra": extra,
            "quota_reset": model.quota_plan.notice if model.quota_plan else "",
            "shared_reset": bool(model.quota_plan and model.quota_plan.shared),
            "reset_announced": model.reset_announced,
            "forecast": forecast, "forecast_tone": forecast_tone,
            "forecast_color": hex_rgb(view.TONE_COLORS[forecast_tone]),
            "hints": hints, "bubbles": bubbles, "chart": chart_view(model.burn, now)}


def chart_view(chart, now: float) -> dict | None:
    """The burn chart's lines, with each window's pace carried forward (dashed in the app)."""
    if chart is None or not chart.series:
        return None
    import settings_view as view
    from icon_art import window_shade
    keys = letter_keys()
    series, alternatives = [], []
    visible = {s.key for s in chart.series}
    for line in chart.options or chart.series:
        points = [[round(float(at), 1), round(float(value), 2)] for at, value in line.points if value is not None]
        if not points:
            continue
        forecast = []
        if not line.idle and line.rate and line.rate > 0:
            at, value = points[-1]
            end = min(chart.end, at + value / line.rate * 3600, line.reset_at or chart.end)
            if end > at:
                forecast = [[at, value], [round(end, 1), round(max(0.0, value - line.rate * (end - at) / 3600), 2)]]
        color = (hex_rgb(window_shade(line.letter, line.slot, 50.0, line.pooled)) if line.letter
                 else view.monitor_color(keys.get(line.letter, "")))
        # The pace and reset let the app draw the forecast again as a hover widens the view.
        target = series if line.key in visible else alternatives
        target.append({"key": line.key, "group": line.group, "period": line.period, "stale": line.stale,
                       "window_minutes": line.window_minutes,
                       "label": line.label, "color": color, "idle": line.idle, "points": points, "forecast": forecast,
                       "rate": None if line.idle or not line.rate or line.rate <= 0 else round(float(line.rate), 3),
                       "reset_at": round(float(line.reset_at), 1) if line.reset_at else None})
    if not series:
        return None
    return {"start": chart.start, "end": chart.end, "now": chart.now or now, "series": series,
            "alternatives": alternatives, "order": [s.key for s in chart.options]}


# ----- the settings window -------------------------------------------------------------------

def overview_view(tray, now: float, minutes: int, events, daily) -> dict:
    import settings_view as view
    from quota_charts import summary_windows
    keys = tray_positions(tray.snapshots)
    deadlines = {key: planning_deadline(tray, key, now) for key in keys}
    names, active, metrics = view.overview_summary(tray.snapshots, getattr(tray, "history", None), events, now, keys, deadlines)
    sources = []
    for key in keys:
        snapshot = tray.snapshots[key]
        working = key in active
        note, warning = view.overview_source_note(snapshot, working, now)
        credits = view.credit_details(tray, snapshot, now)
        credit_note = ""
        if credits and (credits.balance or credits.dates):
            credit_note = f"积分 {credits.value} · {credits.due.split(' · ')[0]}"
        tones = window_tones(snapshot, now, getattr(tray, "history", None))
        due = deadlines[key]
        rows = [{"label": label, "tag": deadline_tag(key, planned_reset(reset_at, due), due),
                 "value": "—" if remaining is None else view.percent(remaining),
                 "fraction": None if remaining is None else max(0.0, min(1.0, remaining / 100)),
                 "warn": remaining is not None and remaining <= 25, "tone": tones.get(series[0], "scheduled" if due else ""),
                 "reset_at": future_time(planned_reset(reset_at, due), now), "window_seconds": window_seconds(minutes)}
                for label, remaining, reset_at, minutes, series in summary_windows(snapshot, now, getattr(tray, "history", None))]
        sources.append({"key": key, "name": names[key], "color": view.monitor_color(key), "working": working,
                        "note": note, "warn": warning, "rows": rows, "credit_note": credit_note,
                        "credit_urgent": bool(credits and credits.urgent)})
    chart_events = events
    store = getattr(tray, "usage", None)
    if minutes > 1440 and store is not None:
        chart_events = store.hour_rows(keys, now - minutes * 60, now)     # replies are kept one by one for a day only
    chart = view.activity(chart_events, now, minutes, keys)
    activity = {"range": minutes, "ranges": [[value, view.RANGE_NAMES[value]] for value in RANGES],
                "step": chart.step, "start": chart.start, "end": chart.start + chart.step * len(chart.buckets),
                "series": [{"key": key, "name": names[key], "color": view.monitor_color(key),
                            "values": [bar[index] for bar in chart.buckets]} for index, key in enumerate(keys)],
                "total": f"近 {view.RANGE_NAMES[minutes]} {view.tokens_text(chart.total)} tokens"}
    # The first tile (正在使用 / 最近使用) repeats what the source cards' chips say.
    tiles = [{"title": metric.label, "value": metric.value, "caption": metric.context,
              "color": hex_rgb(metric.tone), "key": metric.provider} for metric in metrics[1:]]
    # Both tiles sit on one chart: every model's remaining quota and its pace
    # carried forward, the burn chart the panel draws (quota_charts.burn_chart).
    burn = tray.burn_chart(keys[0], now) if keys and hasattr(tray, "burn_chart") else None
    return {"metrics": tiles, "sources": sources, "activity": activity, "daily": daily,
            "burn": chart_view(burn, now)}


def daily_view(tray, now: float) -> dict | None:
    """Every token per day (input, cache, output) by source, two weeks: the board under the chart."""
    import pricing
    import settings_view as view
    keys = tray_positions(tray.snapshots)
    if getattr(tray, "usage", None) is None or not keys:
        return None
    rows, costs = view.daily_usage(tray, keys, now)
    days = []
    for index, (start, tokens, complete) in enumerate(rows):
        total = sum(tokens.values())
        spent = sum((costs[index] if index < len(costs) else {}).values())
        local = time.localtime(start)
        days.append({"date": f"{local.tm_mon}/{local.tm_mday}",
                     "label": "今天" if index == len(rows) - 1 else f"{local.tm_mon}/{local.tm_mday}",
                     "total": view.tokens_text(total) + (f" · {pricing.money(spent)}" if spent else "")
                              + ("" if complete else " · 仅输出"),
                     "values": {key: int(tokens.get(key) or 0) for key in keys}})
    totals = view.daily_totals(rows) if rows else ()
    note = " · ".join(f"{caption} {view.tokens_text(value)}" for caption, value, _whole in totals)
    return {"note": note, "days": days,
            "series": [{"key": key, "name": view.PROVIDER_NAMES.get(key, key), "color": view.monitor_color(key)}
                       for key in keys]}


def detail_view(tray, provider: str, now: float) -> dict | None:
    import settings_view as view
    from settings_window import detail_groups
    snapshot = tray.snapshots.get(provider)
    if snapshot is None:
        return None
    scheduler = tray.scheduler
    seconds, reason = scheduler.plan(provider, now)
    status, shade = view.detail_status(snapshot)
    if reason == "正在刷新":
        status, shade = "正在刷新", view.GREEN
    forecast, tone = view.detail_outlook(tray, snapshot, now)
    credits = view.credit_details(tray, snapshot, now)
    data = tray.performance.get("providers", {}).get(provider, {})
    store = getattr(tray, "usage", None)
    output = replies = 0
    if store is not None:
        from usage_store import local_day
        day = local_day(now)
        output = sum(store.hourly((provider,), day, everywhere=False).values())
        replies = store.replies((provider,), day, everywhere=False)
    recent = float(data.get("output_tps_60") or 0)
    groups = dict(detail_groups(tray.detail_sections(provider)))
    usage = groups.get("用量", []) + [row for row in groups.get("速度", []) if row[0] != "来源"]
    facts = [("自动刷新", view.refresh_text(seconds, reason) or "暂无调度信息", False)]
    facts += [row for row in groups.get("速度", []) if row[0] == "来源"]
    if snapshot.error and snapshot.error != "正在读取…":
        facts.append(("读取结果", snapshot.error, True))
    tones = window_tones(snapshot, now, getattr(tray, "history", None))
    deadline = planning_deadline(tray, provider, now)
    window_rows = view.detail_windows(snapshot, now)
    windows = [{"title": str(title), "tone": tones.get(row[4][0], ""), "value": "—" if remaining is None else view.percent(remaining),
                "fraction": None if remaining is None else max(0.0, min(1.0, remaining / 100)),
                "reset": reset, "warn": remaining is not None and remaining <= 25}
               for row, (title, remaining, reset, _) in zip(window_rows, view.detail_quota_rows(snapshot, now, deadline, getattr(tray, "history", None)))]
    as_rows = lambda rows: [{"label": label, "value": value, "warn": bool(warn)} for label, value, warn in rows]  # noqa: E731
    return {"key": provider, "name": view.PROVIDER_NAMES.get(provider, provider), "color": view.monitor_color(provider),
            "status": status, "status_color": hex_rgb(shade),
            "options": [[key, view.PROVIDER_NAMES.get(key, key)] for key in tray_positions(tray.snapshots)],
            "windows": windows,
            "forecast": forecast,
            "credits": ({"value": credits.value, "summary": credits.summary, "projection": credits.projection,
                         "fraction": credits.fraction, "peak": f"{credits.peak:,.2f}",
                         "urgent": credits.urgent, "dates": ", ".join(credits.dates),
                         "owner": snapshot.account if credits.editable else ""} if credits else {}),
            "forecast_color": hex_rgb(view.TONE_COLORS.get(tone, view.INK_2)),
            "metrics": [{"title": "今日输出 · 本机", "value": f"{view.tokens_text(output)} tokens"},
                        {"title": "今日回复 · 本机", "value": f"{replies:,} 次"},
                        {"title": "最近 60 秒输出速率", "value": f"{recent:g} tok/s"}],
            "groups": [group for group in ({"title": "用量", "rows": as_rows(usage)},
                                           {"title": "读取", "rows": as_rows(facts)}) if group["rows"]]}


def sources_view(tray, now: float, chosen, pinned=()) -> dict:
    import providers
    import settings_view as view
    from settings_window import bar_note
    from mac_menu import bar_shown
    states = providers.provider_states()
    enabled = [state["key"] for state in states if state["enabled"]]
    switches = [{"key": state["key"], "name": view.PROVIDER_NAMES.get(state["key"], state["label"]),
                 "color": view.monitor_color(state["key"]), "enabled": state["enabled"],
                 "state": state["reason"]} for state in states]
    menu_bar = []
    ordered = item_order(enabled)
    _, waiting = bar_shown([key for key in ordered if chosen is None or key in chosen], tray.snapshots, now, pinned)
    for key in ordered:
        on = chosen is None or key in chosen
        menu_bar.append({"key": key, "name": view.PROVIDER_NAMES.get(key, key), "on": on,
                         "pinned": key in pinned,
                         "note": "已固定，额度用完仍显示" if on and key in pinned else
                         bar_note(True, on, waiting.get(key), now)})
    info = tray.mimo_status()
    manual = {}
    try:
        import mimo_usage
        manual = json.loads(mimo_usage.CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        pass
    manual = manual if isinstance(manual, dict) else {}
    total, used = info.get("total"), info.get("used")
    head = ("已登录控制台" if info.get("logged_in") else "使用手动套餐" if info.get("manual") is not None else
            "尚未配置：登录控制台，或手动填写套餐")
    plan = (f"套餐 {info.get('plan') or ''} 共 {total / 1e9:.2f}B" + (f"，已用 {used / 1e9:.2f}B" if used is not None else "")
            if total else "")
    billions = lambda value: f"{value / 1e9:g}B" if isinstance(value, (int, float)) else str(value or "")  # noqa: E731
    mimo = {"logged_in": bool(info.get("logged_in")), "login_running": bool(info.get("logging_in")),
            "head": head, "plan": plan, "result": info.get("login_result") or info.get("error") or "",
            "can_login": bool(info.get("browser")),
            "manual": {"total": billions(manual.get("total_credits")), "end": str(manual.get("period_end") or ""),
                       "used": billions(manual.get("used_credits")), "name": str(manual.get("plan_name") or "")}}
    health = []
    for name, value in sorted(((tray.performance or {}).get("source_health") or {}).items()):
        status = str((value or {}).get("status") or "未知")
        sessions = value.get("sessions") if isinstance(value, dict) else None
        health.append({"name": name, "value": status + (f" · {sessions} 个会话" if sessions is not None else ""),
                       "warn": view.health_tone(status) == "error"})
    env = os.environ.get("CIRCLOW_PROVIDERS")
    return {"env_note": f"已设置 CIRCLOW_PROVIDERS={env}；本页开关优先于它。" if env else "",
            "switches": switches, "menu_bar": menu_bar, "mimo": mimo, "health": health}


def iq_view(tray) -> dict:
    import model_iq
    status = tray.model_iq_status()
    models = [{"rank": str(index), "name": f"{score.short}（{score.name}）" if score.short != score.name else score.name,
               "vendor": model_iq.provider_label(score.provider), "score": model_iq.score_text(score)}
              for index, score in enumerate(status["models"], 1)]
    return {"key_set": bool(status["key"]), "info": status["info"],
            "models": models, **tray.aa_status(),
            "empty": "" if models else "可配置 ASL 订阅，查看编程榜。"}


def tasks_view(tray) -> dict:
    import settings_view as view
    from settings_window import load_summary
    herdr = getattr(getattr(tray, "tps_monitor", None), "herdr", None)
    text = ""
    if herdr is not None:
        text = f"状态：{herdr.status} · {len(herdr.rows)} 个窗格。同一窗格的会话合并为一个气泡，blocked 显示为“等你确认”。"
        if os.environ.get("CIRCLOW_HERDR"):
            text += f"（环境变量 CIRCLOW_HERDR={os.environ['CIRCLOW_HERDR']} 优先）"
    config = load_summary()
    agents = []
    for agent in [agent for agent in (getattr(tray, "agents", None) or []) if not agent.get("schedule")][:12]:
        title = str(agent.get("title") or agent.get("thread_title") or agent.get("folder") or agent.get("source") or "会话")
        where = " · ".join(part for part in (agent.get("source"), agent.get("folder"),
                                             "herdr " + agent["pane"] if agent.get("pane") else "") if part)
        doing = str(agent.get("doing") or ("工作中" if agent.get("live") else "刚完成"))
        tps = agent.get("tps")
        agents.append({"name": title if len(title) <= 48 else title[:47] + "…", "detail": " · ".join(part for part in (doing, where) if part),
                       "rate": f"{tps:.0f} tok/s" if tps and agent.get("provider") != "gemini" else "",
                       "color": view.monitor_color(str(agent.get("provider") or "")), "live": bool(agent.get("live"))})
    env = any(os.environ.get("CIRCLOW_SUMMARY_" + name) for name in ("URL", "KEY", "MODEL"))
    return {"herdr": bool(herdr.enabled) if herdr is not None else True, "herdr_text": text,
            "summary": {"enabled": bool(config["enabled"]), "url": config["url"], "model": config["model"],
                        "key_set": bool(config["key"]),
                        "env_note": "已设置 CIRCLOW_SUMMARY_* 环境变量，环境变量优先于本页配置。" if env else ""},
            "agents": agents}


def general_view(tray, now: float) -> dict:
    import providers
    import refresh_scheduler
    import settings_view as view
    from settings_window import interval_text
    cadence = []
    for key in tray_positions(spec.key for spec in providers.SPECS):
        cadence.append({"key": key, "name": view.PROVIDER_NAMES.get(key, key), "color": view.monitor_color(key),
                        "idle": interval_text(refresh_scheduler.IDLE[key]),
                        "active": interval_text(refresh_scheduler.ACTIVE[key]),
                        "hover": interval_text(refresh_scheduler.HOVER[key]),
                        "next": tray.scheduler.describe(key, now) if key in tray.snapshots else "未开启"})
    upkeep = getattr(tray, "codex_upkeep", None)
    return {"startup": tray.startup_enabled(), "cadence": cadence,
            "cadence_note": "点开面板或菜单时最快，正在使用其次，静默最慢；读取失败按 30 秒、1、2、5 分钟退避。",
            "sync": tray.sync_status(), "codex": upkeep.view() if upkeep is not None else None}


# ----- the engine ----------------------------------------------------------------------------

def make_icon_class():
    import mac_menu

    class EngineIcon(mac_menu.MacIcon):
        """The tray's stand-in icon; its notices go to the app."""
        output = None

        def notify(self, message: str, title: str = "") -> None:
            if self.output is not None:
                self.output.send("notify", title=title or app_identity.DISPLAY_NAME, body=message)

    return EngineIcon


def make_tray(icons, *, record_root=None, record_build=None):
    """QuotaTray with the Windows-only parts replaced by their macOS versions."""
    import settings_mac
    import tray_app

    class EngineTray(tray_app.QuotaTray):
        def startup_enabled(self) -> bool:
            return settings_mac.login_item_enabled()

        def toggle_startup(self, _icon=None, _item=None) -> None:
            settings_mac.set_login_item(not settings_mac.login_item_enabled())

    return EngineTray(icons=icons, record_root=record_root, record_build=record_build)


class Engine:
    """Turns the tray's state into protocol messages and the app's commands into actions."""

    def __init__(self, tray, icons, output: Output, launcher=None):
        import tray_app
        self.tray, self.icons, self.output, self.launcher = tray, icons, output, launcher
        self.keys = list(tray.snapshots)
        self.prefs = tray_app.load_preferences()
        self.panel = None                      # the source whose panel is open
        self.settings = None                   # {"page", "detail", "range"} while the window is open
        self.sent_icons = {}                   # source -> (image, digest)
        self.last_state = None
        self.settings_cache = (None, 0.0, None)    # (request, when, data)
        self.daily_cache = (0.0, None)
        self.notice = ("", 0.0)
        self.done = False

    # -- commands --
    def handle(self, command: dict, now: float) -> None:
        name = command.get("cmd")
        handler = getattr(self, "cmd_" + str(name), None)
        ident = command.get("id")
        if handler is None:
            log.info("engine: unknown command %r", name)
            return
        try:
            text = handler(command, now)
        except (OSError, ValueError) as error:
            self.say(f"未能保存：{error}", now)
            if ident is not None:
                self.output.send("result", id=ident, ok=False, text=str(error))
            return
        if ident is not None and text is not LATER:
            self.output.send("result", id=ident, ok=True, text="" if text is None else str(text))
        self.settings_cache = (None, 0.0, None)        # show the change at once

    def say(self, text: str, now: float) -> None:
        self.notice = (text, now)

    def look(self) -> None:
        for key, icon in self.icons.items():
            icon.details_visible = key == self.panel
        self.tray.wake.set()

    def cmd_panel(self, command, now):
        provider = command.get("provider")
        self.panel = provider if provider in self.icons else None
        self.look()

    def cmd_menu(self, command, now):
        icon = self.icons.get(command.get("provider"))
        if icon is not None:
            icon.hover_open = bool(command.get("open"))
            self.tray.wake.set()

    def cmd_settings(self, command, now):
        if not command.get("open"):
            self.settings = None
            return
        minutes = command.get("range")
        self.settings = {"page": str(command.get("page") or "overview"),
                         "detail": command.get("detail") if command.get("detail") in self.tray.snapshots else None,
                         "range": minutes if minutes in RANGES else 30}

    def cmd_refresh(self, command, now):
        keys = command.get("providers")
        if keys is not None:
            keys = [key for key in keys if key in self.tray.snapshots]
            if not keys:
                return
        self.tray.scheduler.request(keys, now, "手动刷新")
        self.tray.wake.set()

    def cmd_open_source(self, command, now):
        import mac_menu
        key = command.get("provider")
        if key in self.tray.snapshots and self.launcher is not None:
            threading.Thread(target=mac_menu.open_source, args=(key, self.launcher), name="open-source", daemon=True).start()

    def cmd_set_sources(self, command, now):
        changes = {str(key): bool(value) for key, value in (command.get("changes") or {}).items()}
        self.tray.set_providers(changes)               # a real change ends the tray (restart_requested)
        if self.tray.stop_event.is_set():
            self.say("✓ 已保存，正在重启以应用来源开关…", now)

    def cmd_set_menu_bar(self, command, now):
        import providers
        keys = [str(key) for key in command.get("keys") or []]
        if not set(keys).intersection(providers.enabled_keys()):
            raise ValueError("至少保留一个已开启来源的图标")
        self.tray.save_preferences({"menu_bar": keys})
        self.prefs = {**self.prefs, "menu_bar": keys}
        self.say("✓ 已自动保存", now)

    def cmd_set_pin(self, command, now):
        key = command.get("provider")
        if key not in self.keys or not isinstance(command.get("on"), bool):
            raise ValueError("请先开启数据来源")
        pinned = set(self.prefs.get("pinned_icons") or [])
        if command["on"]:
            pinned.add(key)
        else:
            pinned.discard(key)
        update = {"pinned_icons": sorted(pinned)}
        self.tray.save_preferences(update)
        self.prefs.update(update)

    def cmd_set_startup(self, command, now):
        if bool(command.get("on")) != self.tray.startup_enabled():
            self.tray.toggle_startup()
        self.say("✓ 已自动保存", now)

    def cmd_set_herdr(self, command, now):
        self.tray.save_preferences({"herdr": bool(command.get("on"))})
        self.say("✓ 已自动保存", now)

    def cmd_set_summary(self, command, now):
        from settings_window import load_summary
        saved = load_summary()
        key = command.get("key")
        config = {"url": str(command.get("url") or ""), "model": str(command.get("model") or ""),
                  "key": saved["key"] if key is None else str(key)}
        self.tray.apply_summary_settings(config, bool(command.get("enabled")))
        self.say("✓ 已自动保存", now)

    def cmd_test_summary(self, command, now):
        import agent_tasks
        from settings_window import load_summary
        ident = command.get("id")
        config = load_summary()
        config["url"] = config["url"].strip().rstrip("/")
        if not config["url"].startswith(("http://", "https://")) or not config["model"]:
            return "请先填写 API 地址与模型"
        if not config["url"].endswith("/chat/completions"):
            config["url"] += "/chat/completions"

        def worker():
            try:
                cluster = agent_tasks.Cluster("settings-test", ({"key": "settings-test", "request": "测试任务命名连接",
                                                                 "title": "连接测试", "doing": "检查接口"},))
                reply = agent_tasks.Summarizer(config).request(cluster)
                text, ok = ("连接成功，已收到任务名称", True) if reply.get("title") else ("API 已响应，但没有返回有效任务名称", False)
            except Exception as error:         # never echo the endpoint's reply or the key
                text, ok = "连接失败：" + type(error).__name__ + (f"（HTTP {error.code}）" if hasattr(error, "code") else ""), False
            if ident is not None:
                self.output.send("result", id=ident, ok=ok, text=text)
        threading.Thread(target=worker, name="summary-test", daemon=True).start()
        return LATER

    def cmd_set_iq_key(self, command, now):
        key = str(command.get("key") or "").strip()
        if key:
            self.tray.save_model_iq(key, None)
            self.say("✓ 已保存 Key", now)

    def cmd_refresh_iq(self, command, now):
        if key := str(command.get("key") or "").strip():
            self.tray.save_model_iq(key, None, wake=False)
        return self._read_scores(command, self.tray.refresh_model_iq)

    def cmd_set_aa_key(self, command, now):
        if not isinstance(command.get("key"), str):
            raise ValueError("缺少 AA API Key 字段")

        def save():
            self.tray.save_aa_key(command["key"])
            return "✓ 已保存 AA API Key" if command["key"].strip() else "✓ 已清除 AA API Key"
        return self._read_scores(command, save)

    def cmd_refresh_aa(self, command, now):
        def refresh():
            if key := str(command.get("key") or "").strip():
                self.tray.save_aa_key(key, wake=False)
            return self.tray.refresh_aa()
        return self._read_scores(command, refresh)

    def _read_scores(self, command, action):
        ident = command.get("id")
        def worker():
            try:
                text = action()
            except Exception:
                text = "未能保存或读取，请检查本机配置"
            self.say(text, time.time())
            self.settings_cache = (None, 0.0, None)
            if ident is not None:
                self.output.send("result", id=ident, ok=text.startswith("✓"), text=text)
        threading.Thread(target=worker, name="model-iq-now", daemon=True).start()
        return LATER

    def cmd_open_session(self, command, now):
        key = str(command.get("key") or "")
        threading.Thread(target=self.tray.open_session, args=(key,), name="open-session", daemon=True).start()

    def cmd_merge(self, command, now):
        return self.tray.merge(str(command.get("first") or ""), str(command.get("second") or "")) or ""

    def cmd_split(self, command, now):
        members = self.tray.split(str(command.get("key") or ""))
        return str(len(members)) if members else ""

    def cmd_mimo_login(self, command, now):
        import mimo_usage
        if not mimo_usage.edge_path():
            self.tray.mimo_login_result = "未找到 Chrome / Edge / Chromium / Brave，无法打开登录窗口；可手动填写套餐"
            return self.tray.mimo_login_result
        self.tray.mimo_login()
        return "已打开登录窗口"

    def cmd_mimo_logout(self, command, now):
        self.tray.mimo_logout()

    def cmd_save_mimo_manual(self, command, now):
        total, end = str(command.get("total") or "").strip(), str(command.get("end") or "").strip()
        if not total or not end:
            return None
        self.tray.save_mimo_manual(total, end, str(command.get("used") or "").strip(), str(command.get("name") or "").strip())
        self.say("✓ 已保存手动套餐", now)

    def cmd_save_credit_dates(self, command, now):
        if not isinstance(command.get("dates"), str):
            raise ValueError("请填写到期日或清空日期")
        self.tray.save_credit_dates(command.get("owner"), command["dates"])
        self.say("已更新本机的积分到期提醒", now)

    def cmd_test_notify(self, command, now):
        self.tray.test_notification()

    def cmd_codex_options(self, command, now):
        upkeep = getattr(self.tray, "codex_upkeep", None)
        if upkeep is None:
            raise ValueError("Codex 来源未启用")
        upkeep.configure(command, now)

    def cmd_codex_update(self, command, now):
        upkeep = getattr(self.tray, "codex_upkeep", None)
        return upkeep.update_now() if upkeep is not None else "没有 Codex"

    def cmd_open_data_folder(self, command, now):
        import settings_mac
        settings_mac.shell_open(settings_mac.data_dir())

    def cmd_quit(self, command, now):
        self.done = True

    # -- output --
    def send_icons(self, now: float) -> None:
        import mac_menu
        import providers
        for key in self.keys:
            icon = self.icons[key]
            image = icon.icon
            if image is None:
                snapshot = self.tray.snapshots[key]
                performance = dict(self.tray.performance.get("providers", {}).get(key, {}))
                image = mac_menu.status_image(snapshot, providers.get(key).letter, performance)
            sent = self.sent_icons.get(key)
            if sent is not None and sent[0] is image:
                continue
            data = png_base64(image)
            digest = hashlib.sha1(data.encode("ascii")).hexdigest()
            if sent is None or sent[1] != digest:
                self.output.send("icon", key=key, png=data, scale=image.size[1] / mac_menu.ICON_POINTS,
                                 template=os.environ.get("CIRCLOW_MENU_ICONS", "mono").strip().lower() != "color")
            self.sent_icons[key] = (image, digest)

    def state(self, now: float) -> dict:
        import mac_menu
        chosen = mac_menu.menu_bar_keys(self.keys, self.prefs)
        shown, _waiting = mac_menu.bar_shown(chosen, self.tray.snapshots, now, self.prefs.get("pinned_icons"))
        sync = f"同步：{self.tray.sync_status()}" if getattr(self.tray, "sync", None) is not None else ""
        items = [item_view(self.tray, key, key in shown, now, sync) for key in item_order(self.keys)]
        panel = None
        if self.panel is not None:
            try:                                  # a broken panel must not hold back the menu bar
                model = self.tray.panel(self.panel)
                panel = (panel_view(model, now, self.tray.snapshots.get(self.panel), usable_intel(self.tray, model, now))
                         if model is not None else None)
            except Exception:
                log.exception("engine: the %s panel could not be built", self.panel)
        return {"items": items, "panel": panel, "settings": self.settings_view(now)}

    def settings_view(self, now: float) -> dict | None:
        request = self.settings
        if request is None:
            return None
        key = (request["page"], request["detail"], request["range"])
        cached_key, when, data = self.settings_cache
        if cached_key == key and 0 <= now - when < SETTINGS_EVERY and data is not None:
            return data
        page = request["page"]
        data = {"page": page, "notice": self.notice[0] if now - self.notice[1] < 6 else ""}
        try:
            if page == "overview":
                when_daily, daily = self.daily_cache
                if daily is None or not 0 <= now - when_daily < DAILY_EVERY:
                    daily = daily_view(self.tray, now)
                    self.daily_cache = (now, daily)
                events = list(getattr(self.tray.tps_monitor, "events", []) or [])
                data["overview"] = overview_view(self.tray, now, request["range"], events, daily)
                chosen = mac_menu_choice(self.prefs, self.keys)
                shown = mac_bar_shown(chosen, self.tray, now, self.prefs.get("pinned_icons"))
                hidden = [key for key in chosen if key not in shown]
                data["overview"]["hidden"] = f"菜单栏暂时隐藏了 {len(hidden)} 个额度已用完的来源" if hidden else ""
            elif page == "detail" and request["detail"]:
                data["detail"] = detail_view(self.tray, request["detail"], now)
            elif page == "sources":
                choice = self.prefs.get("menu_bar")
                data["sources"] = sources_view(self.tray, now, choice if isinstance(choice, list) else None,
                                               self.prefs.get("pinned_icons") or [])
            elif page == "iq":
                data["iq"] = iq_view(self.tray)
            elif page == "tasks":
                data["tasks"] = tasks_view(self.tray)
            elif page == "general":
                data["general"] = general_view(self.tray, now)
        except Exception:
            log.exception("engine: the %s page could not be built", page)
        self.settings_cache = (key, now, data)
        return data

    def publish(self, now: float) -> None:
        self.send_icons(now)
        state = clean(self.state(now))
        if state != self.last_state:
            self.output.send("state", now=now, **state)
            self.last_state = state


def mac_menu_choice(prefs: dict, keys) -> list[str]:
    import mac_menu
    return mac_menu.menu_bar_keys(list(keys), prefs)


def mac_bar_shown(chosen, tray, now, pinned=()) -> list[str]:
    import mac_menu
    return mac_menu.bar_shown(chosen, tray.snapshots, now, pinned)[0]


def read_commands(stream, inbox: queue.Queue) -> None:
    """The app's commands, one JSON object per line; None at the end of input."""
    try:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                command = json.loads(line)
            except ValueError:
                log.warning("engine: unreadable command line")
                continue
            if isinstance(command, dict):
                inbox.put(command)
    finally:
        inbox.put(None)


def run_engine() -> int:
    """`circlow-engine --engine`: the readers for the SwiftUI app, until stdin closes."""
    import icon_art
    import mac_menu
    import settings_mac
    import tray_app

    handle = mac_menu._lock_instance()
    if handle is None:
        return EXIT_RUNNING
    mac_menu._logger()
    output = Output(protocol_stream())
    os.startfile = settings_mac.shell_open             # type: ignore[attr-defined]  # links the tray opens
    icon_art.set_mono(os.environ.get("CIRCLOW_MENU_ICONS", "mono").strip().lower() != "color")
    try:
        if settings_mac.migrate_login_item():
            log.info("login item moved to %s", settings_mac.LAUNCH_AGENT_LABEL)
    except OSError:
        log.warning("login item migration skipped", exc_info=True)
    threading.Thread(target=mac_menu.clean_leftovers, name="runtime-cleanup", daemon=True).start()

    keys = list(tray_app.PROVIDERS)
    EngineIcon = make_icon_class()
    EngineIcon.output = output
    icons = {key: EngineIcon(key) for key in keys}
    tray = make_tray(icons, **mac_menu.record_options())
    if "codex" in keys and sys.platform == "darwin":
        import codex_upkeep
        tray.codex_upkeep = codex_upkeep.MacUpkeep(
            tray_app.DATA_DIR / "codex_upkeep.json",
            lambda title, body: output.send("notify", title=title, body=body))
        def codex_active():
            scanned = getattr(tray, "scanned_at", 0)
            return not scanned or not 0 <= time.time() - scanned <= 32 or tray.source_working("codex")
        tray.codex_upkeep.active = codex_active
    engine = Engine(tray, icons, output, mac_menu.MenuState(keys))
    inbox: queue.Queue = queue.Queue()
    commands = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")    # UTF-8 whatever the locale (Windows)
    threading.Thread(target=read_commands, args=(commands, inbox), name="app-commands", daemon=True).start()
    output.send("hello", version=PROTOCOL, pid=os.getpid())
    log.info("engine started for the SwiftUI app (%s)", ", ".join(keys))
    tray.start_workers()
    next_tick = 0.0
    try:
        while not engine.done:
            now = time.time()
            quiet = tray.saving(now) and engine.panel is None and engine.settings is None
            gap = tray_app.QUIET_DRAW if quiet else 1.0
            try:
                command = inbox.get(timeout=max(0.05, next_tick - time.monotonic()))
            except queue.Empty:
                command = False
            if command is None:
                log.info("engine: the app closed its end; stopping")
                break
            if command:
                engine.handle(command, time.time())
                while True:                              # take a burst of commands together
                    try:
                        more = inbox.get_nowait()
                    except queue.Empty:
                        break
                    if more is None:
                        engine.done = True
                        break
                    engine.handle(more, time.time())
                next_tick = 0.0
            if tray.stop_event.is_set():
                break
            if time.monotonic() >= next_tick:
                try:
                    engine.publish(time.time())
                except Exception:
                    log.exception("engine: publishing failed")
                next_tick = time.monotonic() + gap
    finally:
        restart = bool(getattr(tray, "restart_requested", False))
        try:
            mac_menu._finish_tray(tray)
            output.send("restart" if restart else "quit")
        finally:
            handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_engine())
