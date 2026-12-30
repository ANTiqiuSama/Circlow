"""Render README demo images from demo data: python demo_assets.py

The readings below are made up; everything drawn from them is the program's
own work. Panels come from QuotaTray.panel and icons from tray_icons, in the
Windows layout, so the pictures cannot show a state the program never shows.
Nothing is read from this machine's accounts, records or settings."""
from __future__ import annotations

import random
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

import aa_iq
import agent_panel as ap
import agent_tasks
import mimo_usage
import quota_sources
import tray_app
import tray_icons
from forecast import QuotaHistory
from quota_sources import QuotaSnapshot

NOW = datetime(2026, 12, 31, 15, 0).timestamp()      # fixed, so every run draws the same clock times
MINUTE, HOUR, DAY = 60, 3600, 86400
SHOWN = ("codex", "grok", "mimo")
SETTLED = 12                                         # seconds until the chart has zoomed out to 5 hours


def snapshot(provider: str, remaining: float, resets_in: float, week: tuple[float, float] | None = None,
             **extra) -> QuotaSnapshot:
    label, minutes = quota_sources.LABELS[provider]
    if week:
        extra.update(secondary_window_minutes=10080, secondary_used_percent=100 - week[0],
                     secondary_remaining_percent=week[0], secondary_resets_at=int(NOW + week[1]))
    return QuotaSnapshot(provider, label, minutes or 300, 100 - remaining, remaining, int(NOW + resets_in), NOW,
                         False, None, **extra)


def demo_history(path: Path, snapshots: dict) -> QuotaHistory:
    """Readings every 10 minutes for 5 hours, ending at the snapshots' own."""
    history = QuotaHistory(path)
    codex, grok, mimo = (snapshots[key] for key in SHOWN)
    started = codex.resets_at - 5 * HOUR
    for step in range(30, -1, -1):
        at = NOW - step * 10 * MINUTE
        if at >= started:                            # used up 40 minutes ago
            history.add("codex", at, min(100.0, 100 * (at - started) / (NOW - 40 * MINUTE - started)), codex.resets_at)
        history.add("codex:secondary", at, codex.secondary_used_percent - 14 * step / 30, codex.secondary_resets_at)
        history.add("grok", at, grok.used_percent - (4 if step > 18 else 0), grok.resets_at)
        history.add("mimo", at, mimo.used_percent, mimo.resets_at)
    return history


def demo_plan() -> SimpleNamespace:
    """A year's MiMo plan, 60 days in."""
    total, used, daily = 49.2e9, 5.9e9, 98e6
    end = datetime.fromtimestamp(NOW) + timedelta(days=305)
    return SimpleNamespace(
        total=total, used=used, remaining=total - used, used_percent=100 * used / total,
        period_start=NOW - 60 * DAY, period_end=end.timestamp(), pace_daily=daily,
        exhausts_at=NOW + (total - used) / daily * DAY, today_used=126e6, today_tokens=1.4e6,
        day=datetime.fromtimestamp(NOW).strftime("%Y-%m-%d"), anchor_at=NOW, error=None)


def demo_agent(key: str, provider: str, title: str, doing: str, live: bool) -> dict:
    return {"key": key, "provider": provider, "source": "", "model": "", "title": title, "thread_title": "",
            "request": title, "doing": doing, "live": live, "at": NOW, "parent": "", "role": "", "folder": "",
            "tps": None, "schedule": ""}


@contextmanager
def demo_tray():
    """The Windows tray without its window, icons, readers or saved files."""
    plan = demo_plan()
    tracker = SimpleNamespace(view=lambda now=None: plan, tokens_today=lambda now=None: plan.today_tokens)
    letters = {key: tray_app.provider_registry.get(key).letter for key in SHOWN}
    with (tempfile.TemporaryDirectory() as folder, patch("time.time", return_value=NOW),
          patch.object(tray_app, "PROVIDERS", letters), patch.object(quota_sources, "_MIMO_TRACKER", tracker),
          patch.dict("os.environ", {aa_iq.ENV_KEY: ""})):
        tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.compact_resets = tray.pool_periods = tray.include_latest_grok = True      # Windows, on any system
        tray.snapshots = {
            "codex": snapshot("codex", 0, 2 * HOUR + 13 * MINUTE, (38, 3 * DAY + 4 * HOUR), credits_balance=59_800.0),
            "grok": snapshot("grok", 72, 4 * DAY + 6 * HOUR),
            "mimo": quota_sources.mimo_snapshot(plan)}
        tray.history = demo_history(Path(folder) / "history.json", tray.snapshots)
        tray.performance = {"providers": {
            "codex": {"label": "Codex", "display_tps": 85.0, "active_sessions": 2, "first_output_seconds": 1.1,
                      "today_tokens": 38.2e6, "today_cost": 21.4},
            "grok": {"label": "Grok", "active_sessions": 0},
            "mimo": {"label": "Xiaomi MiMo", "active_sessions": 0}}}
        tray.agents = [demo_agent("a", "codex", "重构悬停面板", "编辑 hover_details.py", True),
                       demo_agent("b", "codex", "补齐测试", "运行测试", True),
                       demo_agent("c", "grok", "整理文档", "刚完成", False)]
        tray.agent_groups = agent_tasks.AgentGroups(Path(folder) / "groups.json")
        tray.summarizer = agent_tasks.Summarizer(None)
        tray.hint_advisor = SimpleNamespace(lookup=lambda data: (("idea", "codex", "可先检查测试结果，再决定是否发布"),))
        tray.tps_monitor = SimpleNamespace(recent_work=[], events=(), schedules=[])
        tray.clusters, tray.reset_outlook, tray.aa_state, tray.aa_saved = {}, None, None, False
        yield tray


def render(destination: Path, scale: float = 1.5) -> Path:
    random.seed(0)                                   # the bubbles' breathing starts at a random phase
    frames = []
    with demo_tray() as tray:
        for provider in SHOWN:
            scene, moment = ap.Scene(), 0.0
            scene.set_model(tray.panel(provider), moment)
            for _ in range(SETTLED * 60):
                moment += 1 / 60
                scene.step(moment, None, False, False)
            frames.append(scene.render(scale))
    sheet = Image.new("RGBA", (sum(f.width for f in frames), max(f.height for f in frames)), (31, 52, 74, 255))
    x = 0
    for frame in frames:
        sheet.alpha_composite(frame, (x, 0))
        x += frame.width
    destination.parent.mkdir(parents=True, exist_ok=True)
    sheet.convert("RGB").save(destination, optimize=True)
    return destination


def demo_icons() -> list[tuple[str, Image.Image]]:
    """Each source's Windows tray icon, then the countdown and TPS states."""
    pools = [{"key": key, "label": label, "window_minutes": 300, "remaining_percent": left, "resets_at": int(NOW + 3 * HOUR)}
             for key, label, left in (("argon", "Argon", 64), ("claude_gpt", "Claude/GPT", 38), ("gemini", "Gemini", 81))]
    examples = [
        ("Codex 83 / 73", snapshot("codex", 83, 3 * HOUR, (73, 5 * DAY))),
        ("Grok 42", snapshot("grok", 42, 3 * DAY)),
        ("Gemini, 3 pools", snapshot("gemini", 64, 3 * HOUR, pools=pools)),
        ("Claude 62 / 48", snapshot("claude", 62, 2 * HOUR, (48, 4 * DAY))),
        ("MiMo 88", quota_sources.mimo_snapshot(demo_plan())),
        ("Reset in 5 days", snapshot("codex", 90, 3 * HOUR, (0, 5 * DAY))),
    ]
    letter = lambda item: tray_app.provider_registry.get(item.provider).letter  # noqa: E731
    with patch("time.time", return_value=NOW):
        icons = [(name, tray_icons.make_provider_icon(item, letter(item), now=NOW)) for name, item in examples]
        busy = examples[0][1]
        icons.append(("Active 86 TPS", tray_icons.make_display_icon(busy, letter(busy), {"active_sessions": 1, "display_tps": 86})))
    return icons


def render_icons(destination: Path) -> Path:
    width, column = 1160, 160
    sheet = Image.new("RGBA", (width, 218), (32, 31, 30, 255))
    draw = ImageDraw.Draw(sheet)
    title, label = ap.ui_font(18, "bold"), ap.ui_font(12)
    draw.text((20,12), "Windows tray states (sample data) - 16px enlarged 5x and icon sizes", font=title, fill=(240,238,230))
    for index,(name,icon) in enumerate(demo_icons()):
        x = 20 + index*column
        frame = icon.resize((16,16),Image.Resampling.LANCZOS)
        sheet.alpha_composite(frame.resize((80,80),Image.Resampling.NEAREST),(x+35,42))
        draw.text((x+80,129), name, font=label, fill=(205,201,194), anchor="mm")
        for j,size in enumerate((16,20,24,32)):
            actual = icon.resize((size,size),Image.Resampling.LANCZOS)
            sheet.alpha_composite(actual,(x+8+j*36,169-size))
            draw.text((x+8+j*36+size/2,183), str(size), font=label, fill=(148,145,140), anchor="mm")
    destination.parent.mkdir(parents=True,exist_ok=True)
    sheet.convert("RGB").save(destination,optimize=True)
    return destination


if __name__ == "__main__":
    print(render(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("assets") / "panel-demo.png"))
    if len(sys.argv) == 1:
        print(render_icons(Path(__file__).with_name("assets") / "icons-demo.png"))
