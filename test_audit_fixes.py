"""Regressions of the 2026-12-23 check: readings that stop, outlooks that
disagree and tray icons that swap places."""
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import quota_sources
import settings_view
import tray_icons
import tray_slots
from forecast import QuotaHistory, Sample, forecast
from mimo_usage import LocalLedger, MimoTracker, PlanStatus
from quota_sources import QuotaSnapshot
from test_tray_logic import PanelFixture
from refresh_scheduler import GIVE_UP, RefreshScheduler

HOUR, DAY = 3600, 86400


class FailedReadTests(unittest.TestCase):
    def test_a_retry_after_a_failed_claude_read_reads_again(self):
        failed = quota_sources._unknown("claude", "Claude", 300, "读取 /usage 失败：Claude Code 会话中途退出，稍后重试")
        with patch.dict(quota_sources._CLAUDE_PROBE, clear=True), \
                patch("quota_sources._claude_probe", return_value=failed) as probe:
            quota_sources._claude_probe_cached()
            quota_sources._claude_probe_cached()
            self.assertEqual(probe.call_count, 1)                       # at once: the same answer
            quota_sources._CLAUDE_PROBE["at"] -= 30                     # the scheduler's first retry
            quota_sources._claude_probe_cached()
            self.assertEqual(probe.call_count, 2)

    def test_a_page_still_refreshing_is_not_asked_sooner(self):
        busy = quota_sources._unknown("claude", "Claude", 300, "读取 /usage 失败：" + quota_sources.cli_usage.CLAUDE_UNFINISHED)
        with patch.dict(quota_sources._CLAUDE_PROBE, clear=True), \
                patch("quota_sources._claude_probe", return_value=busy) as probe:
            quota_sources._claude_probe_cached()
            quota_sources._CLAUDE_PROBE["at"] -= 60
            quota_sources._claude_probe_cached()
            self.assertEqual(probe.call_count, 1)

    def test_failures_never_pause_a_source_that_has_figures(self):
        for figure, paused in ((82.0, False), (None, True)):
            scheduler, now = RefreshScheduler(("claude",), 0), 0
            item = QuotaSnapshot("claude", "Claude Code", 300, None, figure, None, 1.0, True, "读取 /usage 失败：x")
            for _ in range(6):
                scheduler.take_due(now)
                scheduler.completed("claude", item, now, 0.5)
                wait, now = scheduler.due["claude"] - now, scheduler.due["claude"]
            self.assertEqual(wait >= GIVE_UP["claude"], paused, figure)
            if not paused:
                self.assertLessEqual(wait, 300)

    def test_a_timeout_is_told_without_the_command(self):
        error = subprocess.TimeoutExpired([r"C:\Users\me\agy.EXE", "--log-file", r"C:\Temp\x.log"], 18.0)
        text = quota_sources.read_failure(error)
        self.assertEqual(text, "读取 /usage 失败：18 秒内未返回结果")
        codex = quota_sources.read_failure(TimeoutError("initialize timed out"), "读取")
        self.assertEqual(codex, "读取失败：客户端响应超时")
        for item in (text, codex):
            note = tray_icons.stale_note(QuotaSnapshot("gemini", "Gemini", None, None, 50, None, 1000.0, True, item), 1100.0)
            self.assertTrue(note.endswith("；读取超时"), note)
        self.assertEqual(quota_sources.read_failure(RuntimeError("RuntimeError: Claude Code 会话中途退出，稍后重试")),
                         "读取 /usage 失败：Claude Code 会话中途退出，稍后重试")
        self.assertIn("ValueError: bad", quota_sources.read_failure(ValueError("bad")))


class OutlookTests(unittest.TestCase):
    def test_a_year_plan_running_out_early_is_not_called_unused(self):
        now = 1_000_000_000.0
        reset = int(now + 273 * DAY)
        samples = [Sample(now - 6 * DAY + k * 6 * HOUR, 12.7 + k * 0.19, reset) for k in range(25)]     # 0.76 % a day
        result = forecast(samples, now, 100 - samples[-1].used, reset, 525600)
        self.assertTrue(result.before_reset)
        self.assertAlmostEqual((result.exhausts_at - now) / DAY, 109, delta=2)
        self.assertIn("近一周", result.text)
        flat = [Sample(s.at, 17.0, reset) for s in samples]
        self.assertEqual(forecast(flat, now, 83, reset, 525600).tone, "idle")
        # The same slow pace leaves a week nearly untouched.
        week = int(now + 3 * DAY)
        self.assertEqual(forecast([Sample(s.at, s.used, week) for s in samples], now, 83, week, 10080).tone, "idle")

    def test_mimos_pace_follows_the_console_of_the_last_week(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = MimoTracker(LocalLedger(Path(folder) / "ledger.json"), Path(folder) / "days.json")
            now = time.time()
            tracker.refresh(lambda: PlanStatus(400e9, 72e9, "Max", period_start=now - 92 * DAY, period_end=now + 273 * DAY,
                                               fetched_at=now))
            quiet = tracker.view(now)
            self.assertAlmostEqual(quiet.pace_daily, 72e9 / 92, delta=1e7)      # nothing else known: the whole period
            self.assertGreater(quiet.exhausts_at, quiet.period_end)
            for back in range(1, 20):
                day = (datetime.fromtimestamp(now) - timedelta(days=back)).strftime("%Y-%m-%d")
                tracker.day_open[day] = 72e9 - min(back, 7) * 3e9
            view = tracker.view(now)
            self.assertAlmostEqual(view.pace_daily, 3e9, delta=0.5e9)
            self.assertLess(view.exhausts_at, view.period_end)

    def test_the_outlook_holds_between_two_reads(self):
        now = 1_000_000_000.0
        reset = int(now + 2 * HOUR)
        slow = [Sample(now - 2 * HOUR + k * 600, 10 + k, reset) for k in range(10)]
        burst = [Sample(now - 1000 + k * 200, 25 + 9 * k, reset) for k in range(6)]
        texts = {forecast(slow + burst, now + age, 30, reset, 300).text[:8] for age in (0, 60, 130, 200)}
        self.assertEqual(texts, {"按近期较快用量估"})

    def test_the_overview_names_the_panels_time(self):
        now = 1_000_000_000.0
        reset = int(now + 2 * HOUR)
        with tempfile.TemporaryDirectory() as folder:
            history = QuotaHistory(Path(folder) / "h.json")
            for k in range(13):
                history.add("claude", now - 3 * HOUR + k * 900, 6 * k if k < 9 else 48 + 8 * (k - 8), reset)
            item = QuotaSnapshot("claude", "Claude Code", 300, 80, 20, reset, now, False, None)
            trend = settings_view.quota_trends({"claude": item}, history, {}, now)[0]
            panel = history.forecast_for(item, now)
        self.assertEqual((trend.exhausts_at, trend.before_reset), (panel.exhausts_at, panel.before_reset))
        self.assertTrue(trend.basis)


class TitleTests(PanelFixture, unittest.TestCase):
    def test_groks_only_window_shows_just_its_countdown(self):
        self.tray.agents = []
        now = time.time()
        self.tray.snapshots["grok"] = QuotaSnapshot("grok", "Grok", 10080, 21, 79, int(now + 5 * DAY + 11 * HOUR + 60), now, False, None)
        self.assertEqual([title for title, *_ in self.tray.panel("grok").header[5]], ["5天11小时"])


@unittest.skipUnless(sys.platform == "win32", "Explorer places the Windows tray icons")
class TrayOrderTests(unittest.TestCase):
    def test_icons_without_a_place_keep_their_sources(self):
        order = ["claude", "codex", "gemini", "grok", "mimo"]
        slots = [SimpleNamespace(icon_id=index) for index in range(5)]
        spots = dict(zip((3, 0, 4, 1, 2), range(5)))                     # Explorer's own layout
        tray = tray_slots.IconSlots()
        tray.slots, tray.icons, tray.letters = slots, dict(zip(order, slots)), dict.fromkeys(order, "x")
        tray.ui_lock, tray.order_checked_at, tray.hidden_slots = threading.RLock(), 0.0, 0
        tray.wanted_order, tray.build_menu, tray.update_icon = lambda: order, lambda _key: None, lambda *_args: None
        rect = lambda slot: (spots[slot.icon_id] * 24, 0, spots[slot.icon_id] * 24 + 24, 40)     # noqa: E731
        with patch.object(tray_slots.hover_details, "tray_visibility", return_value={}):
            with patch.object(tray_slots.hover_details, "icon_rect", side_effect=rect):
                self.assertTrue(tray.maybe_reorder(1000.0))
            right = dict(tray.icons)
            for lost in (None, (0, 0, 24, 40)):                         # no rectangle, or all on the ^ button
                with patch.object(tray_slots.hover_details, "icon_rect", return_value=lost):
                    self.assertFalse(tray.maybe_reorder(2000.0, force=True))
                self.assertEqual(tray.icons, right)
            with patch.object(tray_slots.hover_details, "icon_rect", side_effect=rect):
                self.assertFalse(tray.maybe_reorder(3000.0))            # back: still right


if __name__ == "__main__":
    unittest.main()
