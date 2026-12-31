"""Platform-neutral tests: forecast, refresh scheduling, detail card, quota parsing."""
import json
import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import quota_sources
from forecast import QuotaHistory, Sample, current_window, duration_text, forecast, history_curve, pace_bar, pace_text, time_left_share
from refresh_scheduler import DURATION_GAP, HOVER, ACTIVE, IDLE, RETRY, SETTLE, RefreshScheduler

HOUR = 3600


class TimeLeftTests(unittest.TestCase):
    """A quota bar: what is left of the quota against the window's time still left."""

    def test_the_share_of_the_window_still_ahead(self):
        now = 1_000_000.0
        self.assertAlmostEqual(time_left_share(now + 4 * 86400, 10080, now), 4 / 7)      # three days into the week
        self.assertAlmostEqual(time_left_share(now + 3600, 300, now), 0.2)
        self.assertEqual(time_left_share(now + 301 * 60, 300, now), 1.0)                 # reset times jitter a little

    def test_the_middle_of_a_bar_is_an_even_pace(self):
        self.assertEqual(pace_bar(50.0, 0.5), 0.5)
        self.assertAlmostEqual(pace_bar(35.0, 0.7), 0.25)     # ahead of the clock: the quota keeps up half the way
        self.assertAlmostEqual(pace_bar(65.0, 0.5), 0.75)     # 15 % to spare: half of the right side
        self.assertEqual(pace_bar(100.0, 0.5), 1.0)           # 30 % and more to spare: full
        self.assertEqual(pace_bar(0.0, 0.4), 0.0)
        self.assertGreater(pace_bar(1.0, 1.0), 0.0)           # any quota left still shows
        self.assertIsNone(pace_bar(None, 0.4))
        self.assertIsNone(pace_bar(30.0, None))               # reset unknown: nothing to compare with

    def test_the_pace_in_words(self):
        self.assertEqual(pace_text(65.0, 0.582), "宽裕 7%")
        self.assertEqual(pace_text(35.0, 0.582), "超前 23%")
        for remaining, share in ((50.2, 0.5), (0.0, 0.4), (None, 0.4), (30.0, None)):
            self.assertEqual(pace_text(remaining, share), "")

    def test_unknown_or_past_resets_say_nothing(self):
        now = 1_000_000.0
        for reset, minutes in ((None, 300), (now + 60, None), (now + 60, 0), (now, 300), (now - 60, 300)):
            self.assertIsNone(time_left_share(reset, minutes, now))


class ForecastTests(unittest.TestCase):
    def test_provider_history_clear_keeps_other_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            history = QuotaHistory(Path(folder) / "history.json")
            for name in ("gemini", "gemini:secondary", "codex"):
                history.add(name, 1000, 20, 9000)
            history.clear("gemini")
            self.assertEqual(history.samples("gemini"), [])
            self.assertEqual(history.samples("gemini:secondary"), [])
            self.assertEqual(len(history.samples("codex")), 1)

    def series(self, now, used_values, step=600, resets_at=None):
        start = now - step * (len(used_values) - 1)
        return [Sample(start + i * step, used, resets_at) for i, used in enumerate(used_values)]

    def test_steady_burn_predicts_exhaustion_before_reset(self):
        now = 1_000_000.0
        reset = int(now + 10 * HOUR)
        samples = self.series(now, [40, 45, 50, 55, 60], resets_at=reset)  # 30 %/h
        result = forecast(samples, now, 40, reset)
        self.assertAlmostEqual(result.rate_per_hour, 30, places=3)
        self.assertTrue(result.before_reset)
        self.assertAlmostEqual(result.exhausts_at - now, 80 * 60, delta=1)
        self.assertEqual(result.tone, "warn")
        self.assertIn("早于重置", result.text)

    def test_slow_burn_is_enough_until_reset(self):
        now = 1_000_000.0
        reset = int(now + 2 * HOUR)
        samples = self.series(now, [10, 11, 12], resets_at=reset)  # 6 %/h
        result = forecast(samples, now, 88, reset)
        self.assertFalse(result.before_reset)
        self.assertEqual(result.tone, "ok")
        self.assertIn("够用", result.text)

    def test_reset_inside_series_is_not_negative_usage(self):
        now = 1_000_000.0
        samples = self.series(now, [90, 95, 2, 6, 10])
        self.assertEqual([s.used for s in current_window(samples, None)], [2, 6, 10])
        self.assertGreater(forecast(samples, now, 90, None).rate_per_hour, 0)

    def test_other_reset_windows_are_ignored(self):
        now = 1_000_000.0
        old = self.series(now - 6 * HOUR, [10, 50, 90], resets_at=int(now - HOUR))
        new = self.series(now, [5, 5, 5], resets_at=int(now + 4 * HOUR))
        result = forecast(old + new, now, 95, int(now + 4 * HOUR))
        self.assertEqual(result.tone, "idle")

    def test_too_little_history_says_so(self):
        now = 1_000_000.0
        self.assertEqual(forecast([Sample(now - 60, 10, None), Sample(now, 12, None)], now, 88, None).tone, "unknown")
        self.assertEqual(forecast([], now, None, None).tone, "unknown")
        self.assertEqual(forecast([], now, 0, int(now + 60)).tone, "danger")

    def test_sustained_short_burst_predicts_before_ten_minutes(self):
        now = 1_000_000.0
        reset = int(now + 4 * HOUR)
        samples = self.series(now, [0, 4, 9, 15, 20], step=75, resets_at=reset)
        result = forecast(samples, now, 80, reset)
        self.assertTrue(result.before_reset)
        self.assertIn("近期较快用量", result.text)
        self.assertLess(result.exhausts_at - now, HOUR)
        # A single jump or an old burst cannot stand in for ongoing demand.
        self.assertEqual(forecast([samples[0], samples[-1]], now, 80, reset).tone, "unknown")
        self.assertEqual(forecast(samples, now + 5 * 60, 80, reset).tone, "unknown")

    def test_recent_acceleration_overrides_slow_long_term_pace(self):
        now = 1_000_000.0
        reset = int(now + 3 * HOUR)
        slow = self.series(now - 5 * 60, [10, 11, 12], step=30 * 60, resets_at=reset)
        burst = self.series(now, [12, 16, 22, 28], step=90, resets_at=reset)
        result = forecast(slow + burst, now, 72, reset)
        self.assertTrue(result.before_reset)
        self.assertIn("近期较快用量", result.text)

    def test_near_zero_spare_before_reset_is_warned_not_called_enough(self):
        now = 1_000_000.0
        reset = int(now + 10 * HOUR)
        samples = self.series(now, [50, 52, 54], step=HOUR, resets_at=reset)
        result = forecast(samples, now, 24, reset)
        self.assertEqual(result.tone, "warn")
        self.assertFalse(result.before_reset)
        self.assertIn("接近用尽", result.text)

    def test_duration_text_uses_days_for_weekly_windows(self):
        self.assertEqual(duration_text(2 * 86400 + 5 * 3600), "2 天")      # days only past a day
        self.assertEqual(duration_text(86400 + 3600), "1 天")
        self.assertEqual(duration_text(23 * 3600 + 50 * 60), "1 天")
        self.assertEqual(duration_text(3 * 3600 + 120), "3 小时")       # hours only from an hour up
        self.assertEqual(duration_text(3 * 3600 + 40 * 60), "4 小时")   # rounded to the nearest hour
        self.assertEqual(duration_text(35 * 60), "35 分钟")
        self.assertEqual(duration_text(20), "1 分钟")

    def test_history_records_fresh_reads_only_and_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            history = QuotaHistory(path)
            fresh = quota_sources.QuotaSnapshot("codex", "Codex", 300, 20, 80, 2_000_000, 1_000_000, False, None,
                                                10080, 30, 70, 2_500_000)
            stale = quota_sources.QuotaSnapshot("codex", "Codex", 300, 25, 75, 2_000_000, 1_000_100, True, "x")
            self.assertTrue(history.record(fresh))
            self.assertFalse(history.record(fresh))  # Same reading.
            self.assertFalse(history.record(stale))
            history.save()
            loaded = QuotaHistory(path)
            self.assertEqual(loaded.samples("codex"), [Sample(1_000_000, 20, 2_000_000)])
            self.assertEqual(loaded.samples("codex:secondary"), [Sample(1_000_000, 30, 2_500_000)])

    def test_history_is_written_at_most_once_a_minute_and_on_quitting(self):
        import forecast
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            history = QuotaHistory(path)
            self.assertFalse(history.save(now=0))                         # nothing new
            history.add("codex", 1000, 10, 5000)
            self.assertTrue(history.save(now=0))
            written = path.stat().st_mtime_ns
            for minute in range(1, 6):
                history.add("codex", 1000 + minute * 10, 10 + minute, 5000)
                self.assertFalse(history.save(now=minute))                  # within the minute: in memory
            self.assertEqual(path.stat().st_mtime_ns, written)
            self.assertTrue(history.save(now=forecast.HISTORY_SAVE_SECONDS))
            self.assertEqual(QuotaHistory(path).samples("codex")[-1].used, 15)
            history.add("codex", 2000, 30, 5000)
            self.assertTrue(history.save(force=True, now=forecast.HISTORY_SAVE_SECONDS + 1))   # quitting
            self.assertEqual(QuotaHistory(path).samples("codex")[-1].used, 30)
            history.clear("codex")
            self.assertTrue(history.save(force=True, now=forecast.HISTORY_SAVE_SECONDS + 2))
            self.assertEqual(QuotaHistory(path).samples("codex"), [])

    def test_claude_history_repairs_false_peak_with_unchanged_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            reset = 1200
            path.write_text('{"series":{"claude":[[1000,80,1200],[1060,30,1200],'
                            '[1120,30,1200],[1180,81,1200],[1240,0,19200]]}}', encoding="utf-8")
            history = QuotaHistory(path)
            self.assertEqual([row.used for row in history.samples("claude")], [80, 81, 0])
            fresh = QuotaHistory(Path(folder) / "fresh.json")
            fresh.add("claude", 1000, 80, reset)
            fresh.add("claude:secondary", 1000, 83, reset)
            self.assertFalse(fresh.add("claude", 1060, 30, reset))
            self.assertFalse(fresh.add("claude:secondary", 1060, 71, reset))
            self.assertEqual([row.used for row in fresh.samples("claude")], [80])
            self.assertEqual([row.used for row in fresh.samples("claude:secondary")], [83])
            self.assertTrue(fresh.add("claude", 1120, 4, reset))  # a real >=95% recovery is retained

    def test_reset_card_history_drops_returns_to_the_old_level(self):
        with tempfile.TemporaryDirectory() as folder:
            week = 500_000
            rows = [[1000, 95, week], [1100, 96, week], [1200, 0, week], [1300, 97, week], [1400, 1, week],
                    [1500, 95, week], [1600, 2, week], [1700, 3, week], [1800, 96, week], [1900, 4, week]]
            path = Path(folder) / "history.json"
            path.write_text(json.dumps({"series": {"claude:secondary": rows}}), encoding="utf-8")
            history = QuotaHistory(path)
            self.assertEqual([row.used for row in history.samples("claude:secondary")], [95, 96, 0, 1, 2, 3, 4])
            self.assertFalse(history.add("claude:secondary", 2000, 96, week))         # an idle session's old week
            self.assertTrue(history.add("claude:secondary", 2100, 5, week))
            self.assertTrue(history.add("claude", 2000, 40, 5000))                    # no early reset: a jump stays
            self.assertTrue(history.add("claude", 2100, 55, 5000))

    def test_confirmed_full_recovery_is_drawn_as_a_step(self):
        reset = 2_000_000
        points, steps = history_curve([Sample(1000, 80, reset), Sample(1060, 4, reset)], 900, 1100)
        self.assertIn((1060, 20.0), points)
        self.assertIn((1060, 96.0), points)
        self.assertTrue(steps)


class OutlookTests(unittest.TestCase):
    """One forecast line per source: the window running out first, else what is
    left at the next reset (forecast.outlook)."""
    NOW = 1_800_000_000.0

    def week(self, used_now, per_hour_day, burst=0.0, hours=30, reset_in=0.2 * 3600):
        """Weekly readings: an even day-long pace, plus a burst over the last three hours."""
        reset = int(self.NOW + reset_in)
        samples = [Sample(self.NOW - h * 3600, used_now - per_hour_day * h - (burst * (3 - h) if h < 3 else burst * 3), reset)
                   for h in range(hours, -1, -1)]
        samples[-1] = Sample(self.NOW, used_now, reset)
        return samples, reset

    def test_a_weekly_window_is_paced_by_the_whole_day_not_the_last_burst(self):
        samples, reset = self.week(used_now=90, per_hour_day=0.8, burst=1.5, reset_in=100 * 3600)
        weekly = forecast(samples, self.NOW, 10, reset, 10080)
        burst = forecast(samples, self.NOW, 10, reset)                     # the old three-hour pace
        self.assertIn("近一天的平均用量", weekly.text)
        self.assertGreater(weekly.exhausts_at, burst.exhausts_at)          # the burst ran the week out sooner
        self.assertAlmostEqual(weekly.rate_per_hour, (samples[-1].used - samples[-25].used) / 24, places=3)
        five_hour = forecast(samples[-4:], self.NOW, 10, reset, 300)
        self.assertNotIn("近一天", five_hour.text)                           # 5-hour windows keep the recent pace

    def test_the_line_names_the_next_reset_and_what_will_be_left(self):
        import forecast as module
        weekly_samples, weekly_reset = self.week(used_now=66, per_hour_day=1.4, reset_in=12 * 60)
        five_reset = int(self.NOW + 1.9 * 3600)
        five_samples = [Sample(self.NOW - 3600 * h, 63 - 19 * h, five_reset) for h in (2, 1.5, 1, 0.5, 0)]
        windows = [("5 小时", forecast(five_samples, self.NOW, 37, five_reset, 300), 37, five_reset, 300),
                   ("每周", forecast(weekly_samples, self.NOW, 34, weekly_reset, 10080), 34, weekly_reset, 10080)]
        text, tone = module.outlook(windows, self.NOW)
        # The weekly window resets first: lead with it, then the 5-hour window that will end nearly empty.
        self.assertTrue(text.startswith("每周额度 12 分钟后重置，预计剩 34%，可多用"), text)
        self.assertIn("；5 小时额度到重置时约剩", text)
        self.assertEqual(tone, "warn")
        self.assertEqual(text.count("预计"), 1)                               # one forecast, not one per window

    def test_a_window_running_out_before_its_reset_comes_first(self):
        import forecast as module
        reset_5h, reset_week = int(self.NOW + 75 * 60), int(self.NOW + 115 * 3600)
        five = forecast([Sample(self.NOW - 3600 * h, 75 - 30 * h, reset_5h) for h in (1, .5, 0)], self.NOW, 25, reset_5h, 300)
        week = forecast(self.week(90, 1.2, reset_in=115 * 3600)[0], self.NOW, 10, reset_week, 10080)
        text, tone = module.outlook([("5 小时", five, 25, reset_5h, 300), ("每周", week, 10, reset_week, 10080)], self.NOW)
        self.assertTrue(text.startswith("5 小时额度：") and "后用完" in text, text)
        self.assertEqual(tone, "danger")

    def test_single_window_and_quiet_cases(self):
        import forecast as module
        reset = int(self.NOW + 20 * 3600)
        flat = [Sample(self.NOW - 7200, 40, reset), Sample(self.NOW - 3600, 40, reset), Sample(self.NOW, 40, reset)]
        text, tone = module.outlook([("每周", forecast(flat, self.NOW, 60, reset, 10080), 60, reset, 10080)], self.NOW)
        self.assertEqual((text, tone), ("每周额度 20 小时后重置，预计剩 60%，可多用", "ok"))
        unknown = forecast([], self.NOW, 60, reset, 10080)
        self.assertEqual(module.outlook([("每周", unknown, 60, reset, 10080)], self.NOW), (unknown.text, "unknown"))
        self.assertEqual(module.outlook([], self.NOW), ("", "unknown"))


class SchedulerTests(unittest.TestCase):
    def test_inflight_explicit_requests_coalesce_and_survive_failure(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.request(["codex"], 2, "账号已切换")
        scheduler.request(None, 3)
        self.assertEqual(scheduler.take_due(3), [])
        scheduler.completed("codex", self.snapshot(error="timeout"), 4)
        self.assertEqual(scheduler.plan("codex", 4), (0, "账号已切换"))
        self.assertEqual(scheduler.take_due(4), ["codex"])
        scheduler.completed("codex", self.snapshot(), 6)
        self.assertEqual(scheduler.plan("codex", 6), (IDLE["codex"], "空闲"))

    def test_auto_events_respect_retry_and_stale_is_not_success(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.hover("codex", True, 4)
        scheduler.completed("codex", self.snapshot(error="timeout"), 5)
        scheduler.hover("codex", False, 6)
        scheduler.hover("codex", True, 7)
        scheduler.activity("codex", True, True, 8)
        self.assertEqual(scheduler.due["codex"], 35)
        scheduler.take_due(35)
        scheduler.completed("codex", SimpleNamespace(stale=True, error=None), 36)
        self.assertEqual(scheduler.plan("codex", 36), (60, "重试"))
        scheduler.request(None, 37)
        self.assertEqual(scheduler.take_due(37), ["codex"])

    def snapshot(self, error=None, resets_at=None, secondary=None):
        return SimpleNamespace(error=error, resets_at=resets_at, secondary_resets_at=secondary)

    def test_startup_reads_everything_once(self):
        scheduler = RefreshScheduler(("codex", "grok"), 100)
        self.assertEqual(scheduler.take_due(100), ["codex", "grok"])
        self.assertEqual(scheduler.take_due(100), [])  # Already running.

    def test_unchanged_gemini_readings_slow_the_idle_reads_until_something_moves(self):
        import refresh_scheduler
        quiet, after = refresh_scheduler.QUIET["gemini"], refresh_scheduler.QUIET_AFTER
        self.assertGreater(quiet, IDLE["gemini"])
        self.assertIsNone(refresh_scheduler.QUIET["codex"])
        scheduler = RefreshScheduler(("gemini",), 0)

        def read(now, left=99.9, pool=99.9):
            scheduler.take_due(now)
            scheduler.completed("gemini", SimpleNamespace(error=None, resets_at=None, secondary_resets_at=None,
                                                          remaining_percent=left, pools=[{"key": "argon", "remaining_percent": pool}]), now)
            return scheduler.due["gemini"] - now, scheduler.reason["gemini"]
        for index in range(after):
            self.assertEqual(read(index * 120), (IDLE["gemini"], "空闲"))
        self.assertEqual(read(after * 120, left=99.94), (quiet, "读数未变"))      # the same to a tenth
        self.assertEqual(read(2000, pool=80.0), (IDLE["gemini"], "空闲"))         # a pool moved: back at once
        for index in range(after + 1):                                             # 80 -> 99.9, then repeats
            read(3000 + index * 120)
        self.assertEqual(scheduler.reason["gemini"], "读数未变")
        self.assertTrue(scheduler.hover("gemini", True, 3500))                   # a look still reads now
        self.assertEqual(scheduler.due["gemini"], 3500)
        self.assertEqual(read(3500)[0], HOVER["gemini"])
        scheduler.hover("gemini", False, 3505)
        scheduler.activity("gemini", True, False, 3505)                          # at work: the active pace
        self.assertEqual(read(3510), (ACTIVE["gemini"], "使用中"))

    def test_quiet_and_battery_take_the_longer_wait(self):
        import refresh_scheduler
        quiet, saver = refresh_scheduler.QUIET["gemini"], refresh_scheduler.BATTERY_IDLE["gemini"]
        scheduler = RefreshScheduler(("gemini",), 0)
        snap = SimpleNamespace(error=None, resets_at=None, secondary_resets_at=None, remaining_percent=50.0)
        for index in range(refresh_scheduler.QUIET_AFTER + 1):
            scheduler.take_due(index * 120)
            scheduler.completed("gemini", snap, index * 120)
        scheduler.set_battery(True, 1000)
        scheduler.take_due(1000)
        scheduler.completed("gemini", snap, 1000)
        self.assertEqual((scheduler.due["gemini"] - 1000, scheduler.reason["gemini"]), (max(quiet, saver), "省电"))
        scheduler.set_battery(False, 1100)                    # mains again: the quiet pace, not the plain idle one
        self.assertEqual((scheduler.due["gemini"], scheduler.reason["gemini"]), (1000 + min(quiet, saver), "读数未变"))

    def test_idle_providers_wait_long_and_grok_longest(self):
        scheduler = RefreshScheduler(("codex", "grok"), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(), 0)
        scheduler.completed("grok", self.snapshot(), 0)
        self.assertEqual(scheduler.due["codex"], IDLE["codex"])
        self.assertEqual(scheduler.due["grok"], IDLE["grok"])
        self.assertGreater(IDLE["grok"], IDLE["codex"])

    def test_finished_generation_refreshes_after_settle_delay(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(), 0)
        scheduler.activity("codex", True, False, 10)
        self.assertGreaterEqual(scheduler.due["codex"], ACTIVE["codex"])  # No refresh storm on start.
        self.assertTrue(scheduler.activity("codex", False, False, 30))
        self.assertEqual(scheduler.due["codex"], 30 + SETTLE["codex"])

    def test_continuous_use_refreshes_at_active_interval(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(), 990)
        scheduler.activity("codex", True, False, 1000)
        first = 1000 + ACTIVE["codex"]
        self.assertEqual(scheduler.due["codex"], first)  # One active interval into use, not instantly.
        scheduler.take_due(first)
        scheduler.completed("codex", self.snapshot(), first)
        self.assertEqual(scheduler.due["codex"], first + ACTIVE["codex"])

    def test_hover_is_fastest_then_active_then_idle_for_every_source(self):
        for provider in IDLE:
            with self.subTest(provider=provider):
                self.assertLess(HOVER[provider], ACTIVE[provider])
                self.assertLess(ACTIVE[provider], IDLE[provider])
        self.assertEqual(max(IDLE, key=IDLE.get), "grok")        # its reader opens a whole CLI session

    def test_every_hover_reads_now_then_at_the_hover_interval(self):
        from refresh_scheduler import HOVER_REPEAT
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(), 100)
        self.assertEqual(scheduler.due["codex"], 100 + IDLE["codex"])
        self.assertTrue(scheduler.hover("codex", True, 104))        # read 4 s ago, but a new hover: read now
        self.assertEqual((scheduler.due["codex"], scheduler.reason["codex"]), (104, "悬停"))
        scheduler.take_due(104)
        scheduler.completed("codex", self.snapshot(), 105)
        self.assertEqual(scheduler.due["codex"], 105 + HOVER["codex"])       # then the hover cadence
        scheduler.hover("codex", False, 106)
        self.assertTrue(scheduler.hover("codex", True, 106.5))     # out and back at once: the same look,
        self.assertEqual(scheduler.due["codex"], 105 + HOVER_REPEAT)        # read again only after a moment
        scheduler.take_due(108)
        scheduler.hover("codex", False, 109)
        self.assertFalse(scheduler.hover("codex", True, 112))      # comes back while that read runs
        scheduler.completed("codex", self.snapshot(), 113)
        self.assertEqual((scheduler.due["codex"], scheduler.reason["codex"]), (113, "悬停"))   # one more after it
        scheduler.take_due(113)
        scheduler.hover("codex", False, 114)
        scheduler.completed("codex", self.snapshot(), 115)          # pointer gone: back to the idle cadence
        self.assertEqual(scheduler.due["codex"], 115 + IDLE["codex"])
        scheduler.hover("codex", False, 503)
        scheduler.activity("codex", True, False, 503)
        scheduler.take_due(scheduler.due["codex"])
        scheduler.completed("codex", self.snapshot(), 600)
        self.assertEqual((scheduler.due["codex"], scheduler.reason["codex"]), (600 + ACTIVE["codex"], "使用中"))

    def test_a_slow_read_is_not_repeated_back_to_back(self):
        scheduler = RefreshScheduler(("grok",), 0)
        scheduler.hover("grok", True, 0)
        scheduler.take_due(0)
        scheduler.completed("grok", self.snapshot(), 40, duration=35)      # a whole Grok CLI session
        self.assertEqual(scheduler.due["grok"], 40 + max(HOVER["grok"], DURATION_GAP * 35))

    def test_hover_speeds_up_a_used_up_quota_but_not_an_account_without_one(self):
        scheduler = RefreshScheduler(("grok",), 0)
        scheduler.take_due(0)
        used_up = SimpleNamespace(error=None, remaining_percent=0, resets_at=3 * 86400, secondary_remaining_percent=None,
                                  secondary_resets_at=None, window_minutes=10080, secondary_window_minutes=None)
        scheduler.completed("grok", used_up, 0)
        self.assertGreater(scheduler.due["grok"], IDLE["grok"])        # far from the reset: parked
        later = HOVER["grok"] + 10
        scheduler.hover("grok", True, later)
        self.assertEqual(scheduler.due["grok"], later)
        scheduler.take_due(later)
        scheduler.completed("grok", used_up, later + 20)
        self.assertEqual(scheduler.due["grok"], later + 20 + HOVER["grok"])
        dormant = RefreshScheduler(("claude",), 0)
        dormant.take_due(0)
        dormant.completed("claude", self.snapshot(error="未找到订阅额度"), 0)
        self.assertFalse(dormant.hover("claude", True, 100))

    def test_reset_time_pulls_refresh_forward(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(resets_at=120, secondary=90), 0)
        self.assertEqual(scheduler.due["codex"], 95)
        self.assertIn("额度重置", scheduler.describe("codex", 0))

    def test_failures_back_off(self):
        scheduler = RefreshScheduler(("codex",), 0)
        delays = []
        now = 0
        for _ in range(6):
            scheduler.take_due(now)
            scheduler.completed("codex", self.snapshot(error="x"), now)
            delays.append(scheduler.due["codex"] - now)
            now = scheduler.due["codex"]
        # Retries back off, but never wait longer than the idle interval.
        self.assertEqual(delays[:4], [min(delay, IDLE["codex"]) for delay in RETRY])
        self.assertEqual(delays[-1], min(RETRY[-1], IDLE["codex"]))

    def test_exhausted_grok_waits_then_polls_near_reset(self):
        from refresh_scheduler import EXHAUSTED, NEAR_RESET
        scheduler = RefreshScheduler(("grok",), 0)
        lead, poll = NEAR_RESET["grok"]
        reset = 400_000
        empty = self.snapshot(resets_at=reset)
        empty.remaining_percent, empty.window_minutes = 0.0, 10080

        def read(now):
            scheduler.take_due(now)
            scheduler.completed("grok", empty, now)
            return scheduler.due["grok"] - now, scheduler.reason["grok"]

        self.assertEqual(read(0), (EXHAUSTED["grok"], "额度用尽"))
        self.assertEqual(read(reset - lead - 600), (600, "额度用尽"))           # wakes exactly at the lead
        self.assertEqual(read(reset - lead), (poll, "临近重置"))
        self.assertEqual(read(reset - 400), (100, "临近重置"))                  # lands on the final 5 minutes
        self.assertEqual(read(reset - 200), (60, "临近重置"))
        # The reset time passed but the CLI still says used up: keep checking.
        self.assertEqual(read(reset + 30), (60, "等待重置生效"))
        self.assertEqual(read(reset + 1200), (poll, "等待重置生效"))
        self.assertEqual(read(reset + 7200), (IDLE["grok"], "等待重置生效"))

    def test_exhausted_with_unknown_or_implausible_reset_is_not_parked_for_hours(self):
        scheduler = RefreshScheduler(("grok",), 0)
        for reset in (None, 400 * 86400):
            empty = self.snapshot(resets_at=reset)
            empty.remaining_percent, empty.window_minutes = 0.0, 10080
            scheduler.take_due(0)
            scheduler.completed("grok", empty, 0)
            self.assertEqual(scheduler.due["grok"], IDLE["grok"])

    def test_reset_date_that_just_passed_is_not_moved_to_next_year(self):
        from datetime import datetime
        from cli_usage import parse_reset
        # A December date read in January is handled separately from a
        # date earlier in the same year. Exercise both on every CI run.
        ordinary = datetime(2026, 6, 15, 12)
        january = datetime(2027, 1, 1, 1)
        for now, expected in (
                (ordinary, datetime(2026, 6, 15, 10)),
                (ordinary, datetime(2026, 6, 17, 12)),
                (ordinary, datetime(2027, 6, 5, 12)),
                (datetime(2026, 12, 31, 12), datetime(2027, 1, 2, 12)),
                (january, datetime(2026, 12, 31, 23)),
                (january, datetime(2026, 12, 22, 1))):
            text = f"Weekly limit: 100%\nNext reset: {expected:%B} {expected.day}, {expected:%H:%M}"
            with self.subTest(now=now, text=text), patch("cli_usage.datetime", wraps=datetime) as clock, \
                    patch("cli_usage.time.time", return_value=now.timestamp()):
                clock.now.return_value = now
                self.assertEqual(parse_reset(text), int(expected.timestamp()), text)

    def test_codex_used_up_keeps_normal_cadence_then_fast_after_reset(self):
        scheduler = RefreshScheduler(("codex",), 0)
        empty = self.snapshot(resets_at=10_000)
        empty.remaining_percent, empty.window_minutes = 0.0, 300
        scheduler.take_due(0)
        scheduler.completed("codex", empty, 0)
        self.assertEqual(scheduler.due["codex"], IDLE["codex"])
        scheduler.take_due(10_010)
        scheduler.completed("codex", empty, 10_010)
        self.assertEqual(scheduler.due["codex"], 10_070)

    def test_claude_without_subscription_is_checked_rarely_and_ignores_activity(self):
        from refresh_scheduler import GIVE_UP
        scheduler = RefreshScheduler(("claude",), 0)
        scheduler.take_due(0)
        scheduler.completed("claude", self.snapshot(error="读取 /usage 失败：ValueError: Claude /usage 未找到订阅额度（API Key 计费账号没有 5 小时/每周额度）"), 0)
        self.assertEqual(scheduler.due["claude"], GIVE_UP["claude"])
        self.assertFalse(scheduler.activity("claude", True, False, 10))
        self.assertFalse(scheduler.activity("claude", False, True, 20))
        self.assertEqual(scheduler.due["claude"], GIVE_UP["claude"])
        scheduler.request(["claude"], 30)
        self.assertEqual(scheduler.due["claude"], 30)

    def test_claude_repeated_failures_give_up(self):
        from refresh_scheduler import GIVE_UP
        scheduler = RefreshScheduler(("claude",), 0)
        now = 0
        for _ in range(4):
            scheduler.take_due(now)
            scheduler.completed("claude", self.snapshot(error="timeout"), now)
            now = scheduler.due["claude"]
        self.assertEqual(scheduler.reason["claude"], "多次失败")
        self.assertGreaterEqual(scheduler.due["claude"] - now + (now - scheduler.last_done["claude"]), GIVE_UP["claude"])

    def test_manual_and_wake_requests_are_immediate_and_sleep_is_bounded(self):
        scheduler = RefreshScheduler(("codex",), 0)
        scheduler.take_due(0)
        scheduler.completed("codex", self.snapshot(), 0)
        self.assertLessEqual(scheduler.next_wake(0), 30)
        scheduler.request(None, 50)
        self.assertEqual(scheduler.take_due(50), ["codex"])
        self.assertEqual(scheduler.due["codex"], math.inf)


class QuotaParsingTests(unittest.TestCase):
    def test_codex_secondary_window_is_read_and_binding(self):
        snapshot = quota_sources.parse_codex_rate_limits({
            "primary": {"usedPercent": 13, "windowDurationMins": 300, "resetsAt": 1_800_000_000},
            "secondary": {"usedPercent": 71, "windowDurationMins": 10080, "resetsAt": 1_800_400_000},
        })
        self.assertEqual(snapshot.remaining_percent, 87)
        self.assertEqual(snapshot.secondary_remaining_percent, 29)
        self.assertEqual(snapshot.secondary_window_minutes, 10080)
        self.assertEqual(snapshot.display_remaining, 29)

    def test_codex_without_secondary_still_works(self):
        snapshot = quota_sources.parse_codex_rate_limits({"primary": {"usedPercent": 40}})
        self.assertIsNone(snapshot.secondary_remaining_percent)
        self.assertEqual(snapshot.display_remaining, 60)

    def test_collect_runs_providers_in_parallel_and_keeps_last_good(self):
        def slow(name, error=None):
            def read():
                time.sleep(0.3)
                return quota_sources._unknown(name, name, 300, error) if error else quota_sources.QuotaSnapshot(
                    name, name, 300, 10, 90, None, time.time(), False, None)
            return read
        old = quota_sources.QuotaSnapshot("grok", "Grok", 10080, 30, 70, None, 1.0, False, None)
        originals = quota_sources.get_codex_quota, quota_sources.get_grok_quota, quota_sources.get_gemini_quota
        quota_sources.get_codex_quota = slow("codex")
        quota_sources.get_grok_quota = slow("grok", "boom")
        quota_sources.get_gemini_quota = slow("gemini")
        try:
            started = time.monotonic()
            with patch.object(quota_sources.providers, "enabled_keys", return_value=["codex", "grok", "gemini"]):
                result = quota_sources.collect_all({"grok": old})
            elapsed = time.monotonic() - started
        finally:
            quota_sources.get_codex_quota, quota_sources.get_grok_quota, quota_sources.get_gemini_quota = originals
        self.assertLess(elapsed, 0.8)
        self.assertEqual(result["grok"].remaining_percent, 70)
        self.assertTrue(result["grok"].stale)
        self.assertEqual(result["codex"].remaining_percent, 90)


if __name__ == "__main__":
    unittest.main()
