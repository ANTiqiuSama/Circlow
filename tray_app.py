from __future__ import annotations

import app_identity  # first: adopts the old CODEX_QUOTA_* settings before other modules read them
if __name__ == "__main__":
    app_identity.migrate_data_dir()   # before any module reads its files (PROVIDERS below reads providers.json)
import ctypes
import dataclasses
import itertools
import json
import logging
import logging.handlers
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

try:
    import pystray
    import hover_details
    from hover_details import HoverDetails, HoverIcon
except ImportError:   # macOS: mac_menu drives QuotaTray headless with its own icons and panel
    pystray = hover_details = HoverDetails = HoverIcon = None
from PIL import Image

import accounts
import agent_panel
import agent_tasks
import agent_hints
import forecast as forecast_module
from forecast import Forecast, QuotaHistory, duration_text, reset_distance
import quota_sources
from quota_sources import (
    mimo_snapshot,
    mimo_tracker,
    QuotaSnapshot,
    collect,
    dump_snapshot,
    get_claude_quota,
    get_codex_quota,
    get_grok_quota,
    parse_codex_session_limits,
    load_cached_snapshots,
    placeholder,
    save_cached_snapshots,
)
import herdr_source
import session_links
import launchers
import sync_hub
import codex_upkeep
from credit_watch import CreditWatch
from local_sync import LocalSync, PERFORMANCE_SAVE_SECONDS  # noqa: F401
from quota_charts import (ChartData, detail_windows, menu_summary, panel_windows, provider_letter, reset_plan,
                          weekly_series_name, window_label)  # noqa: F401
from quota_windows import percent_number, planned_reset, pool_series, quota_depleted, quota_low, window_series, window_tones
from tray_slots import IconSlots, REORDER_MIN_SECONDS  # noqa: F401
import mimo_usage
import providers as provider_registry
import model_iq
import aa_iq
import aa_key
import power_source
import reset_watch
import reset_audit
from refresh_scheduler import RefreshScheduler
from tray_icons import (  # noqa: F401  (re-exported for callers and tests)
    EXHAUSTED_REMAINING, ERROR_PREFIX_RE, PACED_PROVIDERS, _rounded, countdown_value, exhaustion_text, exhaustion_threshold,
    icon_windows, locked_slots, make_display_icon, make_provider_icon, make_tps_icon, pace_marker, quota_exhausted,
    stale_note, usable_again_at)
from tps_sources import PERFORMANCE_PATH, TpsMonitor, first_output_text, performance_signature, save_performance
import pricing
import record_safety
import usage_ledger
from usage_store import UsageStore, WeeklyLedger, insights as usage_insights


APP_NAME = app_identity.APP_NAME
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / APP_NAME
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Shown providers (key -> icon letter), in registry order; see providers.py.
PROVIDERS = {key: provider_registry.get(key).letter for key in provider_registry.enabled_keys()}
# Sources whose click opens a new Herdr tab running that agent (herdr --kind).
HERDR_AGENTS = launchers.HERDR_AGENTS
log = logging.getLogger(APP_NAME)


def has_panel(provider: str, snapshot: QuotaSnapshot | None) -> bool:
    """Every quota source gets the bubble panel except Claude without a plan."""
    if provider != "claude" or snapshot is None:
        return True
    return not (snapshot.display_remaining is None and "订阅" in (snapshot.error or ""))


def reset_hint(timestamp: int | None) -> str:
    if not timestamp:
        return ""
    countdown = reset_countdown(timestamp)
    return countdown if countdown == "已到重置时间" else f"{countdown}后重置"


def pool_lines(snapshot: QuotaSnapshot) -> list[str]:
    """One line per extra model pool (Antigravity), ring pool first."""
    lines = []
    for pool in snapshot.pools or []:
        left = pool.get("remaining_percent")
        value = "未知" if left is None else f"剩余 {percent_number(left)}%"
        reset = f" · {reset_text(pool['resets_at'])} 重置" if pool.get("resets_at") else ""
        lines.append(f"  {pool.get('label') or pool.get('key')}：{value}{reset}")
    return lines


def reset_text(timestamp: int | None) -> str:
    if not timestamp:
        return "重置时间未知"
    moment = datetime.fromtimestamp(timestamp).astimezone()
    offset = moment.strftime("%z")
    zone = f"UTC{offset[:3]}:{offset[3:]}"
    return moment.strftime("%Y-%m-%d %H:%M") + f"（{zone}）"


def window_idle(snapshot: QuotaSnapshot) -> bool:
    """A fresh window nobody has used yet: full quota, no reset scheduled."""
    return snapshot.resets_at is None and snapshot.used_percent == 0 and snapshot.error is None


def reset_countdown(timestamp: int | None) -> str:
    if not timestamp:
        return "未知"
    delta = int(timestamp - time.time())
    if delta <= 0:
        return "已到重置时间"
    days, rem = divmod(delta, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days} 天 {hours} 小时"
    return f"{hours} 小时 {minutes} 分"


def quota_line(snapshot: QuotaSnapshot, history=None) -> str:
    second = window_label(snapshot.secondary_window_minutes) or "第二窗口"
    if snapshot.remaining_percent is None and snapshot.secondary_remaining_percent is None:
        status = "未知/获取失败"
    elif window_tones(snapshot, time.time(), history).get(snapshot.provider) == "muted":
        status = f"{second}剩余 {percent_number(snapshot.secondary_remaining_percent, 1)}%"
        if quota_low(snapshot.secondary_remaining_percent):
            status += " · 低额度"
    elif 0 in locked_slots(snapshot):
        status = f"{second}剩余 {percent_number(snapshot.secondary_remaining_percent)}%"
    elif snapshot.remaining_percent is None:
        # One window known is still worth showing (e.g. Claude weekly without its 5 h reading).
        first = window_label(snapshot.window_minutes) or "当前窗口"
        status = f"{first}未知 · {second}剩余 {percent_number(snapshot.secondary_remaining_percent)}%"
    else:
        used = 100.0 - snapshot.remaining_percent if snapshot.used_percent is None else snapshot.used_percent
        status = f"剩余 {percent_number(snapshot.remaining_percent)}% · 已用 {used:.0f}%"
        if snapshot.secondary_remaining_percent is not None:
            status += f" · {second}剩余 {percent_number(snapshot.secondary_remaining_percent)}%"
        for pool in (snapshot.pools or [])[1:]:
            if pool.get("remaining_percent") is not None:
                status += f" · {pool.get('label') or pool.get('key')} {percent_number(pool['remaining_percent'])}%"
    stale = " · 旧数据" if snapshot.stale else ""
    return f"{snapshot.label}: {status}{stale}"


# Battery saver (power_source), while no source works, nothing produced output
# for QUIET_AFTER seconds and no panel or menu is open: the local records are
# scanned when they grew (TpsMonitor.stirred) or every QUIET_SCAN seconds, and
# icons and tooltips are redrawn when their figures change or every QUIET_DRAW
# seconds, so a reset countdown moves within that.
QUIET_AFTER = 120
QUIET_SCAN = 30
IDLE_SCAN = 5                 # AC, no panel or recent output; check for changed records every second
QUIET_DRAW = 15
PREFERENCES_PATH = DATA_DIR / "settings.json"


def load_preferences() -> dict:
    try:
        value = json.loads(PREFERENCES_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}
RESET_PATH = DATA_DIR / "codex_reset.json"
RESET_AUDIT_PATH = DATA_DIR / "codex_reset_history.jsonl"
IQ_STATE_PATH = DATA_DIR / "model_iq.json"
IQ_CONFIG_PATH = DATA_DIR / "model_iq_config.json"     # AI Stupid Level key + chosen models
AA_STATE_PATH = DATA_DIR / "aa_iq.json"                # local rankings only
AA_KEY_PATH = DATA_DIR / "aa_key.bin"                  # DPAPI on Windows, Keychain on macOS
# Providers whose quota resets raise a Windows notification.
RESET_NOTIFY = {part.strip().lower() for part in (os.environ.get("CIRCLOW_RESET_NOTIFY") or "codex,grok,claude").split(",") if part.strip()}
RESET_NOTIFY_MIN_GAIN = 10.0     # percentage points regained before it counts as a reset


def reset_changes(old: QuotaSnapshot | None, new: QuotaSnapshot | None, now: float, history=None) -> list[str]:
    """Windows whose quota came back between two reads, as short lines."""
    if old is None or new is None or new.error or new.stale:
        return []
    lines, locked = [], locked_slots(new, now)
    tones = window_tones(new, now, history)
    for slot, (minutes, before, after, old_reset, new_reset) in enumerate((
            (new.window_minutes, old.remaining_percent, new.remaining_percent, old.resets_at, new.resets_at),
            (new.secondary_window_minutes, old.secondary_remaining_percent, new.secondary_remaining_percent,
             old.secondary_resets_at, new.secondary_resets_at))):
        old_minutes = old.secondary_window_minutes if slot else old.window_minutes
        if old_minutes != minutes or quota_sources.switched(new, old):
            continue  # a plan/account change is not a reset
        if slot in locked or tones.get(window_series(new.provider, minutes, bool(slot))) == "muted":
            continue
        if before is None or after is None or after - before < RESET_NOTIFY_MIN_GAIN:
            continue
        if new.provider == "claude" and after < 95:
            continue
        moved = old_reset is None or new_reset is None or abs(new_reset - old_reset) > 60
        if not moved and after < 95:
            continue
        early = bool(old_reset) and now < old_reset - 300
        lines.append(f"{window_label(minutes) or '额度'}窗口：{before:.0f}% → {after:.0f}%" + ("（提前重置）" if early else ""))
    return lines


def startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    interpreter = Path(sys.executable)
    windowless = interpreter.with_name("pythonw.exe")
    runner = windowless if windowless.is_file() else interpreter
    return f'"{runner}" -X utf8 "{Path(__file__).resolve()}"'


def restart_environment() -> dict[str, str]:
    environment = dict(os.environ)
    if getattr(sys, "frozen", False):
        # The new instance must own its extraction directory after the old exits.
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return environment


def relaunch(*arguments: str) -> None:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.extend(("-X", "utf8", str(Path(__file__).resolve())))
    subprocess.Popen([*command, *arguments], env=restart_environment(),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class QuotaTray(ChartData, LocalSync, IconSlots):
    # The native Mac menu still consumes its own banner and alert protocol.
    include_latest_grok = sys.platform == "win32"  # extra model in the Windows score strip
    compact_resets = sys.platform != "darwin"
    pool_periods = sys.platform != "darwin"      # the Mac card has no room for both windows of each model pool
    # Class-level so test doubles built with __new__ share the same guarantees.
    ui_lock = threading.RLock()
    refresh_lock = threading.Lock()
    history: QuotaHistory | None = None
    scheduler: RefreshScheduler | None = None

    @property
    def letters(self) -> dict:
        """The shown sources and their icon letters (PROVIDERS)."""
        return PROVIDERS

    def __init__(self, icons: dict | None = None, *, record_root: Path | None = None,
                 record_build: str | None = None) -> None:
        """`icons`: per-source stand-ins from another frontend (mac_menu), which
        runs this tray headless: no pystray icons, no Windows startup entry.
        Each needs the attributes the mixins touch: icon, title, visible,
        details_visible, hover_open, update_menu(), notify(), stop()."""
        # Only the single-instance tray/engine owns recovery. Diagnostics,
        # renderers and test instances must never rotate a user's backups.
        self.record_root = record_root
        if record_root is not None:
            record_safety.checkpoint(record_root, startup_build=record_build or build_stamp())
        # Show cached values immediately; reading the CLIs can take ~25 s.
        cached = load_cached_snapshots()
        self.snapshots = {provider: cached.get(provider) or placeholder(provider) for provider in PROVIDERS}
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.history = QuotaHistory()
        self.credit_watch = CreditWatch((record_root or DATA_DIR) / "codex_credits.json")
        self.scheduler = RefreshScheduler(PROVIDERS, time.time())
        self.usage = UsageStore()
        self.weekly = WeeklyLedger()
        self.tps_monitor = TpsMonitor(store=self.usage)
        if record_root is not None:
            # Load the board before the UI starts. Today's live counter can
            # still use restored replies until the first log scan completes.
            self.usage_ledger = usage_ledger.UsageLedger.for_home()
            if self.usage_ledger.restore_saved():
                log.info("restored usage ledger, %d sources", len(self.usage_ledger.totals))
        self.apply_preferences(load_preferences())
        self.performance = self.tps_monitor.snapshot(time.time())
        self.agents: list[dict] = []
        self.agent_groups = agent_tasks.AgentGroups()
        self.summarizer = agent_tasks.Summarizer(agent_tasks.summary_config())
        self.hint_advisor = agent_hints.HintAdvisor(agent_tasks.summary_config())
        self.dismiss_hover = threading.Event()
        self.settings_ui = None
        self.clusters: dict[str, agent_tasks.Cluster] = {}
        self.last_samples: dict[str, float | None] = {}
        self.saved_signature: str | None = None
        self.saved_at = 0.0
        self.mimo_view_at = 0.0
        self.mimo_ingested = 0       # tps_monitor.added_total already handed to the MiMo ledger
        self.order_checked_at = 0.0
        self.reset_outlook = reset_watch.load(RESET_PATH) if reset_watch.ENABLED else None
        self.iq_state = model_iq.load_state(IQ_STATE_PATH)
        self.iq_config = model_iq.load_config(IQ_CONFIG_PATH)
        self.aa_state = aa_iq.load_state(AA_STATE_PATH)
        self.aa_lock = threading.Lock()
        self.aa_wake = threading.Event()
        self.aa_saved = None   # checked by the worker, never block panel drawing on Keychain
        self.iq_lock = threading.Lock()
        self.iq_wake = threading.Event()
        self.power = power_source.PowerWatch()
        # Codex upkeep: Windows checks Codex's model catalog and shares it
        # through the sync; the Mac engine sets codex_upkeep, which updates
        # its Codex when another device reports a model it lacks.
        self.codex_watch = codex_upkeep.ModelWatch() if sys.platform == "win32" and "codex" in PROVIDERS else None
        self.codex_upkeep = None
        # Cached figures may use a different alert threshold.  Notify once
        # after a fresh high forecast arrives, then suppress repeats this run.
        self.reset_alerted = "unknown"
        if icons is not None:
            self.icons = icons
            self.slots = list(icons.values())
            return
        self.migrate_startup()
        self.icons = {
            provider: HoverIcon(
                f"{APP_NAME}-{provider}",
                make_display_icon(self.snapshots[provider], letter, self.performance["providers"][provider]),
                self.tooltip(provider),
                menu=self.build_menu(provider),
            )
            for provider, letter in PROVIDERS.items()
        }
        self.slots = list(self.icons.values())   # fixed tray icons; providers move between them
        for index, icon in enumerate(self.slots):
            icon.icon_id = index                  # one ID per slot, so Windows tracks each icon on its own
            icon.dismiss_hover = self.dismiss_hover

    # ----- text and card content -------------------------------------------------

    def forecasts(self, provider: str) -> list[tuple[str, Forecast]]:
        return [(label, outlook) for label, outlook, *_rest in self.window_outlooks(provider)]

    def window_outlooks(self, provider: str, now: float | None = None) -> list[tuple]:
        """(label, Forecast, remaining %, resets_at, minutes) per quota window."""
        snapshot = self.snapshots[provider]
        if self.history is None or snapshot.stale or snapshot.held or snapshot.error:
            return []
        now = now or time.time()
        tones = window_tones(snapshot, now, getattr(self, "history", None))
        if snapshot.pools:
            return [(label, forecast_module.forecast(self.history.samples(names[0]), now, left, reset, minutes),
                     left, reset, minutes) for label, left, reset, minutes, names in detail_windows(snapshot, now)
                    if tones.get(names[0]) != "muted"]
        deadline = reset_watch.planning_deadline(self, provider, now)
        result = [(window_label(snapshot.window_minutes), self.history.forecast_for(snapshot, now, deadline=deadline),
                   snapshot.remaining_percent, planned_reset(snapshot.resets_at, deadline), snapshot.window_minutes)]
        if snapshot.secondary_remaining_percent is not None:
            result.append((window_label(snapshot.secondary_window_minutes) or "第二窗口",
                           self.history.forecast_for(snapshot, now, secondary=True, deadline=deadline),
                           snapshot.secondary_remaining_percent, planned_reset(snapshot.secondary_resets_at, deadline),
                           snapshot.secondary_window_minutes))
        locked = locked_slots(snapshot, now)
        return [item for slot, item in enumerate(result) if slot not in locked
                and tones.get(window_series(provider, item[-1], bool(slot))) != "muted"]

    def headline_forecast(self, provider: str) -> tuple[str, str]:
        """The most urgent forecast, prefixed with its window when there are two."""
        if provider == "mimo":
            return self.mimo_forecast()
        snapshot = self.snapshots.get(provider)
        if snapshot is not None and (snapshot.stale or snapshot.held or snapshot.error):
            return stale_note(snapshot, time.time()), "warn"
        if snapshot is not None and snapshot.pools:
            return self.pool_forecast(provider)
        state, empty = self.exhausted_state(provider)
        if state:
            now = time.time()
            minutes = (snapshot.window_minutes, snapshot.secondary_window_minutes)
            names = "、".join(window_label(minutes[slot]) or "当前" for slot in empty)
            deadline = reset_watch.planning_deadline(self, provider, now)
            resets = tuple(planned_reset(t, deadline) for t in (snapshot.resets_at, snapshot.secondary_resets_at))
            stamps = [resets[slot] for slot in empty]
            until = max(stamps) if all(stamp and stamp > now for stamp in stamps) else None
            back = f"{reset_distance(until, now)}后恢复" if until else "恢复时间未知"
            if deadline and until == deadline:
                back = (f"可用重置卡恢复（{reset_distance(until, now)}内有效）" if reset_watch.by_card(provider)
                        else f"预告在 {reset_distance(until, now)}内重置")
            if state in ("near", "near_working"):
                values = (snapshot.remaining_percent, snapshot.secondary_remaining_percent)
                tones = window_tones(snapshot, now, getattr(self, "history", None))
                low_slots = [i for i in empty if tones.get(window_series(provider, minutes[i], bool(i))) == "low"]
                shown = low_slots or empty
                low = "、".join(f"{window_label(minutes[i]) or '当前'}剩余 {percent_number(values[i], 1)}%" for i in shown)
                stamps = [resets[i] for i in shown]
                until = max(stamps) if all(stamp and stamp > now for stamp in stamps) else None
                reset = f"{reset_distance(until, now)}后重置" if until else "重置时间未知"
                if deadline and until == deadline:
                    reset = (f"重置卡 {reset_distance(until, now)}内有效" if reset_watch.by_card(provider)
                             else f"预告在 {reset_distance(until, now)}内重置")
                return f"{low}，{'低额度' if low_slots else '接近用尽'}，{reset}", "warn"
            if state == "paid":
                using = "可用积分继续"
                return f"{names}额度已用完，{using}；{back}", "warn"
            if state == "inferred":
                return f"{names}额度已用完，仍有输出，可能使用额外额度；{back}", "warn"
            if state == "working":
                return f"{names}额度已用完，仍在工作；{back}", "warn"
            spare = f"；可用免费重置 {snapshot.reset_credits} 次" if snapshot.reset_credits else ""
            return f"{names}额度已用完，{back}{spare}", "danger"
        now = time.time()
        items = self.window_outlooks(provider, now)
        if not items:
            return "", "unknown"
        if provider == "codex" and self.codex_quota_mode():
            items = [item for item in items if item[0] == "每周"] or items
        return forecast_module.outlook(items, now, deadline=reset_watch.planning_deadline(self, provider, now),
                                       card=reset_watch.by_card(provider))

    POOL_FORECAST_FLOOR = 10.0   # % left: below this a pool's own run-out time is not announced

    def pool_forecast(self, provider: str, now: float | None = None) -> tuple[str, str]:
        """Independent model pools (Gemini): name only the pools on course to
        run out before their reset; otherwise one plain "enough" line."""
        if self.history is None:
            return "", "unknown"
        now = now or time.time()
        running_out = []
        snapshot = self.snapshots[provider]
        complete = any(pool.get("windows") for pool in snapshot.pools or [])
        windows = detail_windows(snapshot, now) if complete else panel_windows(snapshot, now, self.history)
        tones = window_tones(snapshot, now, getattr(self, "history", None))
        for label, remaining, resets_at, _minutes, names in windows:
            if tones.get(names[0]) == "muted":
                continue
            if tones.get(names[0]) == "low":
                running_out.append((now, label, "warn", f"低额度，剩余 {percent_number(remaining, 1)}%"))
                continue
            if (complete or quota_depleted(remaining)) and remaining is not None and remaining < self.POOL_FORECAST_FLOOR:
                running_out.append((now, label, "danger" if quota_depleted(remaining) else "warn",
                                    "已用完" if quota_depleted(remaining) else "接近用尽"))
                continue
            if remaining is None or remaining < self.POOL_FORECAST_FLOOR:
                continue
            samples = max((forecast_module.current_window(self.history.samples(name), resets_at) for name in names), key=len, default=[])
            outlook = forecast_module.forecast(samples, now, remaining, resets_at, _minutes)
            if outlook.exhausts_at is not None and outlook.before_reset is not False and outlook.tone in ("warn", "danger"):
                running_out.append((outlook.exhausts_at, label, outlook.tone, f"预计 {duration_text(outlook.exhausts_at - now)}后用完"))
        if not running_out:
            return ("", "unknown") if complete else ("额度够用", "ok")
        running_out.sort()
        text = "；".join(f"{label} {note}" for _, label, _, note in running_out)
        return text, "danger" if any(tone == "danger" for _, _, tone, _ in running_out) else "warn"

    def forecast_line(self, provider: str) -> str:
        text, _ = self.headline_forecast(provider)
        return f"预测：{text}" if text else ""


    def hover_text(self, provider: str) -> str:
        snapshot = self.snapshots[provider]
        data = self.performance["providers"][provider]
        lines = [data["label"], quota_line(snapshot, getattr(self, 'history', None))]
        if provider == "mimo":
            view = mimo_tracker().view()
            lines.append(f"已用 {mimo_usage.credits_text(view.used)} / 共 {mimo_usage.credits_text(view.total)}"
                         f" · 剩余 {mimo_usage.credits_text(view.remaining)}")
            if view.error:
                lines.append(view.error)
        if self.forecast_line(provider):
            lines.append(self.forecast_line(provider))
        lines += (["", self.performance_line(provider), self.output_rate_line(provider)] if provider != "gemini" else [])
        lines += [f"活动会话：{data['active_sessions']}", "",
            self.menu_reset(provider), self.menu_countdown(provider), self.menu_updated(provider)]
        if snapshot.error:
            lines.extend(("", "读取状态：" + snapshot.error))
        return "\n".join(lines)

    def mimo_forecast(self) -> tuple[str, str]:
        view = mimo_tracker().view()
        if view.remaining is None:
            return "", "unknown"
        if not view.pace_daily:
            return "正在积累用量记录，稍后给出节奏预测", "unknown"
        if view.period_end and view.exhausts_at and view.exhausts_at < view.period_end:
            early = (view.period_end - view.exhausts_at) / 86400
            when = datetime.fromtimestamp(view.exhausts_at).strftime("%Y-%m-%d")
            return f"按近期速度约 {when} 用完，比到期早 {early:.0f} 天", "danger" if early > 30 else "warn"
        if view.period_end:
            left = view.remaining - view.pace_daily * max(0.0, (view.period_end - time.time()) / 86400)
            share = max(0.0, 100.0 * left / view.total) if view.total else 0.0
            return f"按近期速度可用到到期，预计剩余 {share:.0f}%", "ok"
        return f"日均消耗 {mimo_usage.credits_text(view.pace_daily)}", "ok"

    # ----- agent panel (hover thread) ---------------------------------------------

    def panel(self, provider: str) -> agent_panel.PanelModel | None:
        """The hover panel: quota header, task bubbles, forecast and settings.
        None for a source without a quota to show (Claude without a
        subscription), which keeps the native tooltip instead."""
        now = time.time()
        snapshot = self.snapshots.get(provider)
        if not has_panel(provider, snapshot):
            return None
        work = getattr(getattr(self, "tps_monitor", None), "recent_work", None) or []
        agents = agent_tasks.with_waiting([agent for agent in self.agents if not agent.get("schedule")], work)
        clusters = self.agent_groups.compose(agents)
        working = sum(1 for agent in agents if agent["live"] and agent["provider"] == provider)
        self.clusters = {cluster.key: cluster for cluster in clusters}
        bubbles = []
        for cluster in clusters:
            summary, busy = self.summarizer.lookup(cluster)
            title, doing, detail = agent_tasks.describe(cluster, summary)
            kinds = [m["provider"] for m in cluster.members]
            # Fixed colour per group: following whichever member is live made it flicker.
            lead = provider if provider in kinds else kinds[0]
            members = tuple((provider_letter(m["provider"]), m["live"]) for m in cluster.members) if len(cluster.members) > 1 else ()
            waiting = agent_tasks.waiting_of(cluster)
            if waiting:
                # A session waiting for the user: its state and how long, and on
                # hover what it asks (the agent's own words) instead of the action.
                first = min((m for m in cluster.members if m.get("waiting")), key=agent_tasks.wait_rank)
                minutes = first.get("wait_minutes")
                doing = agent_tasks.WAIT_TEXT[waiting] + ("" if minutes is None else " · 刚刚" if minutes < 1 else f" · {minutes}分")
                detail = first.get("wait_detail") or detail
            bubbles.append(agent_panel.BubbleModel(cluster.key, agent_tasks.shorten(title, 16), doing, provider_letter(lead),
                                                   cluster.live, detail, members, busy, provider in kinds,
                                                   tuple(m["key"] for m in cluster.members), waiting))
        # Same order for every icon so the panel keeps its size and layout when switching.
        # Window columns are titled by the time left until their reset; the
        # window name stays as a fallback when no reset is scheduled. Model
        # pools follow suit and name the model under the bar; the source's own
        # pool has its name in the panel's title and gives the period there.
        windows = panel_windows(snapshot, now, getattr(self, "history", None), periods=self.pool_periods)
        deadline = reset_watch.planning_deadline(self, provider, now)
        if deadline:
            windows = [(name, left, planned_reset(reset, deadline), minutes, keys)
                       for name, left, reset, minutes, keys in windows]
        pools = (snapshot.pools or ()) if snapshot is not None and provider != "mimo" else ()
        pooled = bool(pools)
        in_use = self.pool_keys(self.live_models(provider)) if pooled and self.source_working(provider) else set()
        owners = {pool_series(provider, pool, window): slot for slot, pool in enumerate(pools)
                  for window in pool.get("windows") or (pool,)}
        slots = tuple(owners.get(row[4][0], index) for index, row in enumerate(windows)) if pooled else ()
        titles, captions = [row[0] for row in windows], [row[0] for row in windows]
        for index, slot in enumerate(slots if self.pool_periods else ()):
            period = window_label(windows[index][3]).replace("每周", "7 天")
            if period and pools[slot].get("windows"):
                titles[index] = period
                captions[index] = (period if pools[slot].get("key") == provider
                                   else pools[slot].get("label") or pools[slot].get("key") or "额度")
        quota, tones = [], []
        for index, (_, remaining, reset, _, _) in enumerate(windows):
            title = reset_distance(reset, now) or titles[index]
            quota.append((title, remaining, captions[index] if pooled and captions[index] != title else ""))
            if pooled:
                tones.append("active" if pools[slots[index]].get("key") in in_use else "")
        state, empty = self.exhausted_state(provider)
        credits = credit_meter = None
        if provider == "codex" and snapshot and getattr(self, "credit_watch", None):
            credits = self.credit_watch.view(snapshot, now)
            if credits.peak and credits.balance != float("inf"):
                credit_meter = agent_panel.CreditMeter(credits.balance, credits.fraction, credits.meter_note, credits.urgent)
        figures: list = [None] * len(quota)
        if state:
            balance = snapshot.credits_balance
            tones = [""] * len(quota)
            positions = {row[4][0]: i for i, row in enumerate(windows)}
            for original in empty:
                key = window_series(provider, snapshot.window_minutes, bool(original))
                slot = positions.get(key)
                if slot is not None:
                    if state == "paid" and credit_meter:
                        # Keep the plan at zero. Credits have their own scale and expiry.
                        quota[slot] = quota[slot][:2] + ("已用完",)
                        tones[slot] = "blocked"
                        continue
                    note = ("积分余额" if state == "paid" else "可能额外额度" if state == "inferred"
                            else "接近用尽" if state in ("near", "near_working") else "已用完")
                    if state == "paid" and balance is not None:
                        # The credits left replace the "0 %" figure itself.
                        figures[slot] = ("∞", "") if balance == float("inf") else agent_panel.compact_usage(balance)
                    quota[slot] = quota[slot][:2] + (note,)
                    tones[slot] = ("paid" if state in ("paid", "inferred") else
                                   "warning" if state in ("near", "near_working") else "blocked")
        if deadline:
            tones = ["scheduled" if tone in ("", "warning") else tone for tone in (tones or [""] * len(windows))]
        display = window_tones(snapshot, now, getattr(self, "history", None))
        if display:
            if not tones:
                tones = [""] * len(windows)
            for i, (_, _, _, _, keys) in enumerate(windows):
                effect = display.get(keys[0])
                if not effect or tones[i] == "paid" or (credit_meter and tones[i] == "blocked"):
                    continue
                tones[i] = effect
                caption = "受周额度限制" if effect == "muted" else "低额度"
                quota[i] = quota[i][:2] + (captions[i] if pooled else caption,)
        data = self.performance["providers"].get(provider, {})
        if snapshot is not None and (snapshot.stale or snapshot.held):
            status, tone = "待核对" if snapshot.held else "旧数据", "stale"
        elif state == "paid":
            status, tone = ("可用积分", "paid")
        elif state == "inferred":
            status, tone = "可能使用额外额度", "paid"
        elif state == "working":
            status, tone = "额度模式工作", "live"
        elif "low" in tones and state != "blocked":
            busy = working or self.source_working(provider)
            label = "部分低额度" if pooled and any(t != "low" for t in tones) else "低额度"
            status, tone = ("在工作 · " if busy else "") + label, "low"
        elif state == "near":
            status, tone = "接近用尽", "blocked"
        elif state == "blocked":
            status, tone = "等待重置", "blocked"
        elif working or self.source_working(provider):
            count = max(1, working, int(data.get("active_sessions") or 0))
            status, tone = f"{count} 个在工作", "live"
        elif snapshot is not None and snapshot.stale:
            status, tone = "旧数据", "stale"
        elif snapshot is not None and snapshot.error and snapshot.display_remaining is None:
            status, tone = "读取失败", "error"
        else:
            status, tone = "空闲", "idle"
        plan = reset_plan(snapshot, windows, deadline, now, self.history, state)
        # A promise can arrive before its deadline is known. Only a window
        # actually brought forward to that deadline gets a gold countdown.
        announced = reset_watch.automatic_announcement(self, provider, now)
        reset_slots = tuple(i for i, window in enumerate(windows)
                            if announced and deadline and window[2] == deadline)
        # On Windows the top strip belongs to AA. Codex owns the deadline.
        banner, alert, codex = "", "", self.snapshots.get("codex")
        if not self.compact_resets and (plan is None or provider != "codex") and reset_watch.ENABLED and codex is not None:
            outlook = getattr(self, "reset_outlook", None)
            banner = reset_watch.panel_line(outlook, now)
            alert = reset_watch.badge(outlook, now)
        # Highlight the active model only if it wins its maker's slot.
        running = [data["display_model"]] if data.get("display_tps") is not None and data.get("display_model") else []
        intel, intel_note = self.panel_intel(now, running)
        forecast, forecast_tone = self.headline_forecast(provider)
        hint_data = agent_hints.context(work)
        advisor = getattr(self, "hint_advisor", None)
        rows = advisor.lookup(hint_data) if advisor is not None else agent_hints.local_hint(hint_data)
        # Quota about to reset unused comes before MiMo's idea, after a stuck session.
        # The Mac Codex reset panel already shows the balance and time.
        # Keep actionable notices (including a Claude card) without usage suggestions.
        duration_panel = provider == "codex" and plan and not self.compact_resets
        quota_hints = [] if duration_panel else list(self.spare_hints(now))
        notes = {"codex": self.codex_reset_hint(now) if self.compact_resets and reset_watch.ENABLED else "",
                 "claude": self.claude_card_hint(now)}
        if any(notes.values()):
            quota_hints = ([("spare", key, note) for key, note in notes.items() if note]
                           + [row for row in quota_hints if not notes.get(row[1])])[:2]
        if credits and credits.reminder:
            quota_hints.insert(0, ("spare", provider, credits.reminder))
        rows = [row for row in rows if row[0] == "stuck"] + quota_hints + [row for row in rows if row[0] != "stuck"]
        hints = tuple((kind, provider_letter(source) if source else "M", text) for kind, source, text in rows)
        today_used = plan_tokens = None
        if provider == "mimo":
            today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            today_used = (snapshot.today_used if snapshot and snapshot.today_date == today
                          else mimo_tracker().view(now).today_used)
            # A reading synced from another device may have none (an older
            # build) or fewer (it was started later in the day).
            plan_tokens = max((count for count in (mimo_tracker().tokens_today(now),
                                                   snapshot.today_count if snapshot and snapshot.today_date == today else None)
                               if count is not None), default=None)
        column_iq = aa_iq.grok_column(getattr(self, "aa_state", None), now) if provider == "grok" else ()
        return agent_panel.PanelModel(provider, PROVIDERS.get(provider, provider_letter(provider)), data.get("label", provider),
                                      status, tuple(quota), None if provider == "gemini" else data.get("display_tps") or 0.0, tuple(bubbles[:agent_panel.MAX_BUBBLES]),
                                      tone, banner, forecast, forecast_tone, today_used,
                                      self.burn_chart(provider, now), alert, intel, intel_note,
                                      quota_tones=tuple(tones), quota_figures=tuple(figures), column_iq=column_iq,
                                      hints=hints, credit_meter=credit_meter,
                                      local_tps=self.local_tps(provider, data),
                                      tps_note=first_output_text(data.get("first_output_seconds")),
                                      today_tokens=data.get("today_tokens"), today_cost=data.get("today_cost"),
                                      quota_names=tuple(window[0] for window in windows),
                                      quota_resets=tuple(window[2] for window in windows),
                                      quota_minutes=tuple(window[3] for window in windows),
                                      plan_tokens=plan_tokens, quota_plan=plan,
                                      quota_slots=slots, reset_announced=announced is not None,
                                      announced_slots=reset_slots,
                                      quota_tags=tuple(reset_watch.deadline_tag(provider, window[2], deadline)
                                                       for window in windows))

    def open_session(self, key: str) -> None:
        """A click on a bubble: open its session where the user can answer
        (the most pressing member of a group): its herdr pane, its thread in
        the Codex app, its session in the Claude desktop app. Sources with no
        such link open as their icon does; a CLI agent outside herdr can only
        bring herdr forward, never start a new agent."""
        cluster = self.clusters.get(key)
        if cluster is None or not cluster.members:
            return
        member = min(cluster.members, key=agent_tasks.wait_rank)
        provider = str(member.get("provider") or "")
        way = session_links.open_session(member)
        log.info("bubble opened %s session via %s", provider, way or "its launcher")
        if way is not None or sys.platform not in ("win32", "darwin"):
            return
        first = next(iter(launchers.ways(provider)), None) if provider in PROVIDERS else None
        if provider in launchers.HERDR_AGENTS or first is None or first.kind in ("herdr", "cli"):
            herdr_source.raise_client()
        elif sys.platform == "darwin":
            launchers.open_mac(first)          # its desktop app or page, as its menu bar icon does
        else:
            self.open_provider(provider)

    def merge(self, first: str, second: str) -> str | None:
        a, b = self.clusters.get(first), self.clusters.get(second)
        if a is None or b is None or a.key == b.key:
            return None
        merged = self.agent_groups.merge(a, b)
        log.info("agent group merged: %s members=%s", merged, len(a.members) + len(b.members))
        return merged

    def split(self, key: str) -> list[str] | None:
        cluster = self.clusters.get(key)
        if cluster is None or len(cluster.members) < 2:
            return None
        members = self.agent_groups.split(cluster)
        log.info("agent group split: %s members=%s", key, len(members))
        return members

    @staticmethod
    def local_tps(provider: str, data: dict) -> float | None:
        """This device's own TPS for the panel's "本机" line: shown only with
        sync on (otherwise the panel's figure already is this device's)."""
        if provider == "gemini" or "local_tps" not in data:
            return None
        return float(data.get("local_tps") or 0.0)

    def tooltip(self, provider: str) -> str:
        snapshot = self.snapshots[provider]
        performance = self.performance["providers"][provider]
        value = performance.get("generation_tps")
        generation = "暂无完整计数" if value is None else f"{value:.1f}"
        hint = ""
        if provider == "codex":
            now = time.time()
            outlook = getattr(self, "reset_outlook", None)
            if reset_watch.ENABLED and reset_watch.badge(outlook, now) and not reset_watch.planning_deadline(self, provider, now):
                hint = f"{reset_watch.badge(outlook, now)} · {reset_watch.panel_line(outlook, now)}\n"
            elif not self.compact_resets and self.reset_level(now) == "high":
                hint = f"可能即将全局重置（24h {outlook.prob_24}%）\n"
        if provider == "gemini":
            return f"{quota_line(snapshot, getattr(self, 'history', None))}\n{self.menu_reset(provider)}"[:127]
        mine = f" · 本机 {performance.get('local_tps') or 0:.0f}" if performance.get("devices") else ""
        return f"{hint}{quota_line(snapshot, getattr(self, 'history', None))}\n最近TPS {generation}{mine} · 60秒 {performance['output_tps_60']:.1f} tok/s\n{self.menu_reset(provider)}"[:127]

    def build_menu(self, provider: str) -> pystray.Menu:
        def summary(_item):
            snapshot = self.snapshots[provider]
            return menu_summary(snapshot, time.time(), self.history).replace("&", "&&")

        return pystray.Menu(
            pystray.MenuItem(summary, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("额度详情…", lambda: self.open_details(provider)),
            pystray.MenuItem("立即刷新", lambda: self.request_source_refresh(provider)),
            pystray.MenuItem("打开来源", lambda: self.open_provider(provider), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("设置…", lambda: self.open_settings_page("overview")),
            pystray.MenuItem("退出环流", self.exit_app),
        )

    def menu_quota(self, provider: str) -> str:
        return quota_line(self.snapshots[provider], getattr(self, "history", None))

    def _menu_time(self, provider: str) -> tuple[float | None, bool]:
        snapshot = self.snapshots[provider]
        now = time.time()
        secondary = 0 in locked_slots(snapshot, now) or window_tones(snapshot, now, getattr(self, "history", None)).get(provider) == "muted"
        regular = snapshot.secondary_resets_at if secondary else snapshot.resets_at
        due = planned_reset(regular, reset_watch.planning_deadline(self, provider, now))
        return due, due != regular

    def menu_reset(self, provider: str) -> str:
        due, announced = self._menu_time(provider)
        if announced:
            return f"{'重置卡有效期' if reset_watch.by_card(provider) else '预告重置'}：{reset_text(due)} 前"
        if not due and window_idle(self.snapshots[provider]):
            return "重置时间：窗口未开始（下次使用时开始计时）"
        return f"重置时间：{reset_text(due)}"

    def menu_countdown(self, provider: str) -> str:
        due, announced = self._menu_time(provider)
        if announced:
            return f"{'距重置卡到期' if reset_watch.by_card(provider) else '距预告时间'}：{reset_countdown(due)}"
        return f"距离重置：{'未开始' if not due and window_idle(self.snapshots[provider]) else reset_countdown(due)}"

    def menu_updated(self, provider: str) -> str:
        updated = self.snapshots[provider].updated_at
        if not updated:
            return "更新时间：未知"
        return "更新时间：" + datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M:%S")

    def detail_sections(self, provider: str) -> list[tuple[str, list[str]]]:
        """The quota details as (group title, "标题：内容" lines): one tile
        each on the settings window's detail page."""
        snapshot = self.snapshots[provider]
        quota = [quota_line(snapshot, getattr(self, 'history', None))] + (pool_lines(snapshot) if snapshot.pools and len(snapshot.pools) > 1 else [])
        for label, item in self.forecasts(provider):
            quota.append(f"预测{f'（{label}）' if label else ''}：{item.text}")
        sections = [("额度", quota)]
        if provider != "gemini":
            sections.append(("速度", [*self.performance_line(provider).split("\n"), self.output_rate_line(provider)]))
        resets = [self.menu_reset(provider), self.menu_countdown(provider)]
        if (snapshot.secondary_resets_at and 0 not in locked_slots(snapshot)
                and window_tones(snapshot, time.time(), getattr(self, "history", None)).get(provider) != "muted"):
            due = planned_reset(snapshot.secondary_resets_at, reset_watch.planning_deadline(self, provider, time.time()))
            kind = ("重置" if due == snapshot.secondary_resets_at else "重置卡到期" if reset_watch.by_card(provider)
                    else "预告重置")
            resets.append(f"{window_label(snapshot.secondary_window_minutes)}{kind}：{reset_text(due)}")
        if ((provider == "claude" or provider == "codex" and getattr(self, "reset_outlook", None))
                and (notice := self.reset_detail(time.time(), provider))):
            resets.append(notice)
        sections.append(("重置", resets))
        usage = getattr(self, "usage", None)
        if usage is not None:
            name = window_series(provider, snapshot.window_minutes)
            samples = self.history.samples(name) if self.history is not None and not snapshot.pools else []
            window = window_label(snapshot.window_minutes) if snapshot.window_minutes else ""
            weekly, remaining, resets_at = self.weekly_windows().get(provider, ((), None, None))
            if planned_reset(resets_at, reset_watch.planning_deadline(self, provider, time.time())) != resets_at:
                weekly, remaining, resets_at = (), None, None  # do not advise extra spending based on a promise
            ledger = getattr(self, "weekly", None)
            weeks = ledger.recent(weekly_series_name(snapshot) or "") if ledger is not None else []
            live = ((getattr(self, "performance", None) or {}).get("providers") or {}).get(provider) or {}
            sections.append(("用量", usage_insights(usage, provider, time.time(), samples, f"{window}额度" if window else "",
                                                   weekly, (remaining, resets_at), weeks,
                                                   (live.get("today_tokens") or 0, live.get("today_cost") or 0.0))))

        reads = [self.menu_updated(provider)]
        if self.scheduler:
            reads.append("刷新计划：" + self.scheduler.describe(provider, time.time()))
        if snapshot.error:
            reads.append("读取状态：" + snapshot.error)
        sections.append(("读取", reads))
        return sections


    def open_details(self, provider: str) -> None:
        self.open_settings_page(f"detail:{provider}")

    def preference(self, name: str, default=None):
        return load_preferences().get(name, default)

    def performance_line(self, provider: str) -> str:
        data = self.performance["providers"][provider]
        value = data.get("generation_tps")
        if value is None:
            return "TPS：等待完整流式计数" if provider == "codex" else "TPS：客户端未提供原生数值"
        basis = "、".join(data.get("basis") or [])
        sample = datetime.fromtimestamp(data["last_sample_at"]).strftime("%H:%M:%S") if data.get("last_sample_at") else "未知"
        delay = data.get("first_output_seconds")
        wait = "" if delay is None else f"首字延迟：{delay:.1f} 秒（近期中位数，不计入 TPS）\n"
        return f"最近生成 TPS：{value:.1f} tok/s（{sample}）\n{wait}来源：{basis}"

    def output_rate_line(self, provider: str) -> str:
        data = self.performance["providers"][provider]
        return f"最近60秒输出速率：{data['output_tps_60']:.1f} tok/s（{data['output_tokens_60']} 输出tokens）"

    def open_all_performance(self, _icon=None, _item=None) -> None:
        if "local_total_output_tps_60" in self.performance:
            sections = [f"全部设备 · 最近60秒：{self.performance['total_output_tps_60']:.1f} tok/s",
                        f"本机 · 最近60秒：{self.performance['local_total_output_tps_60']:.1f} tok/s", ""]
        else:
            sections = [f"本机合计 · 最近60秒：{self.performance['total_output_tps_60']:.1f} tok/s", ""]
        for provider, data in self.performance["providers"].items():
            if provider == "gemini":
                continue
            sections.extend((data["label"], self.performance_line(provider), self.output_rate_line(provider), ""))
        sections.append("检测到的软件：")
        sections.extend(f"{item['name']}：{item['status']}" for item in self.performance.get("software", []))
        sections.extend(("", self.performance["measurement_note"]))
        threading.Thread(target=ctypes.windll.user32.MessageBoxW, args=(None, "\n".join(sections), "本机 AI · TPS", 0), daemon=True).start()

    # ----- icon updates ----------------------------------------------------------


    # ----- refreshing ------------------------------------------------------------

    def accept_snapshot(self, provider: str, snapshot, source: str = "") -> bool:
        """The one door into self.snapshots. The quota threads, the 1 s local
        sync (status line, Codex session records, the MiMo ledger) and the
        MiMo login all land here, under one lock, and a reading older than
        the one shown (by updated_at) is dropped rather than put over it. A
        failed read can update freshness but cannot roll the values back."""
        lock = self.__dict__.setdefault("snapshot_lock", threading.RLock())
        with lock:
            current = self.snapshots.get(provider)
            switched = quota_sources.switched(snapshot, current)
            if switched and source in ("session record", "status line"):
                return False
            if (current is not None and snapshot.error and not snapshot.held
                    and current.updated_at and (snapshot.updated_at or 0) < current.updated_at
                    and not switched):
                # Preserve values, account and reset times. This failure only changes freshness.
                self.snapshots[provider] = dataclasses.replace(current, stale=True, error=snapshot.error, held=False)
                return False
            # A first launch has a placeholder stamped at startup, not a
            # reading that can supersede Claude Code's actual sample.
            if (current is not None and (not snapshot.error or snapshot.held)
                    and not (provider == "claude" and current.used_percent is None and current.error)
                    and (snapshot.updated_at or 0) < (current.updated_at or 0)):
                log.debug("%s reading from %s (%.0f) is older than the one shown (%.0f); dropped",
                          provider, source, snapshot.updated_at or 0, current.updated_at or 0)
                return False
            if (provider == "codex" and current is not None
                    and (source == "session record" or source.startswith("sync:"))
                    and not quota_sources.reconcile_codex_record(snapshot, current)):
                return False
            # Keep account changes, accepted readings and their history in the same
            # order for direct refreshes, session updates and device sync alike.
            if switched:
                if provider == "codex":
                    self.codex_restored = None
                self.account_changed(provider, current, snapshot)
            elif provider == "gemini" and current and not snapshot.error and self.history is not None:
                def scope(item):
                    return {(p.get("key") or p.get("label"), w.get("window_minutes"))
                            for p in item.pools or [] for w in p.get("windows") or (p,)}
                if scope(current) != scope(snapshot):
                    # Only the aggregate changes meaning. Pool keys include the
                    # model and period and remain valid across reordering/removal.
                    self.history.clear(provider, aggregate_only=True)
            if (provider == "claude" and current is not None and not switched
                    and snapshot.reset_card_until is None and current.reset_card_until is not None):
                # Most readings say nothing about the card; it ends by its date or once it is spent.
                snapshot = dataclasses.replace(snapshot, reset_card_until=current.reset_card_until)
            self.snapshots[provider] = snapshot
            if (self.history is not None and source != "ledger"
                    and self.history.record(snapshot)):
                self.history.save()
        return True

    def refresh_providers(self, providers, *, generation=None) -> None:
        providers = list(providers)
        if not providers:
            return
        # Read outside the lock: a slow source (a Grok CLI session) must not
        # hold up the others. Only merging the results is serialised.
        started = time.monotonic()
        previous = dict(self.snapshots)
        force = "claude" in providers and (self.scheduler is None or self.scheduler.forced_read("claude"))
        results = collect(providers, previous, force_claude=True) if force else collect(providers, previous)
        duration = time.monotonic() - started
        with self.refresh_lock:
            now = time.time()
            for provider, snapshot in results.items():
                lock = self.__dict__.setdefault("snapshot_lock", threading.RLock())
                with lock:
                    old = self.snapshots.get(provider)
                    # Another thread may have switched accounts since collect began.
                    if (quota_sources.switched(old, previous.get(provider))
                            and (not snapshot.account or snapshot.account != old.account)):
                        continue
                    if not self.accept_snapshot(provider, snapshot, "refresh"):
                        continue
                if not quota_sources.switched(snapshot, old):
                    self.announce_resets(provider, old, snapshot, now)
            if self.scheduler is not None:
                for provider in providers:
                    snapshot = self.snapshots.get(provider)
                    if provider not in results or snapshot is None:
                        snapshot = placeholder(provider, "未返回刷新结果")
                    if generation is None:
                        self.scheduler.completed(provider, snapshot, now, duration)
                    else:
                        self.scheduler.completed(provider, snapshot, now, duration, generation=generation)
            for provider, snapshot in results.items():
                log.info("quota %s: left=%s second=%s reset=%s/%s stale=%s error=%s (%.1fs)", provider,
                         snapshot.remaining_percent, snapshot.secondary_remaining_percent, snapshot.resets_at,
                         snapshot.secondary_resets_at, snapshot.stale, snapshot.error, duration)
            self.update_ui()

    def refresh(self) -> None:
        """Synchronous refresh of every provider (used by checks and tests)."""
        self.refresh_providers(PROVIDERS)

    def refresh_account(self, provider: str) -> None:
        """Settings: read a source again (its account may have changed)."""
        if self.scheduler is not None:
            self.scheduler.request([provider], time.time(), "账号")
            self.wake.set()

    def request_source_refresh(self, provider: str) -> bool:
        if provider not in self.snapshots:
            return False
        if self.scheduler is None:
            threading.Thread(target=self.refresh_providers, args=([provider],), daemon=True).start()
        else:
            self.scheduler.request([provider], time.time())
            self.wake.set()
        return True

    def request_refresh(self, _icon=None, _item=None) -> None:
        if self.scheduler is None:
            threading.Thread(target=self.refresh, daemon=True).start()
            return
        self.scheduler.request(None, time.time())
        self.wake.set()

    def refresh_loop(self) -> None:
        """Each due source is read on its own thread, so a hovered Codex is
        not kept waiting behind a Grok CLI session."""
        while not self.stop_event.is_set():
            try:
                for provider in self.scheduler.take_due(time.time()):
                    threading.Thread(target=self.refresh_one, args=(provider,), name=f"quota-{provider}", daemon=True).start()
            except Exception:
                log.exception("quota refresh scheduling failed")
            self.wake.wait(self.scheduler.next_wake(time.time()))
            self.wake.clear()

    def refresh_one(self, provider: str) -> None:
        generation = self.scheduler.claim(provider)
        if generation is None:
            return
        try:
            self.refresh_providers([provider], generation=generation)
        except Exception:
            log.exception("quota refresh of %s failed", provider)
            # A late presentation error cannot finish a newer read of this provider.
            self.scheduler.completed(provider, placeholder(provider, "刷新异常"), time.time(), generation=generation)
        finally:
            self.wake.set()                          # its next due time may be the earliest now


    def looked_at(self) -> bool:
        """A source's panel or menu is open."""
        return any(getattr(icon, "details_visible", False) or getattr(icon, "hover_open", False)
                   or getattr(icon, "menu_open", False) is True for icon in (getattr(self, "icons", None) or {}).values())

    def saving(self, now: float) -> bool:
        """The battery saver's quiet state: on battery, no source working,
        no output for QUIET_AFTER seconds, no panel or menu open."""
        power = getattr(self, "power", None)
        if power is None or not power.battery(now) or self.looked_at():
            return False
        if any(self.source_working(provider) for provider in PROVIDERS):
            return False
        return now - getattr(self.tps_monitor, "last_output_at", 0.0) >= QUIET_AFTER

    def claude_status_stamp(self) -> tuple:
        """The Claude status-line receiver's file, which changes while Claude Code runs."""
        import claude_status
        try:
            info = (claude_status.data_dir() / claude_status.ROLLING_NAME).stat()
            return info.st_mtime_ns, info.st_size
        except OSError:
            return ()

    def scan_due(self, now: float, saving: bool) -> bool:
        """Poll active sources each second. Quiet records only need a cheap change check."""
        elapsed = now - getattr(self, "scanned_at", 0.0)
        if elapsed < 0 or elapsed >= (QUIET_SCAN if saving else IDLE_SCAN):
            return True
        if not saving and (self.looked_at() or now - getattr(self.tps_monitor, "last_output_at", 0.0) < QUIET_AFTER
                           or any(self.source_working(p) for p in PROVIDERS)):
            return True
        if "claude" in PROVIDERS and self.claude_status_stamp() != getattr(self, "claude_status_seen", ()):
            return True
        return self.tps_monitor.stirred(now)

    def refresh_hint(self) -> None:
        """Keep MiMo's hint ready in the background: every scan hands the
        advisor the current sessions, and it asks MiMo when they changed (or
        every REFRESH_SECONDS while one works). Hovering then shows the line
        at once instead of starting a request that takes 10 to 40 seconds.
        tps_loop calls it on mains power only: on battery the hint is asked
        for only while a panel is open."""
        advisor = getattr(self, "hint_advisor", None)
        if advisor is None:
            return
        try:
            advisor.lookup(agent_hints.context(getattr(self.tps_monitor, "recent_work", None) or []))
        except Exception:
            log.debug("background hint refresh failed", exc_info=True)

    def tps_loop(self) -> None:
        last_wall = time.time()
        failures = 0
        drawn: dict[str, tuple] = {}
        while not self.stop_event.wait(1):
            now = time.time()
            try:
                if now - last_wall > 120:
                    # Sleep/hibernate: quotas may have reset meanwhile.
                    self.scheduler.clock_jump(now)
                    self.wake.set()
                last_wall = now
                power = getattr(self, "power", None)
                battery = power is not None and power.battery(now)
                if power is not None and self.scheduler.set_battery(battery, now):
                    self.wake.set()
                saving = self.saving(now)
                scan = self.scan_due(now, saving)
                if scan:
                    if "claude" in PROVIDERS:
                        self.claude_status_seen = self.claude_status_stamp()
                    local = self.tps_monitor.poll(now)
                    self.performance = self.with_other_devices(local, now)   # before local_performance: it compares the two
                    self.local_performance = local
                    self.agents = self.tps_monitor.agents(now)
                    if not battery:
                        self.refresh_hint()      # on battery only an open panel asks MiMo
                    self.save_performance_if_changed(local, now)
                    self.scanned_at = now
                elif getattr(self, "live", None) is not None:
                    # Other devices' live TPS moves without a local scan.
                    self.performance = self.with_other_devices(getattr(self, "local_performance", None) or self.performance, now)
                self.feed_scheduler(self.performance, now)      # every second: a click reads at once
                if scan:
                    if "mimo" in PROVIDERS:
                        self.update_mimo_locally(now)
                    if "codex" in PROVIDERS:
                        self.update_codex_locally(now)
                    if "claude" in PROVIDERS:
                        self.update_claude_locally(now)
                self.follow_accounts(now)
                if now - getattr(self, "weeks_noted_at", 0.0) >= 60:
                    self.weeks_noted_at = now
                    if self.history is not None:
                        self.history.save()         # the samples of the last minute, if any
                    self.note_weeks()
                    self.check_credits(now)
                    if now - self.__dict__.setdefault("cleaned_at", now) >= TEMPORARY_MIN_AGE:
                        self.cleaned_at = now       # the start-up cleaning, for a tray left running for days
                        clean_stale_temporaries()
                if now - getattr(self, "registered_at", 0.0) >= 30:
                    self.registered_at = now
                    self.ensure_icons_registered()
                self.maybe_reorder(now)
                for provider, letter in PROVIDERS.items():
                    if not self.icons[provider].visible:
                        continue
                    if saving:
                        # Redraw when the figures behind the icon changed, or every QUIET_DRAW s.
                        inputs = (id(self.snapshots.get(provider)), performance_signature(
                            {"providers": {provider: self.performance["providers"].get(provider, {})}}))
                        last = drawn.get(provider)
                        if last is not None and last[0] == inputs and now - last[1] < QUIET_DRAW:
                            continue
                        drawn[provider] = (inputs, now)
                    else:
                        drawn.pop(provider, None)
                    self.update_icon(provider, letter)
                failures = 0
            except Exception:
                # Any unexpected error used to end this thread silently and
                # freeze the TPS display; log (rate-limited) and keep going.
                failures += 1
                if failures in (1, 10) or failures % 300 == 0:
                    log.exception("TPS loop error (%d in a row)", failures)

    # ----- actions ---------------------------------------------------------------

    def open_provider(self, provider: str) -> None:
        """A click on the source's icon: the first of launchers.ways that
        works. Errors are shown in a message box, except for a way marked
        fallback, which hands over to the next one."""
        label = provider_registry.get(provider).label
        for way in launchers.ways(provider):
            try:
                if way.kind == "herdr":
                    self.open_herdr_workspace(provider)
                    return
                if way.kind == "url":
                    os.startfile(str(way.target))  # type: ignore[attr-defined]
                    return
                if way.kind == "aumid":
                    launched = launchers.open_app_windows(way.target)
                    if launched > 32:
                        return
                    if way.fallback:
                        log.warning("%s app did not start (ShellExecute %s); trying the next way", label, launched)
                        continue
                    raise OSError(f"无法启动 {label}（错误 {launched}）")
                target = way.target() if callable(way.target) else way.target
                if target is None or not Path(target).is_file():
                    raise FileNotFoundError(f"未找到 {label} 客户端：{target or '未安装'}")
                command, cwd = launchers.cli_command(provider, Path(target))
                flags = subprocess.CREATE_NEW_CONSOLE if way.kind == "cli" else 0
                subprocess.Popen(command, cwd=str(cwd), creationflags=flags, close_fds=True)
                return
            except OSError as error:
                ctypes.windll.user32.MessageBoxW(None, str(error), f"{label} · 无法打开", 0x10)
                return

    def open_herdr_workspace(self, provider: str) -> None:
        """A new focused Herdr tab running the agent. Starting waits for the
        agent to be ready, so it runs off the tray thread; clicks that arrive
        meanwhile would only start more agents."""
        opening = self.__dict__.setdefault("herdr_opening", set())
        if provider in opening:
            return
        opening.add(provider)
        # Raise the (often minimised) Herdr window now, while the click
        # still lets the tray take the foreground.
        herdr_source.raise_client()
        threading.Thread(target=self.open_in_herdr, args=(provider,), name="herdr-open", daemon=True).start()

    def open_in_herdr(self, provider: str) -> None:
        label = provider_registry.get(provider).label
        try:
            name = herdr_source.start_agent(provider)
            log.info("opened %s in herdr as %s", provider, name)
        except herdr_source.AgentSlow as slow:
            log.info("opened %s in herdr: %s", provider, slow)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("could not open %s in herdr: %s", provider, error)
            ctypes.windll.user32.MessageBoxW(None, str(error), f"{label} · 无法在 herdr 中打开", 0x10)
        finally:
            self.__dict__.setdefault("herdr_opening", set()).discard(provider)

    def mimo_login(self, _icon=None, _item=None) -> None:
        if getattr(self, "mimo_login_running", False):
            return
        self.mimo_login_running, self.mimo_login_result = True, "已打开登录窗口，请在浏览器中登录小米账号…"

        def run():
            try:
                plan = mimo_usage.login(interactive=True)
                self.mimo_login_result = "登录成功，已读取套餐"
                if "mimo" in PROVIDERS:
                    tracker = mimo_tracker()
                    tracker.refresh(lambda: plan)
                    self.accept_snapshot("mimo", mimo_snapshot(tracker.view()), "login")
                    self.wake.set()
                else:
                    self.mimo_login_result = "登录成功；在“额度来源”中开启小米 MiMo 并保存后显示 M 图标"
            except Exception as error:
                self.mimo_login_result = f"登录未完成：{error}"
                if os.name == "nt":
                    ctypes.windll.user32.MessageBoxW(None, str(error), "Xiaomi MiMo · 登录未完成", 0x30)
                else:
                    log.warning("MiMo login did not finish: %s", error)
            finally:
                self.mimo_login_running = False
        threading.Thread(target=run, name="mimo-login", daemon=True).start()

    def mimo_logout(self, _icon=None, _item=None) -> None:
        mimo_usage.logout()
        self.scheduler.request(["mimo"], time.time(), "退出登录")
        self.wake.set()

    # ----- community forecast of global Codex resets ---------------------------

    def announce_resets(self, provider: str, old: QuotaSnapshot | None, new: QuotaSnapshot | None, now: float) -> None:
        if provider not in RESET_NOTIFY:
            return
        lines = reset_changes(old, new, now, getattr(self, "history", None))
        if not lines:
            return
        outlook = getattr(self, "reset_outlook", None)
        if (self.compact_resets and provider == "codex" and not new.held and not old.stale and not old.error
                and not old.held and old.display_remaining is not None and old.display_remaining <= 0
                and new.display_remaining and new.display_remaining > 0):
            self.codex_restored = (now, new.account)
        if provider == "codex" and outlook and outlook.last_reset_at and 0 <= now - outlook.last_reset_at < 6 * 3600:
            lines.append(f"社区已确认全局重置（{outlook.source}）")
        label = provider_registry.get(provider).label.split("（")[0]
        log.info("quota reset noticed for %s: %s", provider, "; ".join(lines))
        self.notify(provider, f"{label} 额度已重置", "\n".join(lines))

    def reset_level(self, now: float | None = None) -> str:
        outlook = getattr(self, "reset_outlook", None)
        if self.compact_resets and not reset_watch.announced(outlook, time.time() if now is None else now):
            return "unknown"
        return outlook.level(now) if outlook and reset_watch.ENABLED else "unknown"

    def reset_detail(self, now: float, provider: str = "codex") -> str:
        if reset_watch.by_card(provider):
            due = reset_watch.planning_deadline(self, provider, now)
            return f"重置卡未使用 · {datetime.fromtimestamp(due):%m/%d %H:%M} 前有效，需手动使用" if due else ""
        outlook = getattr(self, "reset_outlook", None)
        if not reset_watch.ENABLED or not outlook:
            return ""
        if badge := reset_watch.badge(outlook, now):
            return f"{badge} · {reset_watch.panel_line(outlook, now)}"
        if not self.compact_resets or outlook.level(now) == "unknown":
            return ""
        estimates = [f"{hours} 小时内 {value}%" for hours, value in ((24, outlook.prob_24), (48, outlook.prob_48))
                     if value is not None]
        return "社区估计提前重置的概率：" + " · ".join(estimates)

    def menu_reset_outlook(self) -> str:
        outlook = getattr(self, "reset_outlook", None)
        now = time.time()
        if reset_watch.badge(outlook, now):
            return f"{reset_watch.badge(outlook, now)} · {reset_watch.panel_line(outlook, now)}"
        if outlook is None or outlook.level(now) == "unknown":
            return "全局重置预测：暂无（点击打开网站）"
        mark = "可能即将重置 · " if outlook.level(now) == "high" else ""
        later = f" · 48h {outlook.prob_48}%" if outlook.prob_48 is not None else ""
        return f"全局重置预测：{mark}24h {outlook.prob_24}%{later}（{outlook.source}）"

    # ----- model scores ---------------------------------------------------------------
    def panel_intel(self, now: float, running: list[str] | None = None) -> tuple[tuple, str]:
        """The hover score always has the same meaning, including after a failed refresh."""
        state = getattr(self, "aa_state", None)
        scores, label = aa_iq.panel(state, now, running=running, include_latest_grok=self.include_latest_grok)
        if scores:
            return scores, label
        if state and state.error:
            return (), "AA 读取失败"
        if state and state.rows:
            return (), "暂无 AA 智能指数"
        configured = getattr(self, "aa_saved", False) or os.environ.get(aa_iq.ENV_KEY, "").strip()
        return (), "AA 读取中" if configured else "设置 AA API Key"

    def model_iq_status(self) -> dict:
        now = time.time()
        state, config = self.iq_state, self.iq_config
        models, checked = state.scores(), state.fetched_at
        old = models and (state.board == "legacy" or now - checked >= model_iq.STALE_SECONDS)
        info = ["ASL · 旧" if old else "AI Stupid Level",
                model_iq.elapsed_text(checked, now) + ("检查" if checked else "")]
        if state.synced_from:
            info.append(state.synced_from + " 同步")
        if model_iq.effective_key(config):
            info.append(f"ASL 今日请求 {model_iq.calls_today(state, now)} / {model_iq.DAILY_LIMIT}")
            if os.environ.get(model_iq.ENV_KEY):
                info.append(f"已使用 {model_iq.ENV_KEY}")
            if state.error:
                info.append(state.error)
        return {"key": config.get("key", ""), "env_key": bool(os.environ.get(model_iq.ENV_KEY)),
                "shown": config.get("shown"), "models": models, "fetched": model_iq.elapsed_text(checked, now),
                "fetched_at": checked, "remaining": model_iq.remaining_today(state, now),
                "calls": model_iq.calls_today(state, now), "error": state.error,
                "info": " · ".join(info), "default": model_iq.default_selection(models),
                "synced_from": state.synced_from}

    def save_model_iq(self, key: str, shown: list[str] | None, *, wake: bool = True) -> None:
        model_iq.save_config(IQ_CONFIG_PATH, key, shown)
        changed = (key or "").strip() != self.iq_config.get("key")
        self.iq_config = model_iq.load_config(IQ_CONFIG_PATH)
        if changed:
            self.iq_state.attempted_at = 0.0  # try the new key on the next pass (still within the daily budget)
            if wake:
                self.iq_wake.set()
        self.update_ui()

    def refresh_model_iq(self) -> str:
        """Manual read from the settings page; spends one of the day's calls."""
        key = model_iq.effective_key(self.iq_config)
        now = time.time()
        if not key:
            return "请先配置 ASL 订阅 Key"
        with self.iq_lock:
            if model_iq.remaining_today(self.iq_state, now) <= 0:
                return "ASL 今日读取额度已用完"
            if not self.iq_state.attempted_at or now - self.iq_state.attempted_at >= 30:
                model_iq.read(self.iq_state, key, now)
                model_iq.save_state(IQ_STATE_PATH, self.iq_state)
            error = self.iq_state.error
        self.update_ui()
        return error or f"✓ 已读取 {len(self.iq_state.models)} 个模型"

    def iq_loop(self) -> None:
        """Automatic reads: every 3 h, at most 7 a day; the count is kept on disk
        so restarts spend no extra calls."""
        while not self.stop_event.is_set():
            self.iq_wake.clear()
            key = model_iq.effective_key(self.iq_config)
            now = time.time()
            if key:
                with self.iq_lock:
                    if model_iq.due(self.iq_state, now):
                        model_iq.read(self.iq_state, key, now)
                        model_iq.save_state(IQ_STATE_PATH, self.iq_state)
                        log.info("model iq read: %d models%s", len(self.iq_state.models),
                                 f" ({self.iq_state.error})" if self.iq_state.error else "")
                        self.update_ui()
            self.iq_wake.wait(600)
            if self.stop_event.is_set():
                break

    def aa_status(self) -> dict:
        """Safe for the settings channel: never return the credential."""
        state = getattr(self, "aa_state", None) or aa_iq.AAState()
        saved = bool(getattr(self, "aa_saved", False))
        info = ["已使用 " + aa_iq.ENV_KEY if os.environ.get(aa_iq.ENV_KEY) else "本机已配置" if saved else "尚未配置 AA API Key"]
        if state.fetched_at:
            info += [time.strftime("%m-%d %H:%M", time.localtime(state.fetched_at)) + " 读取",
                     f"{len(state.rows)} 个模型", f"智能 {len(state.scores('intelligence'))} 个",
                     f"编程 {len(state.scores('coding'))} 个"]
        if state.error:
            info.append(state.error)
        return {"aa_key_set": saved, "aa_info": " · ".join(info), "aa_models": aa_iq.table(state)}

    def save_aa_key(self, key: str, *, wake: bool = True) -> None:
        key = key.strip()
        with self.aa_lock:
            same = bool(key) and self.aa_saved and key == aa_key.load(AA_KEY_PATH)
            if same:
                return
            aa_key.save(AA_KEY_PATH, key)
            self.aa_saved = bool(key)
            if not os.environ.get(aa_iq.ENV_KEY):
                if not key:
                    self.aa_state = aa_iq.AAState(calls=self.aa_state.calls)
                self.aa_state.attempted_at = self.aa_state.retry_at = 0
                self.aa_state.error = ""
                aa_iq.save_state(AA_STATE_PATH, self.aa_state)
        if key and wake:
            self.aa_wake.set()
        self.update_ui()

    def refresh_aa(self, *, automatic: bool = False) -> str:
        with self.aa_lock:
            now = time.time()
            state = self.aa_state
            if automatic and self.aa_saved is not None and not aa_iq.due(state, now):
                return ""
            key = os.environ.get(aa_iq.ENV_KEY, "").strip()
            if not key and (not automatic or self.aa_saved is not False):
                try:
                    key = aa_key.load(AA_KEY_PATH)
                    self.aa_saved = bool(key)
                except (OSError, ValueError, ImportError):
                    state.error = "本机未能读取 AA API Key"
                    return state.error
            if not key:
                return "请先保存 AA API Key"
            if automatic and not aa_iq.due(state, now):
                return ""
            aa_iq.read(state, key, now)
            aa_iq.save_state(AA_STATE_PATH, state)
        self.update_ui()
        return state.error or f"✓ AA 已读取 {len(state.rows)} 个模型"

    def aa_loop(self) -> None:
        while not self.stop_event.is_set():
            self.aa_wake.clear()
            self.refresh_aa(automatic=True)
            self.aa_wake.wait(600)

    def open_reset_page(self, _icon=None, _item=None) -> None:
        outlook = getattr(self, "reset_outlook", None)
        os.startfile(outlook.page if outlook else "https://codex-reset.com/")  # type: ignore[attr-defined]

    def save_credit_dates(self, account, dates):
        snapshot = self.snapshots.get("codex")
        if not snapshot or not account or snapshot.account != account or accounts.key("codex") != account:
            raise ValueError("Codex 账号已变化，请刷新后重试")
        self.credit_watch.configure(account, dates, time.time())

    def check_credits(self, now):
        snapshot = self.snapshots.get("codex")
        if not snapshot or not snapshot.account or not getattr(self, "record_root", None):
            return
        try:
            if accounts.key("codex") == snapshot.account:
                self.credit_watch.tick(snapshot, now, lambda title, body: self.notify("codex", title, body))
        except (ValueError, OSError):
            log.exception("Cannot update Codex credit reminders")

    def notify(self, provider: str, title: str, message: str) -> bool:
        try:
            self.icons[provider].notify(message[:250], title[:60])
            return True
        except Exception:
            log.exception("notification failed")
            return False

    TEST_NOTICE = ("环流 · 测试通知", "通知工作正常：额度重置和全局重置预测会这样提醒你。")

    def test_notification(self, _icon=None, _item=None) -> None:
        """Settings → 常规 → 测试通知: a sample, sent the same way as a quota reset."""
        provider = next(iter(self.icons), None)
        if provider is None:
            raise OSError("没有可用的托盘图标")
        log.info("test notification requested")
        self.notify(provider, *self.TEST_NOTICE)

    def apply_reset_outlook(self, outlook: "reset_watch.ResetOutlook", now: float) -> None:
        previous = getattr(self, "reset_outlook", None)
        self.reset_outlook = outlook
        reset_watch.save(RESET_PATH, outlook)
        level = outlook.level(now)
        log.info("codex reset outlook %s: 24h %s%% 48h %s%% level %s last reset %s", outlook.source, outlook.prob_24,
                 outlook.prob_48, level, outlook.last_reset_at)
        remaining = self.snapshots["codex"].display_remaining if "codex" in self.snapshots else None
        if (outlook.last_reset_at and now - 6 * 3600 < outlook.last_reset_at <= now and
                (not previous or not previous.last_reset_at or outlook.last_reset_at > previous.last_reset_at + 600)):
            # A new global reset was confirmed: re-read our own figures now;
            # the read itself announces the reset when the numbers came back.
            log.info("community confirmed a global Codex reset; refreshing")
            if getattr(self, "scheduler", None) is not None:
                self.scheduler.request(["codex"], now, "全局重置")
                self.wake.set()
        if reset_watch.announced(outlook, now):
            if ((not previous or (previous.signal_at, previous.deadline) != (outlook.signal_at, outlook.deadline))
                    and (not outlook.deadline or now < outlook.deadline)):
                self.notify("codex", "Codex 官方预告", reset_watch.panel_line(outlook, now) + "。实际恢复以账户读数为准。")
        elif not self.compact_resets and level == "high" and getattr(self, "reset_alerted", "unknown") != "high":
            message = f"社区预测 24 小时内全局重置概率 {outlook.prob_24}%（{outlook.source}）。"
            if remaining is not None and remaining < 30:
                message += f"当前仅剩 {remaining:.0f}%，可考虑等重置后再大量使用。"
            self.notify("codex", "Codex 可能即将全局重置", message + "社区估计，非官方时间表。")
        self.reset_alerted = level
        self.update_ui()

    def reset_loop(self) -> None:
        willreset = reset_watch.WillResetFeed()
        while not self.stop_event.is_set():
            now = time.time()
            outlook, errors = reset_watch.fetch_outlook(previous=self.reset_outlook, willreset=willreset)
            if errors:
                log.info("codex reset outlook source errors: %s", " | ".join(errors)[:600])
            if outlook is not None:
                try:
                    reset_audit.record(RESET_AUDIT_PATH, outlook)
                except Exception:
                    log.exception("reset history could not be updated")
                try:
                    self.apply_reset_outlook(outlook, now)
                except Exception:
                    log.exception("codex reset outlook update failed")
            level = outlook.level(now) if outlook else "unknown"
            delay = reset_watch.POLL_SECONDS_HIGH if level in ("high", "watch") or outlook is None else reset_watch.POLL_SECONDS
            if reset_watch.announced(outlook, now) and outlook.deadline:
                left = outlook.deadline - time.time()
                delay = min(delay, max(60, left) if left > 0 else 120)
            self.stop_event.wait(delay)


    def build_stamp(self) -> str:
        return build_stamp()

    def diagnostic_text(self) -> str:
        sections = [f"构建：{build_stamp()}", f"多端同步：{self.sync_status()}", "", dump_snapshot(self.snapshots), "", "数据源边界："]
        sections += [f"- {provider_registry.get(p).label}：{provider_registry.get(p).source_note}" for p in PROVIDERS]
        for item in self.snapshots.values():
            if item.error:
                sections.append(f"- {item.label}：{item.error}")
        if self.scheduler:
            now = time.time()
            sections += ["", "刷新计划："] + [f"- {p}：{self.scheduler.describe(p, now)}" for p in PROVIDERS]
        sections += ["", "额度预测："] + [f"- {p}：{self.forecast_line(p) or '暂无'}" for p in PROVIDERS]
        return "\n".join(sections)

    def open_diagnostics(self, _icon=None, _item=None) -> None:
        path = DATA_DIR / "diagnostics.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.diagnostic_text(), encoding="utf-8")
        os.startfile(path)  # type: ignore[attr-defined]

    # Start with Windows through HKCU\\...\\Run: no console flash, and from
    # source it uses pythonw -X utf8 instead of the .py file association.
    @staticmethod
    def startup_path() -> Path:
        """Legacy Startup-folder script written by earlier versions."""
        return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup" / f"{app_identity.LEGACY_NAME}.cmd"

    @staticmethod
    def _run_value(name: str = APP_NAME) -> str | None:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    @staticmethod
    def _set_run_value(command: str | None, name: str = APP_NAME) -> None:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if command is None:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)

    def startup_enabled(self) -> bool:
        return self._run_value() is not None or self.startup_path().is_file()

    def migrate_startup(self) -> None:
        try:
            # Older builds started from a Startup-folder script, and before
            # the rename the Run value was named CodexQuotaTray (pointing at
            # CodexQuotaTray.exe): either becomes this build's Run value.
            legacy = self.startup_path()
            renamed = self._run_value(app_identity.LEGACY_NAME) is not None
            if legacy.is_file() or renamed:
                self._set_run_value(startup_command())
                legacy.unlink(missing_ok=True)
                if renamed:
                    self._set_run_value(None, app_identity.LEGACY_NAME)
        except (OSError, KeyError, ImportError):
            log.warning("startup migration skipped", exc_info=True)

    def toggle_startup(self, _icon=None, _item=None) -> None:
        enabled = self.startup_enabled()
        self._set_run_value(None if enabled else startup_command())
        self.startup_path().unlink(missing_ok=True)

    def toggle_claude(self, _icon=None, _item=None) -> None:
        if set(PROVIDERS) == {"claude"}:
            return
        self.set_providers({"claude": "claude" not in PROVIDERS})

    def set_providers(self, changes: dict) -> None:
        """Settings-page source switches; the tray restarts to show the new set."""
        changes = {key: value for key, value in changes.items() if (key in PROVIDERS) != bool(value)}
        if not changes:
            return
        if not any(changes.get(spec.key, spec.key in PROVIDERS) for spec in provider_registry.SPECS):
            raise ValueError("至少保留一个数据来源，可先开启其他来源。")
        provider_registry.set_provider_choices(changes)
        log.info("source switches changed: %s", changes)
        self.restart_requested = True
        self.exit_app()

    def mimo_status(self) -> dict:
        """What the MiMo settings page shows: login, manual plan, latest error."""
        view = mimo_tracker().view() if "mimo" in PROVIDERS else None
        manual = mimo_usage.manual_plan()
        return {
            "enabled": "mimo" in PROVIDERS,
            "logged_in": mimo_usage.COOKIE_PATH.exists(),
            "browser": mimo_usage.edge_path(),
            "manual": manual,
            "plan": getattr(view, "plan_name", "") if view else "",
            "source": getattr(view, "source", "") if view else "",
            "total": getattr(view, "total", None) if view else None,
            "used": getattr(view, "used", None) if view else None,
            "error": getattr(view, "error", "") if view else "",
            "logging_in": bool(getattr(self, "mimo_login_running", False)),
            "login_result": getattr(self, "mimo_login_result", ""),
        }

    def save_mimo_manual(self, total: str, period_end: str, used: str = "", name: str = "") -> None:
        mimo_usage.save_manual_plan(total, period_end, used, name)
        if "mimo" in PROVIDERS:
            if not mimo_usage.COOKIE_PATH.exists():      # the console, when logged in, is read by the scheduler
                tracker = mimo_tracker()
                tracker.refresh(mimo_usage.manual_plan)
                self.accept_snapshot("mimo", mimo_snapshot(tracker.view()), "manual plan")
            self.scheduler.request(["mimo"], time.time(), "手动配置")
            self.wake.set()

    def open_settings(self, _icon=None, _item=None) -> None:
        self.open_settings_page(None)

    def open_settings_page(self, page: str | None) -> None:
        """Settings window, optionally on one page (the panel banner opens "iq")."""
        from settings_window import SettingsController
        self.dismiss_hover.set()
        for icon in self.icons.values():
            icon.hover_open = False
            icon.suppress_hover = True
        with self.ui_lock:
            if self.settings_ui is None:
                self.settings_ui = SettingsController(self)
            self.settings_ui.show(page)
        log.info("settings window requested%s", f" ({page})" if page else "")

    def apply_preferences(self, prefs: dict) -> None:
        """Settings-page choices; an explicitly set environment variable still wins."""
        if not os.environ.get("CIRCLOW_HERDR") and "herdr" in prefs:
            herdr = self.tps_monitor.herdr
            herdr.enabled = bool(prefs["herdr"])
            herdr.status = herdr.status if herdr.enabled else "未启用"
            if not herdr.enabled:
                herdr.rows = []

    def save_preferences(self, prefs: dict) -> None:
        merged = {**load_preferences(), **prefs}
        merged.pop("tray_order", None)     # retired: tray positions are fixed
        PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = PREFERENCES_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, PREFERENCES_PATH)
        self.apply_preferences(merged)

    def apply_summary_settings(self, config: dict, enabled: bool) -> None:
        from settings_window import save_summary
        save_summary(config, enabled)
        self.summarizer = agent_tasks.Summarizer(agent_tasks.summary_config())
        self.hint_advisor = agent_hints.HintAdvisor(agent_tasks.summary_config())
        log.info("agent summary settings applied: enabled=%s", self.summarizer.enabled)

    # ----- multi-device sync ----------------------------------------------------------------

    def start_sync(self) -> bool:
        """Sync with the other devices through the hub (sync_hub), when
        sync.json sets it up; off otherwise."""
        config = sync_hub.load_config()
        if config is None:
            self.sync = None
            return False
        client = sync_hub.HubClient(config)
        self.sync = sync_hub.SyncLoop(client, config["device"], self.sync_payload, self.sync_merge)
        self.live = sync_hub.LiveLoop(client, config["device"], self.live_payload)
        threading.Thread(target=self.sync.run, args=(self.stop_event,), name="device-sync", daemon=True).start()
        threading.Thread(target=self.live.run, args=(self.stop_event,), name="live-tps", daemon=True).start()
        log.info("sync: on as %s via %s", config["device"], config["url"])
        return True

    def live_payload(self, now: float) -> dict:
        """This device's own TPS for the other devices (never the merged one)."""
        return sync_hub.live_payload(getattr(self, "local_performance", None) or self.performance, now)

    def with_other_devices(self, local: dict, now: float) -> dict:
        """The TPS every synced device shows (sync_hub.combine); this device's
        own figures stay alongside as local_*. Unchanged without sync."""
        live = getattr(self, "live", None)
        if live is None:
            return local
        if any(row.get("active_sessions") for row in local.get("providers", {}).values()) and \
                not any(row.get("active_sessions") for row in getattr(self, "local_performance", {}).get("providers", {}).values()):
            live.wake()                       # started working: tell the others now
        records, hub_now = live.view(now)
        return sync_hub.combine(local, records, hub_now, live.device, now)

    def sync_payload(self, now: float) -> dict:
        """What this device shares: its quota readings, its own hourly output
        totals, the weekly ledger, AI Stupid Level scores, (Windows) the names of
        the Codex models it is offered, and Luma Center's hardware readings."""
        usage, ledger = getattr(self, "usage", None), getattr(self, "weekly", None)
        payload = {"label": sync_hub.device_label(), "platform": sys.platform, "sent_at": now,
                   "snapshots": sync_hub.snapshot_payload(dict(self.snapshots)),
                   "usage": usage.export_hours(now - sync_hub.USAGE_DAYS * 86400) if usage is not None else {},
                   "weekly": ledger.export() if ledger is not None else {}}
        # Luma Center's hardware readings, when it runs here (numbers and fan names only).
        luma = sync_hub.luma_status(now)
        if luma:
            payload["luma"] = luma
        # Only AI Stupid Level scores are shared. AA rankings stay on this device.
        with self.__dict__.setdefault("iq_lock", threading.Lock()):
            iq = model_iq.export(getattr(self, "iq_state", None))
        if iq:
            payload["iq"] = iq
        watch = getattr(self, "codex_watch", None)
        models = watch.models(now) if watch is not None else None
        if models:
            payload["codex_models"] = models
        return payload

    def sync_merge(self, payloads: dict, now: float) -> None:
        """Take the other devices' newer quota readings, their output hours
        and their weeks."""
        me = self.sync.device if getattr(self, "sync", None) is not None else ""
        taken = sync_hub.merge_snapshots(payloads, me, dict(self.snapshots), self.accept_snapshot)
        usage, ledger = getattr(self, "usage", None), getattr(self, "weekly", None)
        if usage is not None:
            usage.keep_remote(payloads)
        for device, record in payloads.items():
            if device == me or not isinstance(record, dict):
                continue
            payload = record.get("payload") or {}
            if usage is not None:
                usage.set_remote(device, str(payload.get("label") or device), payload.get("usage"))
            if ledger is not None:
                ledger.merge(payload.get("weekly"))
        iq_taken = self.merge_synced_iq(payloads, me)
        upkeep = getattr(self, "codex_upkeep", None)
        if upkeep is not None:
            try:
                upkeep.on_sync(payloads, me, now)
            except Exception:
                log.exception("codex upkeep: sync hook failed")
        if taken:
            log.info("sync: newer readings from other devices for %s", ", ".join(sorted({p for p, _ in taken})))
        if taken or iq_taken:
            self.update_ui()

    def merge_synced_iq(self, payloads: dict, me: str) -> bool:
        """Save a newer AI Stupid Level reading from another device, if any."""
        with self.__dict__.setdefault("iq_lock", threading.Lock()):
            state = getattr(self, "iq_state", None)
            if state is None:
                return False
            source = None
            for device, record in payloads.items():
                if device == me or not isinstance(record, dict):
                    continue
                payload = record.get("payload") or {}
                label = str(payload.get("label") or device)
                if model_iq.adopt(state, payload.get("iq"), label):
                    source = label
            if source is None:
                return False
            model_iq.save_state(IQ_STATE_PATH, state)
        log.info("sync: model iq from %s", source)
        return True

    def sync_status(self) -> str:
        sync = getattr(self, "sync", None)
        return sync.status() if sync is not None else "未开启（没有 sync.json）"

    def exit_app(self, _icon=None, _item=None) -> None:
        self.stop_event.set()
        self.wake.set()
        if getattr(self, "usage", None) is not None:
            self.usage.save(force=True)
        if getattr(self, "history", None) is not None:
            self.history.save(force=True)
        if getattr(self, "record_root", None) is not None:
            record_safety.checkpoint(self.record_root)
        if getattr(self, "settings_ui", None):
            self.settings_ui.close()
        for icon in self.icons.values():
            icon.stop()

    def start_workers(self) -> None:
        """The background readers: quotas, TPS and agents, reset watch, model IQ."""
        if "claude" in PROVIDERS:
            import claude_status
            if claude_status.refresh_receiver():
                log.info("Claude status-line receiver updated")
        threading.Thread(target=self.refresh_loop, name="quota-refresh", daemon=True).start()
        threading.Thread(target=self.tps_loop, name="tps-reader", daemon=True).start()
        if reset_watch.ENABLED and "codex" in PROVIDERS:
            threading.Thread(target=self.reset_loop, name="codex-reset-watch", daemon=True).start()
        threading.Thread(target=self.iq_loop, name="model-iq", daemon=True).start()
        threading.Thread(target=self.aa_loop, name="aa-iq", daemon=True).start()
        threading.Thread(target=self.ledger_loop, name="usage-ledger", daemon=True).start()
        self.start_sync()

    def ledger_loop(self, save: bool = True) -> None:
        """Daily tokens and their list-price dollars from the agents' own
        logs (usage_ledger, pricing): read in full once, then only what
        changed, every minute (every five on battery while nothing is looked at).
        Each read is saved for the Mac settings window (usage_ledger.SavedLedger)."""
        ledger = getattr(self, "usage_ledger", None) or usage_ledger.UsageLedger.for_home()
        next_backup = time.monotonic() + 3600
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                pricing.TABLE.refresh()             # LiteLLM's prices, at most once a day
                ledger.refresh()
                if save:
                    ledger.save()
            except Exception as error:          # a broken log must not stop the counting
                log.info("usage ledger: %s", type(error).__name__)
            else:
                if self.tps_monitor.ledger is None:
                    self.tps_monitor.ledger = self.usage_ledger = ledger
                    log.info("usage ledger: read %d logs in %.1fs", len(ledger.files), time.monotonic() - started)
            if started >= next_backup and getattr(self, "record_root", None) is not None:
                record_safety.checkpoint(self.record_root)
                next_backup = started + 3600
            self.stop_event.wait(usage_ledger.REFRESH_SECONDS * (5 if self.saving(time.time()) else 1))

    def run(self) -> None:
        if not self.slots:
            # Legacy empty configuration. Keep an entry point without collecting anything.
            self.open_settings_page("sources")
            self.settings_ui.thread.join()
            return
        self.start_workers()
        hover = HoverDetails(self.icons, self.hover_text, self.stop_event, agents=self)
        threading.Thread(target=hover.run, name="hover-details", daemon=True).start()
        ready = [threading.Event() for _ in self.slots]

        def show(icon, done):
            icon.visible = True
            done.set()
        threads = [
            threading.Thread(target=icon.run, kwargs={"setup": lambda icon, done=done: show(icon, done)},
                             name=f"tray-{index}", daemon=True)
            for index, (icon, done) in enumerate(zip(self.slots, ready))
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 15
        for event in ready:
            event.wait(max(0.0, deadline - time.monotonic()))
        time.sleep(1.0)   # let Explorer lay the icons out before reading positions
        self.maybe_reorder(time.time(), force=True)
        for thread in threads:
            thread.join()


LEFTOVER_MIN_AGE = 3600          # an unpack folder younger than this may be another copy starting up


TEMPORARY_MIN_AGE = 3600       # a writer is long done with a temporary file this old


def clean_stale_temporaries(folder: Path | None = None, now: float | None = None) -> int:
    """Delete orphaned "<file>.<pid>.tmp" files in the data folder. The Claude
    status-line receiver writes one before renaming it into place; when Claude
    Code ends the receiver mid-write the file stays (44 KB each, a dozen a
    week). Only names of that shape, and only ones untouched for an hour."""
    if folder is None:
        import claude_status
        folder = claude_status.data_dir()
    now = time.time() if now is None else now
    removed = 0
    try:
        candidates = [path for path in folder.glob("*.json.*.tmp") if path.name.split(".")[-2].isdigit()]
    except OSError:
        return 0
    for path in candidates:
        try:
            if now - path.stat().st_mtime >= TEMPORARY_MIN_AGE:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def clean_runtime_leftovers(folder: Path | None = None, keep: Path | None = None, now: float | None = None) -> int:
    """Delete the onefile build's leftover unpack folders (_MEI*). The
    bootloader removes its folder only on a normal exit; a forced close, a
    crash or a shutdown leaves ~78 MB behind each time, and they add up to
    gigabytes. A folder is only removed when it can be renamed first: one in
    use by a running copy holds open files and cannot be. Returns how many
    folders went."""
    if folder is None:
        if not getattr(sys, "frozen", False):
            return 0
        keep = Path(getattr(sys, "_MEIPASS", ""))
        folder = keep.parent
    now = time.time() if now is None else now
    removed = 0
    try:
        candidates = [path for path in folder.iterdir() if path.name.startswith("_MEI") and path.is_dir()]
    except OSError:
        return 0
    for path in candidates:
        if keep is not None and path == keep:
            continue
        try:
            if now - path.stat().st_mtime < LEFTOVER_MIN_AGE:
                continue
            parked = path.with_name(path.name + ".old")
            path.rename(parked)
            shutil.rmtree(parked, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


def build_stamp(root: Path | None = None) -> str:
    """"2026-11-07 12:00 · 8f73038" from the build's build_info.json (written
    by build.ps1, with a BOM), or "源码运行" when running from source."""
    root = root or Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    try:
        info = json.loads((root / "build_info.json").read_text(encoding="utf-8-sig"))
        return f"{info['date']} · {info['commit']}"
    except (OSError, ValueError, KeyError, TypeError):
        return "源码运行"


def acquire_single_instance():
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_NAME}-36d9a73f")
    if not handle or kernel32.GetLastError() == 183:
        return None
    return handle


def setup_logging() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(DATA_DIR / "app.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(threadName)s: %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
    except OSError:
        pass


def check_mimo(destination: Path, raw: bool = False) -> int:
    """Read the MiMo console once. `--raw` also saves both responses with
    identities redacted, to check the parser against the real format."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    responses: dict = {}
    result: dict = {}
    try:
        plan = mimo_usage.fetch_with_renewal(raw=responses)
        result = {"via": responses.get("via"), "total": plan.total, "used": plan.used, "plan": plan.plan_name, "period_start": plan.period_start,
                  "period_end": plan.period_end, "settlement": plan.settlement, "expired": plan.expired, "items": plan.items}
        code = 0
    except Exception as error:
        result, code = {"error": f"{type(error).__name__}: {error}"}, 1
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if raw:
        destination.with_suffix(".raw.json").write_text(
            json.dumps(mimo_usage.redact(responses), ensure_ascii=False, indent=2), encoding="utf-8")
    return code


def check_claude(destination: Path, raw: bool = False, *, live: bool = False) -> int:
    """Read Claude Code /usage once; `--raw` also saves the cleaned screen
    (emails redacted) so the parser can be checked against a new CLI version."""
    import re
    from cli_usage import CLAUDE_ARGS, CLAUDE_PROBE, run_temporary_usage
    destination.parent.mkdir(parents=True, exist_ok=True)
    snapshot = get_claude_quota(force=live)
    destination.write_text(dump_snapshot({"claude": snapshot}), encoding="utf-8")
    if raw:
        import claude_status
        report = claude_status.latest()
        if report or claude_status.bridge_installed():
            destination.with_suffix(".raw.json").write_text(
                json.dumps(report or {"status": "waiting_for_native_data"}, ensure_ascii=False, indent=2), encoding="utf-8")
            return 1 if snapshot.error else 0
        executable = provider_registry.find_claude()
        try:
            text = run_temporary_usage(str(executable), CLAUDE_ARGS, timeout=30.0, probe=CLAUDE_PROBE) if executable else "未找到 Claude Code"
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
        text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<email>", text)
        destination.with_suffix(".raw.txt").write_text(text, encoding="utf-8")
    return 1 if snapshot.error else 0


def check_agents(destination: Path) -> int:
    """What the bubble panel would show now: JSON report plus a PNG preview."""
    tray = QuotaTray.__new__(QuotaTray)
    cached = load_cached_snapshots()
    tray.snapshots = {provider: cached.get(provider) or placeholder(provider) for provider in PROVIDERS}
    tray.history = QuotaHistory()
    monitor = TpsMonitor()
    monitor.poll()
    time.sleep(1)
    tray.performance = monitor.poll()
    tray.tps_monitor = monitor
    monitor.last_slow_discovery = 0
    monitor.discover(time.time())          # schedules are read with the slow discovery
    tray.agents = monitor.agents(time.time())
    tray.agent_groups = agent_tasks.AgentGroups()
    tray.summarizer = agent_tasks.Summarizer(agent_tasks.summary_config())
    tray.clusters = {}
    clusters = tray.agent_groups.compose([agent for agent in tray.agents if not agent.get("schedule")])
    for cluster in clusters:
        tray.summarizer.lookup(cluster)
    deadline = time.time() + 15
    while tray.summarizer.pending and time.time() < deadline:
        time.sleep(0.2)
    report = {"summarizer": bool(tray.summarizer.enabled), "schedules": monitor.schedules,
              "schedule_chips": agent_tasks.schedule_chips(monitor.schedules, tray.agents, time.time()), "agents": [
        {key: value for key, value in agent.items() if key != "request"} for agent in tray.agents], "bubbles": []}
    for cluster in clusters:
        title, doing, detail = agent_tasks.describe(cluster, tray.summarizer.lookup(cluster)[0])
        report["bubbles"].append({"key": cluster.key, "title": title, "doing": doing, "detail": detail,
                                  "members": [m["key"] for m in cluster.members], "manual": cluster.manual})
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    provider = next((m["provider"] for m in tray.agents if m["live"] and m["provider"] in PROVIDERS), next(iter(PROVIDERS)))
    model = tray.panel(provider)
    scene = agent_panel.Scene()
    scene.set_model(model, 0.0)
    for index in range(120):
        scene.step(index / 60, None, False, False)
    scene.render(1.5).save(destination.with_suffix(".png"))
    return 0


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--check-runtime":
        time.sleep(3)  # let the previous onefile parent exit and clean its own files
        root = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
        report = {"frozen": bool(getattr(sys, "frozen", False)), "runtime_dir": str(root),
                  "base_library_exists": (root / "base_library.zip").is_file(),
                  "utf8_ok": "Claude 额度".encode("utf-8").decode("utf-8") == "Claude 额度"}
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if report["utf8_ok"] and (report["base_library_exists"] or not report["frozen"]) else 1
    if len(sys.argv) == 3 and sys.argv[1] == "--check-restart":
        relaunch("--check-runtime", str(Path(sys.argv[2]).resolve()))
        return 0
    if len(sys.argv) == 2 and sys.argv[1] == "--install-claude-statusline":
        import claude_status
        claude_status.install()
        return 0
    if len(sys.argv) == 4 and sys.argv[1] in ("--claude-quota-worker", "--grok-quota-worker"):
        import cli_quota
        provider = "grok" if sys.argv[1] == "--grok-quota-worker" else "claude"
        return cli_quota.worker(sys.argv[2], sys.argv[3], provider)
    if len(sys.argv) == 3 and sys.argv[1] == "--check-hover":
        from hover_check import check_hover_runtime
        tray = QuotaTray.__new__(QuotaTray)
        cached = load_cached_snapshots()
        tray.snapshots = {provider: cached.get(provider) or placeholder(provider) for provider in PROVIDERS}
        tray.performance = json.loads(PERFORMANCE_PATH.read_text(encoding="utf-8"))
        tray.history = QuotaHistory()
        tray.agents, tray.agent_groups, tray.clusters = [], agent_tasks.AgentGroups(), {}
        tray.summarizer = agent_tasks.Summarizer(None)
        tray.tps_monitor = SimpleNamespace(schedules=[])
        return check_hover_runtime(tray.panel(next(iter(PROVIDERS))), Path(sys.argv[2]).resolve())
    if len(sys.argv) == 3 and sys.argv[1] == "--check-agents":
        return check_agents(Path(sys.argv[2]).resolve())
    if len(sys.argv) == 3 and sys.argv[1] == "--check-tps":
        monitor = TpsMonitor()
        snapshot = monitor.poll()
        time.sleep(1)
        snapshot = monitor.poll()
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--check-reset-history":
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(reset_audit.report(RESET_AUDIT_PATH), ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--check-reset":
        outlook, errors = reset_watch.fetch_outlook()
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        report = {"outlook": None if outlook is None else {**outlook.__dict__, "level": outlook.level()},
                  "alert_percent": reset_watch.ALERT_PERCENT, "errors": errors}
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if outlook else 1
    if len(sys.argv) == 3 and sys.argv[1] == "--check-gemini-tps":
        from tps_sources import antigravity_diagnostics
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(antigravity_diagnostics(), ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--check-grok":
        raw: dict = {}
        snapshot = get_grok_quota(raw)
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(dump_snapshot({"grok": snapshot}), encoding="utf-8")
        if len(sys.argv) == 4 and sys.argv[3] == "--raw":
            destination.with_suffix(".raw.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1 if snapshot.error else 0
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--check-codex":
        destination = Path(sys.argv[2]).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw: dict = {}
        snapshot = get_codex_quota(raw)
        destination.write_text(dump_snapshot({"codex": snapshot}), encoding="utf-8")
        if len(sys.argv) == 4 and sys.argv[3] == "--raw":
            monitor = TpsMonitor()
            monitor.poll()
            record = monitor.codex_rate_limits
            raw["session_record"] = {"at": record[0], "rate_limits": record[1]} if record else None
            raw["limit_error_at"] = monitor.codex_limit_hit_at or None
            destination.with_suffix(".raw.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1 if snapshot.error else 0
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--check-mimo":
        return check_mimo(Path(sys.argv[2]).resolve(), raw=len(sys.argv) == 4 and sys.argv[3] == "--raw")
    if len(sys.argv) == 2 and sys.argv[1] == "--mimo-login":
        # The EXE has no console: report with a message box as well.
        try:
            plan = mimo_usage.login(interactive=True)
            text, code, flags = (f"MiMo 登录成功：{plan.plan_name or '套餐'}，剩余 "
                                 f"{mimo_usage.credits_text((plan.total or 0) - (plan.used or 0))}"), 0, 0x40
        except Exception as error:
            text, code, flags = f"MiMo 登录失败：{error}", 1, 0x30
        print(text)
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, text, "Xiaomi MiMo", flags)
        return code
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--check-claude":
        mode = sys.argv[3] if len(sys.argv) == 4 else ""
        return check_claude(Path(sys.argv[2]).resolve(), raw=mode == "--raw", live=mode == "--live")
    handle = acquire_single_instance()
    if handle is None:
        return 0
    setup_logging()
    def cleanup() -> None:
        log.info("removed %d leftover unpack folders", clean_runtime_leftovers())
        stale = clean_stale_temporaries()
        if stale:
            log.info("removed %d orphaned temporary files", stale)
    threading.Thread(target=cleanup, name="runtime-cleanup", daemon=True).start()
    tray = QuotaTray(record_root=DATA_DIR)
    tray.run()
    if getattr(tray, "restart_requested", False):
        ctypes.windll.kernel32.CloseHandle(handle)
        relaunch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
