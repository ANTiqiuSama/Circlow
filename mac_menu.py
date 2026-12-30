"""Native macOS menu-bar frontend for the shared quota and TPS readers.

AppKit stays on the main thread. The data side is the Windows tray's own
QuotaTray run headless (quotas, TPS, agents, forecasts, reset watch), fed
stand-in icons (MacIcon) instead of pystray ones; a short timer copies their
pictures into NSStatusItems/NSMenus. Clicking an item opens the same agent
panel as on Windows (mac_panel); right-clicking it opens the native menu.
Nothing opens on hover. The settings page chooses which sources get an item
(menu_bar_keys); the others are still read. A chosen source whose quota is
used up leaves the bar until it resets (bar_shown).
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path


import app_identity  # first: adopts the old CODEX_QUOTA_* settings before other modules read them

APP_NAME = app_identity.APP_NAME
if sys.platform == "darwin":
    # Shared readers use LOCALAPPDATA as their configurable data root.
    os.environ.setdefault("LOCALAPPDATA", str(Path.home() / "Library/Application Support"))
    # Finder launches apps with a restricted PATH; resolve native CLI shims.
    extra = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"),
             str(Path.home() / ".grok/bin")]
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(os.environ.get("PATH", "").split(os.pathsep) + extra))
if __name__ == "__main__":
    app_identity.migrate_data_dir()   # ~/Library/Application Support/CodexQuotaTray -> Circlow, before anything reads it

import herdr_source
import launchers
import mimo_usage
import providers
from agent_panel import compact_usage
from forecast import reset_distance
from quota_sources import QuotaSnapshot, collect, load_cached_snapshots, mimo_snapshot, mimo_tracker, placeholder, save_cached_snapshots
from refresh_scheduler import RefreshScheduler
from tps_sources import TpsMonitor, first_output_text, save_performance
from quota_windows import percent_number, window_tones, planned_reset
from reset_watch import by_card, planning_deadline
from tray_icons import locked_slots, make_display_icon, quota_depleted, reset_clock, stale_note, used_up_until


HERDR_AGENTS = launchers.HERDR_AGENTS      # "打开来源" starts these in a new Herdr workspace
LEFT_UP_MASK, RIGHT_UP_MASK = 1 << 2, 1 << 4   # NSEventMaskLeftMouseUp, NSEventMaskRightMouseUp
RIGHT_UP_TYPE = 4                              # NSEventTypeRightMouseUp
CONTROL_FLAG = 1 << 18                         # NSEventModifierFlagControl
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "Library/Application Support")) / APP_NAME
log = logging.getLogger(APP_NAME)


def window_name(minutes: int | None) -> str:
    if minutes == 10080:
        return "每周"
    if minutes and 524_000 <= minutes <= 528_000:
        return "年度"
    if minutes and minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟" if minutes else "当前"


def countdown(timestamp: int | None, now: float | None = None) -> str:
    """Same wording as the Windows panel's column titles ("4小时32分钟后重置")."""
    if not timestamp:
        return "重置时间未知"
    distance = reset_distance(timestamp, now if now is not None else time.time())
    return f"{distance}后重置" if distance else "等待重置生效"


def paid_text(snapshot: QuotaSnapshot) -> str:
    """Codex used up but running on purchased credits: show what is left."""
    balance = snapshot.credits_balance
    if balance == float("inf"):
        return "购买额度 无限"
    number, unit = compact_usage(balance)
    return f"购买额度 {number}{unit}"


def quota_rows(snapshot: QuotaSnapshot, now: float | None = None, deadline=None, history=None) -> list[str]:
    """Menu details: every known window/pool, without stale account data reuse."""
    now = time.time() if now is None else now
    paid = (snapshot.provider == "codex" and not snapshot.stale and not snapshot.error
            and snapshot.credits_balance is not None and snapshot.credits_balance > 0)

    def row(label: str, remaining: float | None, reset: int | None) -> str:
        value = "未知" if remaining is None else f"剩余 {percent_number(remaining)}%"
        if paid and quota_depleted(remaining):
            value = f"已用完 · {paid_text(snapshot)}"
        target = planned_reset(reset, deadline)
        ahead = f"重置卡 {reset_distance(target, now)}内有效" if by_card(snapshot.provider) else f"预告 {reset_distance(target, now)}内重置"
        timing = ahead if target != reset else countdown(reset, now)
        return f"{label} · {value} · {timing}"

    tones = window_tones(snapshot, now, history)
    if snapshot.pools:
        from quota_charts import summary_windows
        return [row(label, remaining, reset) for label, remaining, reset, _, _ in summary_windows(snapshot, now, history)]
    label = ("年度套餐额度" if snapshot.provider == "mimo" and window_name(snapshot.window_minutes) == "年度"
             else "套餐额度" if snapshot.provider == "mimo" else window_name(snapshot.window_minutes))
    rows = [row(label,
                snapshot.remaining_percent, snapshot.resets_at)]
    if snapshot.secondary_window_minutes or snapshot.secondary_remaining_percent is not None:
        rows.append(row(window_name(snapshot.secondary_window_minutes),
                        snapshot.secondary_remaining_percent, snapshot.secondary_resets_at))
    locked = locked_slots(snapshot, now)
    if tones.get(snapshot.provider) == "muted":
        locked.add(0)
    return [text for slot, text in enumerate(rows) if slot not in locked]


def menu_model(provider: str, snapshot: QuotaSnapshot, performance: dict, refresh: str,
               now: float | None = None, deadline=None, history=None) -> dict:
    now = now or time.time()
    from quota_charts import menu_summary
    quota = quota_rows(snapshot, now, deadline, history)
    tps = performance.get("display_tps")
    active = bool(performance.get("active_sessions", 0))
    speed = ("" if provider == "gemini" else
             f"生成 TPS {float(tps):.1f}" if active and tps is not None else
             f"最近 TPS {float(tps):.1f}" if tps is not None else "TPS 暂无样本")
    if speed and tps is not None:
        speed = " · ".join(filter(None, (speed, first_output_text(performance.get("first_output_seconds")))))
    updated = (datetime.fromtimestamp(snapshot.updated_at).astimezone().strftime("%m-%d %H:%M")
               if snapshot.updated_at else "尚未读取")
    summary = f"{snapshot.label} · " + (f"剩余 {percent_number(snapshot.display_remaining)}%" if snapshot.display_remaining is not None else "额度未知")
    if snapshot.stale:
        summary += " · 旧数据"
    # A stale source says when its figures are from and why (the amber dot).
    error = stale_note(snapshot, now) if snapshot.stale else (snapshot.error or "")[:150]
    if provider == "mimo" and snapshot.today_used is not None:
        today = datetime.fromtimestamp(now).astimezone().date().isoformat()
        if snapshot.today_date == today:
            quota.append(f"今日用量 {mimo_usage.credits_text(snapshot.today_used)} Credits" if snapshot.today_count is None else
                         f"今日用量 {''.join(compact_usage(snapshot.today_count))} token")
    return {"summary": summary, "compact": menu_summary(snapshot, now, history), "quota": quota, "speed": speed,
            "updated": f"更新 {updated} · {refresh}", "error": error,
            "live": provider != "gemini" and active and tps is not None,
            "tps": None if provider == "gemini" else tps}


def status_image(snapshot: QuotaSnapshot, letter: str, performance: dict):
    """The Windows tray icon: split ring, Gemini pool thirds, countdown or TPS."""
    return make_display_icon(snapshot, letter, performance)


# The icon's height in points: that of the system's own menu bar extras
# (the input menu, Control Center), measured at 16 on macOS 26. Rings, glyphs
# and numerals are drawn on one canvas, so they shrink together. AppKit adds
# 8 points either side of every item, so the pitch is ICON_POINTS + 16.
ICON_POINTS = 16


def bar_order(keys: list[str]) -> list[str]:
    """Creation order for status items. macOS places each new item to the
    left of the existing ones, so create right-to-left to read Claude, Codex,
    Gemini, Grok, MiMo from left to right, like the Windows tray."""
    rank = {key: index for index, key in enumerate(providers.TRAY_POSITIONS)}
    return sorted(keys, key=lambda key: rank.get(key, len(rank)), reverse=True)


def autosave_name(key: str) -> str:
    """A stable name per source, so macOS remembers where the user put the
    item (Cmd-drag, or a menu bar manager such as Thaw) across restarts and
    source changes. Without one, AppKit numbers items in creation order and
    saves nothing, so every restart puts the items back at the far left."""
    return f"Circlow.{key}"


def menu_bar_keys(keys: list[str], prefs: dict | None = None) -> list[str]:
    """The sources that get a menu bar icon: the `menu_bar` list saved by the
    settings page (来源 → 菜单栏图标), every source when nothing is saved.
    Sources left out are still read and shown in the settings window. The
    bar never ends up empty, since the icons are the way into the app: a
    choice that names none of the running sources shows them all."""
    chosen = (prefs or {}).get("menu_bar")
    if not isinstance(chosen, list):
        return list(keys)
    return [key for key in keys if key in chosen] or list(keys)


def bar_shown(chosen: list[str], snapshots: dict, now: float, pinned=()) -> tuple[list[str], dict[str, float]]:
    """The chosen sources that have an icon right now, and those left out
    until their quota resets: {source: when its quota is back}. A source
    whose plan quota is used up (used_up_until; purchased credits do not
    count) leaves the bar and comes back at its reset. When every chosen source is used up, the one that comes back
    first keeps its icon, which shows its countdown: the bar is never empty."""
    waiting = {key: until for key in chosen if key not in (pinned or ())
               if (until := used_up_until(snapshots.get(key), now)) is not None}
    shown = [key for key in chosen if key not in waiting]
    if not shown and waiting:
        first = min(waiting, key=lambda key: (waiting[key], chosen.index(key)))
        shown = [first]
        del waiting[first]
    return shown, waiting


def open_source(key: str, state, popen=subprocess.Popen, run=subprocess.run) -> str | None:
    """A click on the source's icon (or "打开来源"): the first of
    launchers.ways that works here. Gemini and Claude open their desktop
    clients; Codex and Grok start in a new Herdr workspace (Herdr in Ghostty).
    Returns the kind that was used, None when nothing could be opened."""
    for way in launchers.ways(key, "darwin"):
        if way.kind in ("url", "mac-app"):
            if not launchers.open_mac(way, run, webbrowser.open):
                continue                     # e.g. the app is gone: try the next way
        elif way.kind == "herdr":
            state.open_in_herdr(key)
        elif not open_cli(key, popen):
            continue
        return way.kind
    log.warning("nothing could open %s", key)
    return None


def open_cli(key: str, popen=subprocess.Popen) -> bool:
    """Claude Code / Codex / Grok without Herdr: the CLI itself in a new
    Ghostty (else Terminal) window."""
    find = {"claude": providers.find_claude, "codex": providers.find_codex}.get(key, lambda: shutil.which("grok"))
    path = find()
    if not path:
        return False
    popen(herdr_source.mac_terminal([str(path)], str(Path.home())), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def notify(title: str, message: str, popen=None) -> str:
    """A Notification Center banner (the Windows balloon): from 环流 itself
    when packaged (mac_notify), else an osascript banner. Returns how."""
    import mac_notify
    if popen is not None:
        popen(mac_notify.osascript_command(title or APP_NAME, message), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "osascript"
    how = mac_notify.NOTIFIER.post(title or app_identity.DISPLAY_NAME, message)
    log.info("notification %r posted (%s)", title, how)
    return how


class MacIcon:
    """Stand-in for a pystray icon in a headless QuotaTray: the tray writes
    `icon` (PIL image) and `title`; the AppKit timer reads them. The panel
    sets `details_visible` and an open menu `hover_open`, which the tray's
    scheduler reads as "pointer on this source" (fastest refresh tier)."""

    def __init__(self, key: str):
        self.key = key
        self.icon = None
        self.title = ""
        self.visible = True
        self.details_visible = False
        self.hover_open = False
        self.suppress_hover = False

    def update_menu(self) -> None:
        pass                                   # the AppKit timer rebuilds menu titles itself

    def notify(self, message: str, title: str = "") -> None:
        notify(title, message)

    def stop(self) -> None:
        pass


class MenuState:
    """The menu bar's original standalone reader. run_mac now uses QuotaTray;
    this stays for open_source's Herdr launcher (open_in_herdr)."""
    def __init__(self, keys: list[str] | None = None):
        self.keys = keys if keys is not None else providers.enabled_keys()
        cached = load_cached_snapshots()
        self.snapshots = {key: cached.get(key) or placeholder(key) for key in self.keys}
        self.performance: dict = {"providers": {}}
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.scheduler = RefreshScheduler(self.keys, time.time())
        self.monitor: TpsMonitor | None = None
        self.last_samples: dict[str, float | None] = {}
        self.mimo_ingested = 0
        self.herdr_opening: set[str] = set()

    def hover(self, provider: str | None, on: bool):
        """An open status menu reads its source at the hover rate, like the
        pointer resting on a Windows tray icon."""
        if provider in self.keys and self.scheduler.hover(provider, on, time.time()):
            self.wake.set()

    def open_in_herdr(self, provider: str, start=None) -> bool:
        """Claude Code / Codex / Grok in a new focused Herdr workspace; returns False
        when a click for this source is already being handled."""
        with self.lock:
            if provider in self.herdr_opening:
                return False
            self.herdr_opening.add(provider)

        def run():
            try:
                name = (start or herdr_source.start_agent)(provider)
                log.info("opened %s in herdr as %s", provider, name)
            except herdr_source.AgentSlow as slow:
                log.info("opened %s in herdr: %s", provider, slow)
            except (OSError, subprocess.SubprocessError) as error:
                log.warning("could not open %s in herdr: %s", provider, error)
            finally:
                with self.lock:
                    self.herdr_opening.discard(provider)
                herdr_source.raise_client()
        threading.Thread(target=run, name="herdr-open", daemon=True).start()
        return True

    def request(self, provider: str | None = None):
        self.scheduler.request([provider] if provider else None, time.time())
        self.wake.set()

    def view(self, provider: str) -> tuple[QuotaSnapshot, dict, str]:
        with self.lock:
            return (self.snapshots[provider], dict(self.performance.get("providers", {}).get(provider, {})),
                    self.scheduler.describe(provider, time.time()))

    def quota_loop(self):
        while not self.stop.is_set():
            due = self.scheduler.take_due(time.time())
            if due:
                try:
                    with self.lock:
                        previous = dict(self.snapshots)
                    result = collect(due, previous, force_claude=self.scheduler.forced_read("claude"))
                except Exception:
                    log.exception("mac quota refresh failed")
                    result = {key: placeholder(key, "刷新异常") for key in due}
                now = time.time()
                with self.lock:
                    self.snapshots.update(result)
                    snapshots = dict(self.snapshots)
                for key, snapshot in result.items():
                    self.scheduler.completed(key, snapshot, now)
                    log.info("quota %s: left=%s reset=%s stale=%s error=%s", key,
                             snapshot.display_remaining, snapshot.resets_at, snapshot.stale, snapshot.error)
                save_cached_snapshots(snapshots)
            self.wake.wait(min(5.0, self.scheduler.next_wake(time.time())))
            self.wake.clear()

    def tps_loop(self):
        try:
            from usage_store import UsageStore
            self.monitor = TpsMonitor(store=UsageStore())
        except Exception:
            log.exception("mac TPS monitor could not start")
            return
        last_saved = 0.0
        while not self.stop.is_set():
            now = time.time()
            try:
                performance = self.monitor.poll(now)
                with self.lock:
                    self.performance = performance
                for key in self.keys:
                    data = performance.get("providers", {}).get(key, {})
                    sample = data.get("last_sample_at")
                    previous = self.last_samples.get(key)
                    finished = sample is not None and previous is not None and sample > previous
                    self.last_samples[key] = sample
                    if self.scheduler.activity(key, bool(data.get("active_sessions")), finished, now):
                        self.wake.set()
                if "mimo" in self.keys:
                    self.update_mimo(now)
                if now - last_saved >= 60:
                    save_performance(performance)
                    last_saved = now
            except Exception:
                log.exception("mac TPS read failed")
            self.stop.wait(2.0)

    def update_mimo(self, now: float):
        assert self.monitor is not None
        total = self.monitor.added_total
        count = min(len(self.monitor.events), max(0, total - self.mimo_ingested))
        self.mimo_ingested = total
        if count:
            fresh = list(self.monitor.events)[-count:]
            tracker = mimo_tracker()
            tracker.ledger.ingest(fresh)
            tracker.ledger.save()
        snapshot = mimo_snapshot(mimo_tracker().view(now))
        with self.lock:
            if snapshot.remaining_percent is not None or self.snapshots["mimo"].remaining_percent is None:
                self.snapshots["mimo"] = snapshot

    def start(self):
        threading.Thread(target=self.quota_loop, name="mac-quota", daemon=True).start()
        threading.Thread(target=self.tps_loop, name="mac-tps", daemon=True).start()


def _logger():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(DATA_DIR / "app-macos.log", maxBytes=1_000_000,
                                                   backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(threadName)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def _lock_instance():
    import fcntl
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handle = (DATA_DIR / "mac-instance.lock").open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def clean_leftovers(folder: Path | None = None) -> int:
    """Orphaned "<file>.<pid>.tmp" files in the data folder (tray_app.
    clean_stale_temporaries). The Mac runs the same Claude status-line
    receiver, so Claude Code ending it mid-write leaves them here too."""
    import tray_app
    removed = tray_app.clean_stale_temporaries(folder)
    if removed:
        log.info("removed %d orphaned temporary files", removed)
    return removed


def record_options() -> dict:
    """Only the process holding mac-instance.lock owns the history files."""
    import plistlib
    import settings_mac
    from xml.parsers.expat import ExpatError

    bundle = settings_mac.app_bundle()
    build = "macOS source"
    if bundle is not None:
        try:
            with (bundle / "Contents" / "Info.plist").open("rb") as stream:
                info = plistlib.load(stream)
            stamp = " ".join(str(info[key]) for key in ("CFBundleVersion", "CirclowCommit") if info.get(key))
            build = "macOS " + (stamp or "bundle")
        except (OSError, ValueError, AttributeError, plistlib.InvalidFileException, ExpatError):
            log.warning("Mac build metadata unavailable for history backup")
            build = "macOS bundle"
    return {"record_root": DATA_DIR, "record_build": build}


def _finish_tray(tray) -> None:
    """The quit action, AppKit termination and run-loop return can all fire."""
    if not tray.stop_event.is_set():
        tray.exit_app()


def run_mac() -> int:
    if sys.platform != "darwin":
        raise RuntimeError("macOS 菜单栏入口只能在 macOS 运行")
    handle = _lock_instance()
    if handle is None:
        return 0
    _logger()
    from Cocoa import (NSApplication, NSApplicationActivationPolicyAccessory, NSMenu,
                       NSMenuItem, NSObject, NSStatusBar, NSVariableStatusItemLength, NSTimer)
    import objc
    import settings_mac
    import tray_app
    from mac_panel import MacPanel, to_nsimage
    import icon_art

    settings_mac.take_commands(settings_mac.MENU)      # requests left over from an earlier run
    threading.Thread(target=clean_leftovers, name="runtime-cleanup", daemon=True).start()
    # Black-and-white template icons, drawn by the system in the bar's own
    # label colour (icon_art.set_mono); CIRCLOW_MENU_ICONS=color keeps the
    # Windows tray's coloured discs. Set before the tray draws its first icon.
    mono = os.environ.get("CIRCLOW_MENU_ICONS", "mono").strip().lower() != "color"
    icon_art.set_mono(mono)
    try:
        if settings_mac.migrate_login_item():
            log.info("login item moved to %s", settings_mac.LAUNCH_AGENT_LABEL)
    except OSError:
        log.warning("login item migration skipped", exc_info=True)

    keys = list(tray_app.PROVIDERS)
    icons = {key: MacIcon(key) for key in keys}
    tray = tray_app.QuotaTray(icons=icons, **record_options())
    launcher = MenuState(keys)        # Herdr launcher for "打开来源"; its readers are not started

    class Delegate(NSObject):
        def applicationDidFinishLaunching_(self, _notification):
            # AppKit swallows an exception raised here, which leaves the app
            # running with no icons: log it and quit instead.
            try:
                self.start_menu_bar()
            except Exception:
                log.exception("menu bar failed to start")
                tray.stop_event.set()
                NSApplication.sharedApplication().terminate_(None)

        def start_menu_bar(self):
            try:
                import mac_notify
                mac_notify.NOTIFIER.setup()  # asks once for permission to notify; banners then come from 环流 itself
            except Exception:
                # Notifications must never stop the menu bar from starting; notify() falls back to osascript.
                log.exception("native notifications could not be set up")
            self.items = {}
            self.menus = {}
            self.menu_objs = {}
            self.order = []
            self.pictures = {}
            self.applied = {}          # (source, part) -> the value last handed to AppKit
            self.drawn = {}            # source -> (inputs, when) of its last refresh while saving
            bar = NSStatusBar.systemStatusBar()
            for key in bar_order(keys):
                item = bar.statusItemWithLength_(NSVariableStatusItemLength)
                item.setAutosaveName_(autosave_name(key))
                menu = NSMenu.alloc().initWithTitle_(key)   # the title names the source for the delegate
                menu.setAutoenablesItems_(False)
                menu.setDelegate_(self)          # open menu = hover: fastest refresh tier
                parts = {}
                line = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(key, None, "")
                line.setEnabled_(False)
                menu.addItem_(line)
                parts["compact"] = line
                menu.addItem_(NSMenuItem.separatorItem())
                for title, action in (("额度详情…", "openDetails:"), ("立即刷新", "refreshOne:"),
                                      ("打开来源", "openSource:"), ("设置…", "openSettings:"),
                                      ("退出环流", "quitApp:")):
                    if action == "openSettings:":
                        menu.addItem_(NSMenuItem.separatorItem())
                    line = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
                    line.setTarget_(self)
                    line.setRepresentedObject_(key)
                    menu.addItem_(line)
                # A click shows the source's panel, a right-click (or
                # Control-click) its menu. A menu attached to the item would
                # take every click, so it is attached only while shown.
                button = item.button()
                button.setTag_(len(self.order))
                button.setTarget_(self)
                button.setAction_("statusClicked:")
                button.sendActionOn_(LEFT_UP_MASK | RIGHT_UP_MASK)
                self.order.append(key)
                self.items[key] = item
                self.menus[key] = parts
                self.menu_objs[key] = menu
            self.panel = MacPanel(tray, self.items, icons, self.panelSettings)
            self.panel.start(self)
            self.bar_prefs = tray_app.load_preferences()
            self.bar_state = None
            self.settings_view = settings_mac.MenuView(DATA_DIR / "mac-live.json")
            self.applyBarChoice(time.time())
            self.updateUI_(None)
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0, self, "updateUI:", None, True)
            self.timer.setTolerance_(0.3)     # lets macOS group this wake-up with others
            tray.start_workers()

        @objc.python_method
        def applyBarChoice(self, now):
            """Show the items the settings page chose (来源 → 菜单栏图标),
            less those whose quota is used up until they reset (bar_shown).
            The others stay created but hidden, so neither needs a restart.
            Runs every second: an item comes back at its reset time."""
            shown, waiting = bar_shown(menu_bar_keys(keys, self.bar_prefs), tray.snapshots, now, self.bar_prefs.get("pinned_icons"))
            for key, item in self.items.items():
                if bool(item.isVisible()) != (key in shown):
                    item.setVisible_(key in shown)
            if self.panel.shown is not None and self.panel.shown not in shown:
                self.panel.close("its quota is used up" if self.panel.shown in waiting else "its icon was turned off")
            state = (shown, sorted(waiting))
            if state != self.bar_state:
                away = "".join(f"; {key} hidden until {reset_clock(until, now)} (quota used up)"
                               for key, until in sorted(waiting.items()))
                log.info("menu bar shows %s%s", ", ".join(shown), away)
                self.bar_state = state

        def updateUI_(self, _timer):
            now = time.time()
            for command in settings_mac.take_commands(settings_mac.MENU):
                outcome = settings_mac.handle_menu_command(tray, command, now)
                log.info("settings command %s -> %s", command.get("name"), outcome or "applied")
                if command.get("name") == "reload":
                    self.bar_prefs = tray_app.load_preferences()     # the shown set may have changed
                if outcome == "restart":
                    subprocess.Popen(settings_mac.relaunch_command(), start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if outcome in ("restart", "quit"):
                    self.quitApp_(None)
                    return
            self.applyBarChoice(now)
            if settings_mac.settings_running():
                self.settings_view.publish(tray, now)
            saving = tray.saving(now)
            sync = f"同步：{tray.sync_status()}" if getattr(tray, "sync", None) is not None else ""
            for key in keys:
                item = self.items[key]
                if not item.isVisible():
                    continue                         # hidden: nothing to show until it comes back
                snapshot = tray.snapshots[key]
                if saving:
                    # Battery saver: only when the reading or the icon changed,
                    # or every QUIET_DRAW seconds (a countdown moves within that).
                    inputs = (id(snapshot), id(icons[key].icon), sync)
                    last = self.drawn.get(key)
                    if last is not None and last[0] == inputs and now - last[1] < tray_app.QUIET_DRAW:
                        continue
                    self.drawn[key] = (inputs, now)
                performance = dict(tray.performance.get("providers", {}).get(key, {}))
                model = menu_model(key, snapshot, performance, tray.scheduler.describe(key, now), now,
                                   planning_deadline(tray, key, now), getattr(tray, "history", None))
                # The tray draws the icon each second (TPS loop); until then draw it here.
                image = icons[key].icon or status_image(snapshot, providers.get(key).letter, performance)
                button = item.button()
                if self.pictures.get(key) is not image:
                    picture = to_nsimage(image, image.size[0] / ICON_POINTS)
                    picture.setTemplate_(mono)       # the system colours it: white on a dark bar, black on a light one
                    button.setImage_(picture)
                    self.pictures[key] = image
                # Sources with a panel have no tooltip: nothing appears on hover, a click shows the panel.
                tip = "" if tray_app.has_panel(key, snapshot) else "\n".join(
                    part for part in (model["summary"], model["speed"]) if part)
                if self.applied.get((key, "tip")) != tip:
                    button.setToolTip_(tip)
                    self.applied[(key, "tip")] = tip
                if self.applied.get((key, "compact")) != model["compact"]:
                    self.menus[key]["compact"].setTitle_(model["compact"])
                    self.applied[(key, "compact")] = model["compact"]

        def menuWillOpen_(self, menu):
            key = str(menu.title())
            if key in icons:
                icons[key].hover_open = True     # open menu = hover: fastest refresh tier
                tray.wake.set()
                self.updateUI_(None)             # the battery saver may have left its lines a few seconds old
            self.panel.close("a menu opened")    # a menu and the panel are never up together

        def menuDidClose_(self, menu):
            key = str(menu.title())
            if key in icons:
                icons[key].hover_open = False

        def panelTick_(self, _timer):
            self.panel.tick()

        def statusClicked_(self, sender):
            index = int(sender.tag())
            if not 0 <= index < len(self.order):
                return
            key = self.order[index]
            event = NSApplication.sharedApplication().currentEvent()
            secondary = event is not None and (int(event.type()) == RIGHT_UP_TYPE
                                               or int(event.modifierFlags()) & CONTROL_FLAG)
            if secondary:
                self.showMenu(key)
                return
            # A click shows the source's panel, or closes it when it is the
            # one shown; a source without a panel gets its menu instead.
            if self.panel.toggle(key):
                tray.wake.set()                  # the shown source reads at the fastest tier
            else:
                self.showMenu(key)

        @objc.python_method
        def showMenu(self, key):
            """The source's menu under its item; returns once it has closed."""
            item = self.items[key]
            item.setMenu_(self.menu_objs[key])
            try:
                item.button().performClick_(None)
            finally:
                item.setMenu_(None)

        @objc.python_method
        def panelSettings(self, provider, page):
            # The panel's gear, banner and right-click: the settings window
            # (its own process, see settings_mac), on the page asked for.
            how = settings_mac.open_settings(page)
            log.info("settings window %s from the %s panel (page %s)", how, provider, page)

        def openSettings_(self, _sender):
            how = settings_mac.open_settings(None)
            log.info("settings window %s from the menu", how)

        def openDetails_(self, sender):
            provider = str(sender.representedObject())
            self.panelSettings(provider, f"detail:{provider}")

        def refreshOne_(self, sender):
            tray.scheduler.request([str(sender.representedObject())], time.time())
            tray.wake.set()

        def openSource_(self, sender):
            open_source(str(sender.representedObject()), launcher)

        def quitApp_(self, _sender):
            self.panel.stop()
            _finish_tray(tray)
            NSApplication.sharedApplication().terminate_(None)

        def applicationWillTerminate_(self, _notification):
            _finish_tray(tray)

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = Delegate.alloc().init()
    app.setDelegate_(delegate)
    try:
        app.run()
    finally:
        try:
            _finish_tray(tray)
        finally:
            handle.close()
    return 0


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--set-aa-key":
        import aa_key
        import getpass
        if not sys.stdin.isatty():
            return 2
        try:
            key = getpass.getpass("AA API Key: ").strip()
            if not key:
                return 2
            aa_key.save(DATA_DIR / "aa_key.bin", key)
            if aa_key.load(DATA_DIR / "aa_key.bin") == key:
                print("AA Key 已保存并验证")
                return 0
        except (OSError, ValueError, EOFError):
            pass
        print("未能保存 AA Key")
        return 1
    if len(sys.argv) == 2 and sys.argv[1] == "--engine":
        import mac_engine                        # the readers behind the SwiftUI app (mac/PROTOCOL.md)
        return mac_engine.run_engine()
    if len(sys.argv) == 2 and sys.argv[1] == "--smoke-menu":
        return smoke_menu()
    if len(sys.argv) == 2 and sys.argv[1] == "--notify-test":
        import mac_notify
        return mac_notify.self_test()
    if len(sys.argv) == 2 and sys.argv[1] == "--mimo-login":
        return mimo_login_cli()
    if len(sys.argv) == 2 and sys.argv[1] == "--install-claude-statusline":
        import claude_status
        try:
            claude_status.install()
        except (OSError, ValueError) as error:
            print(f"Claude 实时额度接入失败：{error}")
            return 1
        print("已接入 Claude Code status line：新开的 Claude Code 会话把 5 小时与每周额度实时同步到环流")
        return 0
    if len(sys.argv) == 4 and sys.argv[1] in ("--grok-quota-worker", "--claude-quota-worker"):
        import cli_quota
        return cli_quota.worker(sys.argv[2], sys.argv[3], "grok" if sys.argv[1] == "--grok-quota-worker" else "claude")
    if len(sys.argv) in (2, 3) and sys.argv[1] == "--settings":
        import settings_mac
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(DATA_DIR / "settings-macos.log", maxBytes=500_000,
                                                       backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(threadName)s: %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
        return settings_mac.run_settings(sys.argv[2] if len(sys.argv) == 3 else None)
    return run_mac()


def mimo_login_cli() -> int:
    """`Circlow --mimo-login`: the same console login as Settings → 来源 →
    登录小米 MiMo, from a terminal; then the menu bar reads the plan again."""
    import mimo_usage
    import settings_mac
    if not mimo_usage.edge_path():
        print("未找到 Chrome / Edge / Chromium / Brave，无法打开登录窗口", flush=True)
        return 2
    print("已打开登录窗口：请在弹出的浏览器窗口中登录小米账号，进入套餐页后会自动读取并关闭。", flush=True)
    try:
        plan = mimo_usage.login(interactive=True)
    except Exception as error:
        print(f"登录未完成：{error}", flush=True)
        return 1
    settings_mac.send_command(settings_mac.MENU, "refresh", providers=["mimo"])
    total = mimo_usage.credits_text(plan.total) if getattr(plan, "total", None) is not None else "未知"
    print(f"登录成功：{plan.plan_name or '套餐'} · 总量 {total}；菜单栏正在读取。", flush=True)
    return 0


def smoke_menu() -> int:
    """Exercise the packaged AppKit status item without starting quota readers."""
    if sys.platform != "darwin":
        raise RuntimeError("macOS 菜单栏检查只能在 macOS 运行")
    from Cocoa import NSApplication, NSApplicationActivationPolicyAccessory, NSMenu, NSStatusBar, NSVariableStatusItemLength

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    bar = NSStatusBar.systemStatusBar()
    item = bar.statusItemWithLength_(NSVariableStatusItemLength)
    try:
        menu = NSMenu.alloc().initWithTitle_("Circlow smoke")
        item.setMenu_(menu)
        assert item.button() is not None and str(item.menu().title()) == "Circlow smoke"
    finally:
        bar.removeStatusItem_(item)
    print("macOS menu bar AppKit smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
