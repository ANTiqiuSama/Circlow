"""Tray logic shared by the Windows and Mac engines. Keep native UI imports out."""
import threading
from types import SimpleNamespace
import time
import unittest
from unittest.mock import ANY, Mock, call, patch
import agent_panel
import tray_app
from tray_app import QuotaTray, reset_countdown, startup_command
from refresh_scheduler import RefreshScheduler
from quota_sources import QuotaSnapshot


class RefreshCadenceTests(unittest.TestCase):
    def tray(self):
        from refresh_scheduler import RefreshScheduler
        tray = QuotaTray.__new__(QuotaTray)
        tray.scheduler = RefreshScheduler(("codex", "grok"), 0)
        tray.scheduler.take_due(0)
        for provider in ("codex", "grok"):
            tray.scheduler.completed(provider, SimpleNamespace(error=None, resets_at=None, secondary_resets_at=None), 0)
        tray.icons = {"codex": SimpleNamespace(details_visible=False, hover_open=True),
                      "grok": SimpleNamespace(details_visible=False, hover_open=False)}
        tray.performance = {"providers": {"codex": {}, "grok": {}}}
        tray.agents = [{"provider": "grok", "live": True}]
        tray.snapshots = {"codex": object(), "grok": object()}
        tray.last_samples = {}
        tray.wake = threading.Event()
        return tray

    def test_pointer_on_an_icon_or_panel_sets_the_hover_cadence_and_live_agents_count_as_use(self):
        tray = self.tray()
        tray.feed_scheduler(tray.performance, 100)
        self.assertTrue(tray.scheduler.hovered["codex"])
        self.assertEqual((tray.scheduler.due["codex"], tray.scheduler.reason["codex"]), (100, "悬停"))
        self.assertTrue(tray.scheduler.active["grok"])            # a live grok agent, not only generation
        self.assertTrue(tray.scheduler.hovered["grok"])           # in use, so its curve is in the open panel
        self.assertEqual(tray_app.quota_sources.WATCHED, {"codex", "grok"})
        self.assertEqual(tray_app.quota_sources.HOVER_STARTED["codex"], 100)     # when this look began
        self.assertTrue(tray.wake.is_set())
        tray.icons["codex"].hover_open, tray.icons["grok"].details_visible = False, True   # panel open on Grok
        tray.feed_scheduler(tray.performance, 200)
        self.assertEqual((tray.scheduler.hovered["codex"], tray.scheduler.hovered["grok"]), (False, True))

    def test_a_failing_read_never_leaves_its_source_stuck_running(self):
        tray = self.tray()
        tray.scheduler.request(["grok"], 50)
        self.assertEqual(tray.scheduler.take_due(50), ["grok"])
        with patch.object(tray, "refresh_providers", side_effect=RuntimeError("boom")):
            tray.refresh_one("grok")
        self.assertNotIn("grok", tray.scheduler.running)
        self.assertEqual(tray.scheduler.failures["grok"], 1)
        self.assertTrue(tray.wake.is_set())


class CodexLocalLimitTests(unittest.TestCase):
    def test_late_header_cannot_undo_usage_or_hide_limit_hit(self):
        tray = QuotaTray.__new__(QuotaTray)
        shown = QuotaSnapshot("codex", "Codex", 300, 72, 28, 5000, 100, False, None, 10080, 27, 73, 9000)
        tray.snapshots = {"codex": shown}
        tray.history, tray.update_ui, tray.announce_resets = Mock(), Mock(), Mock()
        tray.scheduler, tray.wake = Mock(), threading.Event()
        limits = {"primary": {"used_percent": 63, "window_minutes": 300, "resets_at": 5001}}
        tray.tps_monitor = SimpleNamespace(codex_rate_limits=(102, limits), codex_limit_hit_at=102)
        tray.update_codex_locally(103)
        self.assertIs(tray.snapshots["codex"], shown)
        tray.history.record.assert_not_called()
        tray.announce_resets.assert_not_called()
        tray.scheduler.request.assert_called_once_with(["codex"], 106, "额度用尽")
        limits["secondary"] = {"used_percent": 28, "window_minutes": 10080, "resets_at": 9000}
        tray.tps_monitor.codex_rate_limits = (104, limits)
        tray.update_codex_locally(105)
        latest = tray.snapshots["codex"]
        self.assertEqual((latest.remaining_percent, latest.secondary_remaining_percent), (28, 72))
        tray.history.record.assert_called_once_with(latest)

    def test_codex_guard_allows_real_changes_and_expires(self):
        from dataclasses import replace
        tray = QuotaTray.__new__(QuotaTray)
        shown = QuotaSnapshot("codex", "Codex", 300, 72, 28, 5000, 100, False, None, 10080, 27, 73, 9000, account="me")
        for source, fields, expected in [
                ("sync:mac", {}, False), ("refresh", {}, True),
                ("session record", {"updated_at": 119}, False),
                ("session record", {"updated_at": 221}, True),
                ("session record", {"updated_at": 160, "resets_at": 4000,
                                    "used_percent": 100, "remaining_percent": 0}, False),
                ("sync:mac", {"updated_at": 170, "secondary_resets_at": 7000}, False),
                ("session record", {"resets_at": 9000}, True),
                ("sync:mac", {"account": "other"}, True)]:
            tray.snapshots = {"codex": shown}
            fresh = replace(shown, used_percent=0, remaining_percent=100, updated_at=102)
            self.assertEqual(tray.accept_snapshot("codex", replace(fresh, **fields), source), expected)
        tray.snapshots = {"codex": shown}
        fresh = replace(shown, used_percent=75, remaining_percent=25, updated_at=103,
                        secondary_remaining_percent=80, secondary_used_percent=20)
        self.assertTrue(tray.accept_snapshot("codex", fresh, "session record"))
        self.assertEqual((fresh.remaining_percent, fresh.secondary_remaining_percent), (25, 73))

    def test_status_line_behind_the_shown_quota_is_ignored_on_the_tps_loop(self):
        now = time.time()
        old = QuotaSnapshot("claude", "Claude Code", 300, 80, 20, int(now + 3600), now - 60,
                            False, None, 10080, 83, 17, int(now + 7200))
        behind = QuotaSnapshot("claude", "Claude Code", 300, 30, 70, old.resets_at, now,
                               False, None, 10080, 71, 29, old.secondary_resets_at)    # an idle session's old figure
        ahead = QuotaSnapshot("claude", "Claude Code", 300, 82, 18, old.resets_at, now + 2,
                              False, None, 10080, 84, 16, old.secondary_resets_at)
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"claude": old}
        tray.history = None
        with patch("claude_status.latest", return_value={"updated_at": now, "observed_at": now}), \
                patch.object(tray_app, "get_claude_quota") as usage, \
                patch.object(tray_app.quota_sources, "native_claude_quota", return_value=behind):
            tray.update_claude_locally(now)
            self.assertIs(tray.snapshots["claude"], old)                     # not taken, not marked doubtful
            with patch.object(tray_app.quota_sources, "native_claude_quota", return_value=ahead), \
                    patch("claude_status.latest", return_value={"updated_at": now + 2, "observed_at": now + 2}):
                tray.update_claude_locally(now + 2)
        usage.assert_not_called()                                            # never the 7 s /usage on this loop
        self.assertEqual(tray.snapshots["claude"].remaining_percent, 18)

    def test_claude_reset_notice_requires_at_least_ninety_five_percent_remaining(self):
        now = time.time()
        old = QuotaSnapshot("claude", "Claude Code", 300, 80, 20, int(now + 3600), now - 60,
                            False, None, 10080, 83, 17, int(now + 7200))
        partial = QuotaSnapshot("claude", "Claude Code", 300, 30, 70, int(now + 5 * 3600), now,
                                False, None, 10080, 71, 29, int(now + 7 * 86400))
        self.assertEqual(tray_app.reset_changes(old, partial, now), [])
        full = QuotaSnapshot("claude", "Claude Code", 300, 3, 97, int(now + 5 * 3600), now,
                             False, None, 10080, 83, 17, int(now + 7200))
        self.assertEqual(len(tray_app.reset_changes(old, full, now)), 1)

    def test_session_record_replaces_older_snapshot_and_limit_error_requests_refresh(self):
        tray = QuotaTray.__new__(QuotaTray)
        old = QuotaSnapshot("codex", "Codex", 300, 20.0, 80.0, 5000, 100.0, False, None)
        tray.snapshots = {"codex": old}
        tray.history = None
        tray.update_ui = Mock()
        tray.scheduler = Mock()
        tray.wake = threading.Event()
        limits = {"primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": 9000}}
        tray.tps_monitor = SimpleNamespace(codex_rate_limits=(200.0, limits), codex_limit_hit_at=0.0)
        tray.update_codex_locally(200.0 + 6 * 3600 + 1)
        self.assertIs(tray.snapshots["codex"], old)   # records older than 6 hours are ignored
        tray.update_codex_locally(201.0)
        self.assertEqual(tray.snapshots["codex"].remaining_percent, 0.0)
        tray.update_ui.assert_called_once()
        tray.update_codex_locally(202.0)              # same record: no second update
        tray.update_ui.assert_called_once()
        tray.scheduler.request.assert_not_called()
        tray.tps_monitor.codex_limit_hit_at = 205.0
        tray.update_codex_locally(206.0)
        tray.scheduler.request.assert_called_once_with(["codex"], 209.0, "额度用尽")
        self.assertTrue(tray.wake.is_set())
        tray.update_codex_locally(207.0)
        tray.scheduler.request.assert_called_once()


class PanelFixture:
    def setUp(self):
        import tempfile
        from pathlib import Path
        import agent_tasks
        # The machine may have no providers installed or enable just one.
        providers = {spec.key: spec.letter for spec in tray_app.provider_registry.SPECS}
        enabled = patch.object(tray_app, "PROVIDERS", providers)
        enabled.start()
        self.addCleanup(enabled.stop)
        self.folder = tempfile.TemporaryDirectory()
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {provider: tray_app.placeholder(provider) for provider in providers}
        tray.performance = {"providers": {provider: {"label": provider, "display_tps": 42.0} for provider in providers}}
        tray.agent_groups = agent_tasks.AgentGroups(Path(self.folder.name) / "groups.json")
        tray.summarizer = agent_tasks.Summarizer(None)
        tray.clusters = {}
        tray.tps_monitor = SimpleNamespace(schedules=[{"key": "Codex:日报", "title": "日报", "prompt": "整理今日日报", "last_at": 0.0, "next_at": 0.0}])

        def agent(key, provider, live=True, parent="", schedule=""):
            return {"key": key, "provider": provider, "source": "", "model": "", "title": f"任务{key}", "thread_title": "",
                    "request": "", "doing": "运行测试", "live": live, "at": 1.0, "parent": parent, "role": "", "folder": "",
                    "tps": None, "schedule": schedule}
        tray.agents = [agent("g1", "grok"), agent("c1", "codex"), agent("c2", "codex", parent="c1"), agent("c3", "codex", live=False),
                       agent("s1", "codex", schedule="origin:巡检")]
        self.tray = tray

    def tearDown(self):
        self.folder.cleanup()


class AgentPanelTests(PanelFixture, unittest.TestCase):
    def test_burn_chart_prefers_five_hour_even_when_weekly_is_more_urgent(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        history = QuotaHistory(Path(self.folder.name) / "burn.json")
        five_reset, week_reset = int(now + 2 * 3600), int(now + 4 * 86400)
        for index in range(13):                          # one reading every 10 minutes for 2 hours
            at = now - 7200 + index * 600
            history.add("codex", at, 10 + index, five_reset)                 # 5 h: slow, 78 % left
            history.add("codex:secondary", at, 60 + 2.5 * index, week_reset)  # weekly: fast, 10 % left
        snapshot = QuotaSnapshot("codex", "Codex", 300, 22, 78, five_reset, now, False, None, 10080, 90, 10, week_reset)
        self.tray.snapshots["codex"], self.tray.history = snapshot, history
        chart = self.tray.burn_chart("codex", now)
        self.assertEqual([(s.label, s.slot) for s in chart.series], [("Codex · 5 小时", 0)])
        primary = chart.series[0]
        self.assertAlmostEqual(primary.points[-1][1], 78, delta=0.01)
        self.assertAlmostEqual(primary.rate, 6.0, delta=0.5)
        self.assertEqual(agent_panel.burn_points(primary, chart)[0][0][0], chart.start)   # enters at the left edge
        self.assertGreater(chart.end, now)                                   # room for the projection
        self.assertLess(chart.end, week_reset)                               # not squeezed into a week-long axis
        self.assertNotIn('每周', primary.label)
        self.tray.history = None
        self.assertIsNone(self.tray.burn_chart("codex", now))

    def test_chart_shows_the_live_window_from_its_start_without_zooming_out_to_far_forecasts(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        reset = int(now+3*3600)
        history = QuotaHistory(Path(self.folder.name) / 'recent-axis.json')
        for age, used in ((86400,1),(2400,10),(1200,11),(0,12)):
            history.add('codex',now-age,used,reset)
        self.tray.history = history
        self.tray.snapshots['codex'] = QuotaSnapshot('codex','Codex',300,12,88,reset,now,False,None)
        chart = self.tray.burn_chart('codex',now)
        points = chart.series[0].points
        begun = reset - 5 * 3600                                            # this 5-hour window began 2 h ago
        self.assertEqual(points[0], (round(begun, 1), 100.0))               # unused at its start: the curve begins there
        self.assertEqual([round(now - t) for t, _ in points[1:]], [2400, 1200, 0])   # every reading in the window stays
        self.assertGreaterEqual(chart.start, begun - 0.1)                   # yesterday's reading is another window
        self.assertLessEqual(chart.end, now + 0.6 * (now - begun) + 1)      # projection stays scaled to that span
        self.assertEqual(points[-1][1], 88)

    def test_chart_keeps_the_curve_from_before_a_reset_and_a_restart(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        old_reset, new_reset = int(now - 3600), int(now + 4 * 3600 + 1200)   # reset an hour ago; used again 40 min ago
        path = Path(self.folder.name) / 'across-reset.json'
        history = QuotaHistory(path)
        for ago, used in ((270 * 60, 20), (260 * 60, 45), (250 * 60, 70)):    # heavy use 4 h ago
            history.add('claude', now - ago, used, old_reset)
        for ago, used in ((1800, 1), (0, 2)):                                    # barely used since the reset
            history.add('claude', now - ago, used, new_reset)
        history.save()
        self.tray.history = QuotaHistory(path)                                  # as after a restart
        self.tray.snapshots['claude'] = QuotaSnapshot('claude', 'Claude Code', 300, 2, 98, new_reset, now, False, None)
        self.tray.performance['providers']['claude'] = {'active_sessions': 1}
        chart = self.tray.burn_chart('claude', now)
        points = next(s for s in chart.series if s.label.startswith('Claude')).points
        self.assertEqual([(round((now - t) / 60), r) for t, r in points],      # (minutes ago, % left)
                         [(270, 80), (260, 55), (250, 30),                       # the earlier window, as recorded
                          (60, 30), (60, 100),                                   # its reset steps back up to 100 %
                          (40, 100),                                             # the new window began unused
                          (30, 99), (0, 98)])
        self.assertEqual(chart.now - chart.start, 5 * 3600)                    # little use lately: the long view

    def test_chart_zooms_to_how_fast_quota_drops(self):
        now = 1_800_000_000.0

        def drops(every, step, minutes, start=50.0):
            count = int(minutes * 60 / every)
            return [(now - (count - index) * every, start - step * index) for index in range(count + 1)]
        self.assertEqual(agent_panel.burn_span([drops(30, 1, 10)], now), 10)           # 2 %/min: the close-up
        self.assertEqual(agent_panel.burn_span([drops(300, 1, 120)], now), 30)         # 1 % per 5 min
        self.assertEqual(agent_panel.burn_span([drops(1800, 1, 240)], now), 120)       # 1 % per half hour
        idle = [(now - 1200 + 60 * index, 70.0) for index in range(21)]
        self.assertEqual(agent_panel.burn_span([idle], now), 30)                       # no use: all 20 min of it
        self.assertEqual(agent_panel.burn_span([idle, drops(30, 1, 10)], now), 10)     # the busiest source decides
        reset = [(now - 600, 20.0), (now - 300, 100.0), (now - 60, 100.0)]
        self.assertEqual(agent_panel.burn_span([reset], now), 10)                      # a reset is not use
        steady = drops(150, 1, 30)                                                     # 2 % per 5 min, 4 per 10
        self.assertEqual(agent_panel.burn_span([steady], now), 10)
        self.assertEqual(agent_panel.burn_span([steady], now, previous=30), 30)        # neighbour on screen: kept
        self.assertEqual(agent_panel.burn_span([steady], now, previous=120), 10)       # two steps off: moves

    def test_chart_clock_labels_are_round_times_before_now(self):
        now = time.mktime((2026, 11, 1, 14, 8, 20, 0, 0, -1))
        Chart = agent_panel.BurnChart
        clock = lambda chart: [time.strftime('%H:%M', time.localtime(t)) for t in agent_panel.burn_time_ticks(chart)]  # noqa: E731
        self.assertEqual(clock(Chart(now - 1800, now + 450, now, ())), ['13:40', '13:45', '13:50', '13:55', '14:00', '14:05'])
        self.assertEqual(clock(Chart(now - 18000, now + 4500, now, ())), ['10:00', '11:00', '12:00', '13:00'])   # 14:00 would crowd "now"
        self.assertEqual(clock(Chart(now - 600, now + 150, now, ())), ['14:00', '14:02', '14:04', '14:06'])  # 14:08 is "now"

    def test_hover_zooms_at_once_then_out_to_two_hours_and_five(self):
        now = 1_800_000_000.0
        close = agent_panel.BurnChart(now - 600, now + 150, now, ())
        span = lambda rested: round((agent_panel.burn_dwell(close, rested).now - agent_panel.burn_dwell(close, rested).start) / 60, 2)  # noqa: E731
        (to_30, delay1, ease1), (to_2h, delay2, ease2), (to_5h, delay3, ease3) = agent_panel.BURN_DWELL_BEATS
        self.assertEqual((to_30, delay1, to_2h, to_5h), (30, 0.0, 120, 300))
        at_30 = delay1 + ease1
        at_2h = at_30 + delay2 + ease2
        at_5h = at_2h + delay3 + ease3
        middle = lambda origin, target: round(origin * (target / origin) ** 0.5, 2)  # noqa: E731
        self.assertEqual(span(0), 10)                                        # opens on the close-up
        self.assertEqual(span(ease1 / 2), middle(10, 30))                    # and is already moving: no lead-in wait
        self.assertEqual(span(at_30), 30)
        self.assertEqual(span(at_30 + delay2), 30)                           # holds there through the rest
        self.assertEqual(span(at_30 + delay2 + ease2 / 2), middle(30, 120))
        self.assertEqual(span(at_2h), 120)
        self.assertEqual(span(at_2h + delay3), 120)                          # holds 2 h, then the second zoom
        self.assertEqual(span(at_2h + delay3 + ease3 / 2), middle(120, 300))
        self.assertEqual(span(at_5h), 300)
        self.assertEqual(span(60), 300)
        for start, ease in ((delay1, ease1), (at_30 + delay2, ease2), (at_2h + delay3, ease3)):
            steps = [span(start + ease * i / 40) for i in range(41)]
            self.assertEqual(steps, sorted(steps))                           # only ever widens
            ratios = [b / a for a, b in zip(steps, steps[1:])]
            self.assertLess(ratios[0], ratios[20])                           # starts gently...
            self.assertLess(ratios[-1], ratios[20])                          # ...and settles gently
            self.assertLess(ratios[1] - ratios[0], .002)                     # no jolt: speed builds smoothly
        series = agent_panel.BurnSeries('Codex', 0, tuple((now - 1800 + 60 * i, 95 - (i if i < 25 else 25 + 3 * (i - 25)))
                                                          for i in range(31)), 40.0, now + 3600, 'C')
        close_up = agent_panel.BurnChart(now - 600, now + 150, now, (series,))
        near = agent_panel.burn_axis(close_up)
        far = agent_panel.burn_axis(agent_panel.burn_view(close_up, 30))
        self.assertNotEqual(near, far)                                       # the two views pick different scales
        first = agent_panel.burn_dwell(close_up, ease1 * .02).axis
        halfway = agent_panel.burn_dwell(close_up, ease1 / 2).axis
        self.assertAlmostEqual(first.top, near.top, delta=abs(far.top - near.top) * .01 + 1e-9)   # no jump at the start
        self.assertTrue(min(near.top, far.top) <= halfway.top <= max(near.top, far.top))
        self.assertIsNone(agent_panel.burn_dwell(close_up, at_30).axis)      # at rest: the view's own scale
        self.assertEqual(agent_panel.burn_sprite(agent_panel.burn_dwell(close_up, ease1 / 2),
                                                 (agent_panel.accent('C'),), 1.0).height, agent_panel.CHART_H)
        held = agent_panel.burn_dwell(close, at_30)
        two_hours = agent_panel.burn_dwell(close, at_2h)
        five = agent_panel.burn_dwell(close, at_5h)
        self.assertAlmostEqual(held.end - held.now, 180)                     # 30 min keeps a narrow forecast strip
        self.assertAlmostEqual(two_hours.end - two_hours.now, 720)           # 2 h gives the forecast its tenth
        self.assertAlmostEqual(five.end - five.now, 1800)                    # and so does 5 h
        already = agent_panel.BurnChart(now - 5 * 3600, now + 1800, now, ())
        self.assertIs(agent_panel.burn_dwell(already, 60), already)          # already 5 h: unchanged
        opened_half = agent_panel.BurnChart(now - 1800, now + 180, now, ())  # opens at 30 min: the 2 h zoom is already moving
        half = lambda rested: round((agent_panel.burn_dwell(opened_half, rested).now - agent_panel.burn_dwell(opened_half, rested).start) / 60, 2)  # noqa: E731
        self.assertEqual(half(0), 30)
        self.assertEqual(half(ease2 / 2), middle(30, 120))
        self.assertEqual(half(ease2), 120)
        self.assertEqual(half(ease2 + delay3), 120)                          # rests, then the 5 h zoom
        self.assertEqual(half(ease2 + delay3 + ease3), 300)
        self.assertTrue(agent_panel.dwell_easing(30, ease2 * 0.02))
        self.assertFalse(agent_panel.dwell_easing(30, ease2 + delay3 / 2))
        opened_wide = agent_panel.BurnChart(now - 7200, now + 720, now, ())
        self.assertIs(agent_panel.burn_dwell(opened_wide, 0), opened_wide)   # 2 h starts the last zoom at once
        wide = lambda rested: round((agent_panel.burn_dwell(opened_wide, rested).now - agent_panel.burn_dwell(opened_wide, rested).start) / 60, 2)  # noqa: E731
        self.assertEqual(wide(ease3 / 2), middle(120, 300))
        self.assertEqual(agent_panel.burn_dwell(opened_wide, ease3).now
                         - agent_panel.burn_dwell(opened_wide, ease3).start, 5 * 3600)
        self.assertTrue(agent_panel.dwell_easing(120, ease3 * 0.02))
        self.assertFalse(agent_panel.dwell_easing(120, ease3 + 0.1))
        self.assertIsNone(agent_panel.burn_dwell(None, 60))
        self.assertTrue(agent_panel.dwell_easing(10, ease1 / 2))
        self.assertFalse(agent_panel.dwell_easing(10, at_30 + delay2 / 2))   # holding 30 min is still
        self.assertTrue(agent_panel.dwell_easing(10, at_30 + delay2 + ease2 / 2))
        self.assertFalse(agent_panel.dwell_easing(10, at_2h + delay3 / 2))   # holding 2 h is still
        self.assertTrue(agent_panel.dwell_easing(10, at_2h + delay3 + ease3 / 2))
        self.assertFalse(agent_panel.dwell_easing(10, at_5h + 1))
        self.assertFalse(agent_panel.dwell_easing(300, 60))
        early = agent_panel.burn_dwell(close, ease1 * 0.25)
        ticks = [time.strftime('%M', time.localtime(t)) for t in agent_panel.burn_time_ticks(early)]
        self.assertTrue(ticks and all(int(m) % 5 == 0 for m in ticks))       # still inside 30 min: its 5-min steps
        second = agent_panel.burn_dwell(close, at_30 + delay2 + ease2 / 2)   # exactly 60 min
        stamps = agent_panel.burn_time_ticks(second)
        self.assertGreaterEqual(len(stamps), 2)
        self.assertEqual(round(stamps[1] - stamps[0]), 15 * 60)
        third = agent_panel.burn_dwell(close, at_2h + delay3 + ease3 / 2)    # between 2 h and 5 h: hourly steps
        hours = agent_panel.burn_time_ticks(third)
        self.assertGreaterEqual(len(hours), 2)
        self.assertEqual(round(hours[1] - hours[0]), 3600)

    def test_hover_keeps_five_hours_of_readings_for_the_last_zoom(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        reset = int(now + 4 * 3600)                                         # the live window began an hour ago
        history = QuotaHistory(Path(self.folder.name) / 'five-hour-zoom.json')
        history.add('codex', now - 6 * 3600, 1, reset)                      # older than the chart keeps
        history.add('codex', now - int(4.5 * 3600), 2, reset)               # inside the 5 h the last zoom shows
        for index in range(31):                                             # then 1 % every 20 s: a 10 min close-up
            history.add('codex', now - 600 + index * 20, 10 + index, reset)
        self.tray.history = history
        self.tray.snapshots['codex'] = QuotaSnapshot('codex', 'Codex', 300, 40, 60, reset, now, False, None)
        chart = self.tray.burn_chart('codex', now)
        self.assertEqual(chart.now - chart.start, 600)                      # the picture still opens on 10 min
        kept = [round(t, 1) for t, _ in chart.series[0].points]
        self.assertNotIn(round(now - 6 * 3600, 1), kept)
        self.assertIn(round(now - 4.5 * 3600, 1), kept)
        widened = agent_panel.burn_dwell(chart, 60)
        self.assertEqual(widened.now - widened.start, 5 * 3600)
        drawn = agent_panel.burn_points(widened.series[0], widened)[0]
        self.assertTrue(any(abs(t - (now - 4.5 * 3600)) < 1 for t, _ in drawn))  # the 5 h view still has it

    def test_chart_axis_keeps_a_visible_short_term_forecast(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        reset = int(now + 4 * 3600)
        history = QuotaHistory(Path(self.folder.name) / 'close-up.json')
        for index in range(41):                                                  # 2 % a minute for 20 min
            history.add('codex', now - 1200 + index * 30, 10 + index, reset)
        self.tray.history = history
        self.tray.snapshots['codex'] = QuotaSnapshot('codex', 'Codex', 300, 50, 50, reset, now, False, None)
        chart = self.tray.burn_chart('codex', now)
        self.assertEqual((chart.now - chart.start, chart.end - chart.now), (600, 60))  # 10 min back, 1 min ahead
        history_points, projection, _ = agent_panel.burn_points(chart.series[0], chart)
        self.assertEqual(history_points[0][0], chart.start)                          # no gap at the left edge
        self.assertEqual(len(chart.series[0].points), 42)                            # all 20 min (hovering widens to 30) + the window start
        self.assertTrue(projection)
        sprite = agent_panel.burn_sprite(chart, (agent_panel.accent('C'),), 1.0)
        self.assertEqual(sprite.height, agent_panel.CHART_H)

    def test_one_off_glitches_leave_the_curve_but_real_resets_stay(self):
        from pathlib import Path
        import json
        from forecast import QuotaHistory, Sample, without_blips
        window, other = 1_800_000_000, 1_800_003_060
        claude = [Sample(0, 6, window), Sample(60, 0, window), Sample(70, 0, window),      # idle session: 100% twice
                  Sample(71, 7, window), Sample(80, 9, window), Sample(90, 0, window), Sample(91, 16, window)]
        self.assertEqual([s.at for s in without_blips(claude)], [0, 71, 80, 91])
        grok = [Sample(0, 55, window), Sample(600, 0, other), Sample(1200, 55, window), Sample(1800, 56, window)]
        self.assertEqual([s.at for s in without_blips(grok)], [0, 1200, 1800])          # another window, once
        reset = [Sample(0, 90, window), Sample(60, 0, other), Sample(120, 2, other)]
        self.assertEqual(without_blips(reset), reset)                                     # the new window stays
        jump = [Sample(0, 10, window), Sample(60, 20, window), Sample(120, 21, window)]
        self.assertEqual(without_blips(jump), jump)                                       # a burst of real use stays
        self.assertEqual(without_blips(claude[:2]), claude[:2])                           # the latest is not judged yet
        path = Path(self.folder.name) / 'blips.json'
        path.write_text(json.dumps({"series": {"grok": [[s.at, s.used, s.resets_at] for s in grok]}}), encoding="utf-8")
        loaded = QuotaHistory(path)
        self.assertEqual([s.at for s in loaded.series["grok"]], [0, 1200, 1800])        # cleaned on load
        loaded.save()
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["series"]["grok"]), 3)

    def test_claude_reading_of_no_live_window_never_reaches_the_curve(self):
        import json
        from pathlib import Path
        from forecast import QuotaHistory, history_curve
        hour, old_reset = 3600, 1_800_018_000
        new_reset = old_reset + 5 * hour
        # /usage a few minutes after a reset still showed the ended window,
        # and its "Resets 5pm" was read as 5pm tomorrow.
        readings = [[old_reset - 600, 36.0, old_reset], [old_reset + 2, 0.0, None],
                    [old_reset + 351, 38.0, old_reset + 86400], [old_reset + 539, 0.0, new_reset],
                    [old_reset + 900, 2.0, new_reset]]
        path = Path(self.folder.name) / 'no-live-window.json'
        path.write_text(json.dumps({"series": {"claude": readings}}), encoding="utf-8")
        history = QuotaHistory(path)
        self.assertNotIn(old_reset + 351, [s.at for s in history.samples("claude")])   # repaired on load
        points, _ = history_curve(history.samples("claude"), old_reset - hour, old_reset + hour, 300)
        after = [left for at, left in points if at > old_reset]
        self.assertGreaterEqual(min(after), 98.0)                                         # no dip after the reset
        self.assertFalse(history.add("claude", old_reset + 1000, 40.0, old_reset + 86400 + 1000))
        self.assertFalse(history.add("claude", old_reset + 1000, 40.0, old_reset - hour))   # an ended window
        self.assertTrue(history.add("claude", old_reset + 1000, 3.0, new_reset))
        self.assertTrue(history.add("claude:secondary", old_reset + 1000, 30.0, old_reset + 6 * 86400))

    def test_idle_sources_are_faint_context_on_one_legend_row(self):
        series = [agent_panel.BurnSeries('Claude Code · 5 小时', 0, ((0, 60.0), (600, 40.0)), 2.0, None, 'A'),
                  agent_panel.BurnSeries('Codex · 5 小时', 0, ((0, 100.0), (600, 100.0)), None, None, 'C', idle=True),
                  agent_panel.BurnSeries('Gemini · Argon', 0, ((0, 100.0),), None, None, 'G', True, idle=True),
                  agent_panel.BurnSeries('Gemini · Claude/GPT', 1, ((0, 0.0),), None, None, 'G', True, idle=True),
                  agent_panel.BurnSeries('Gemini · Gemini', 2, ((0, 100.0),), None, None, 'G', True, idle=True),
                  agent_panel.BurnSeries('Grok', 0, ((0, 44.0),), .7, None, 'X', idle=True),
                  agent_panel.BurnSeries('Xiaomi MiMo · 套餐额度', 0, ((0, 94.0),), 0.0, None, 'M', idle=True)]
        chart = agent_panel.BurnChart(0, 660, 600, tuple(series))
        legend = agent_panel.burn_legend(chart)
        self.assertEqual(legend[0][3], 'Claude Code · 5 小时')                        # in use first, full name
        self.assertTrue(all(row == 0 for _, _, row, _ in legend))                    # one row: no second for idle
        self.assertTrue({'Codex', 'Argon'} <= {text for *_, text in legend})          # idle ones by short name
        self.assertEqual(agent_panel.chart_extra(chart), 0)
        self.assertLess(agent_panel.burn_axis(chart).top, 100)                         # scale fits the line in use
        _, projection, _ = agent_panel.burn_points(series[5], chart)
        sprite = agent_panel.burn_sprite(chart, tuple(agent_panel.accent(s.letter) for s in series), 1.0)
        self.assertEqual(sprite.height, agent_panel.CHART_H)
        self.assertEqual(agent_panel.short_label('Xiaomi MiMo · 套餐额度'), 'Xiaomi MiMo')

    def test_quota_history_folds_repeated_readings_so_the_curve_is_kept(self):
        from pathlib import Path
        from forecast import KEEP_SAMPLES, QuotaHistory
        history = QuotaHistory(Path(self.folder.name) / 'folded.json')
        start = 1_000_000.0
        for index in range(5000):                       # a reading every 5 s for ~7 h, mostly unchanged
            history.add('grok', start + index * 5, 10 + index // 500, 9_999_999)
        samples = history.samples('grok')
        self.assertLess(len(samples), 40)                                  # two per level, not 5000
        self.assertLess(len(samples), KEEP_SAMPLES)
        self.assertEqual((samples[0].at, samples[-1].at), (start, start + 4999 * 5))   # the whole span is kept
        self.assertEqual([s.used for s in samples[:3]], [10, 10, 11])      # each level's first and latest reading

    @patch("time.time", return_value=tray_app.datetime(2026, 12, 20, 12, 0).timestamp())
    def test_stale_source_names_when_and_why_in_the_panel(self, _clock):
        now = time.time()
        seen = now - 1800
        self.tray.snapshots['grok'] = QuotaSnapshot(
            'grok', 'Grok', 10080, 35, 65, int(now + 86400), seen, True,
            '读取 /usage 失败：RuntimeError: RuntimeError: Grok 官方额度服务出错，暂时读不到额度')
        text, tone = self.tray.headline_forecast('grok')
        clock = tray_app.datetime.fromtimestamp(seen).strftime('%H:%M')
        self.assertEqual((text, tone), (f'显示 {clock} 的读数；Grok 官方额度服务出错，暂时读不到额度', 'warn'))

    def test_stale_note_reasons(self):
        now = time.time()
        timeout = QuotaSnapshot('grok', 'Grok', 10080, 35, 65, None, None, True,
                                '读取 /usage 失败：RuntimeError: TimeoutError: Grok 会话在 25 秒内未返回 Weekly limit')
        self.assertEqual(tray_app.stale_note(timeout, now), '读取超时')
        quiet = QuotaSnapshot('claude', 'Claude Code', 300, 55, 45, None, now - 2 * 86400, True, None)
        self.assertRegex(tray_app.stale_note(quiet, now), r'^显示 \d\d-\d\d \d\d:\d\d 的读数；未能读取最新额度$')
        midnight = tray_app.datetime(2026, 12, 20, 0, 2).timestamp()
        quiet.updated_at = midnight - 1800
        self.assertEqual(tray_app.stale_note(quiet, midnight), '显示 12-19 23:32 的读数；未能读取最新额度')

    def test_exhausted_codex_switches_to_weekly_only_while_working(self):
        from pathlib import Path
        from forecast import QuotaHistory
        from tps_sources import Observation
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / 'quota-mode.json')
        snapshot = QuotaSnapshot('codex', 'Codex', 300, 100, 0, int(now+3600), now, False, None,
                                 10080, 39, 61, int(now+86400))
        self.tray.snapshots['codex'] = snapshot
        self.assertTrue(self.tray.codex_quota_mode())
        chart = self.tray.burn_chart('claude', now)
        self.assertEqual([(s.label,s.slot,s.points[-1][1]) for s in chart.series],
                         [('Codex · 每周（5 小时已用完）',1,61)])
        self.assertEqual(self.tray.panel('codex').status, '额度模式工作')
        self.assertTrue(self.tray.headline_forecast('codex')[0].startswith('5 小时额度已用完，仍在工作'))
        snapshot.remaining_percent = 100
        self.assertFalse(self.tray.codex_quota_mode())
        self.assertEqual(self.tray.burn_chart('codex',now).series[0].label, 'Codex · 5 小时')
        snapshot.remaining_percent = 0
        self.tray.agents = []
        self.tray.tps_monitor.events = [Observation('done','Codex','session','codex','gpt-6.1',now-10,50)]
        self.assertFalse(self.tray.codex_quota_mode())
        self.assertEqual(self.tray.burn_chart('codex',now).series[0].label, 'Codex · 5 小时')
        self.tray.performance['providers']['codex']['active_sessions'] = 1
        self.assertTrue(self.tray.codex_quota_mode())
        snapshot.secondary_remaining_percent = 0        # both empty: only the week matters, the 5 hours are not named
        self.assertFalse(self.tray.codex_quota_mode())
        self.assertEqual([s.label for s in self.tray.burn_chart('codex', now).series], ['Codex · 每周'])
        self.assertTrue(self.tray.headline_forecast('codex')[0].startswith('每周额度已用完，仍在工作'))
        snapshot.secondary_remaining_percent = None
        self.assertFalse(self.tray.codex_quota_mode())

    def test_claude_chart_uses_five_hour_instead_of_weekly(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / 'claude-window.json')
        self.tray.agents = [{'provider':'claude','live':True}]
        self.tray.snapshots['claude'] = QuotaSnapshot('claude','Claude Code',300,13,87,int(now+3600),now,False,None,
                                                     10080,2,98,int(now+86400))
        chart = self.tray.burn_chart('codex',now)
        self.assertEqual([s.label for s in chart.series], ['Claude Code · 5 小时'])

    def test_only_live_gemini_models_highlight_their_own_pool(self):
        from tps_sources import Observation
        now = time.time()
        reset = int(now+3600)
        pools = [{'key':'argon','label':'Argon','remaining_percent':60,'resets_at':reset,'window_minutes':300},
                 {'key':'claude_gpt','label':'Claude/GPT','remaining_percent':40,'resets_at':reset,'window_minutes':300},
                 {'key':'gemini','label':'Gemini','remaining_percent':70,'resets_at':reset,'window_minutes':300}]
        self.tray.snapshots['gemini'] = QuotaSnapshot('gemini','Gemini',300,40,60,reset,now,False,None,pools=pools)
        agent = dict(self.tray.agents[0],provider='gemini',live=True,model='gemini-3.8-flash')
        self.tray.agents = [agent]
        self.tray.tps_monitor.events = [Observation('past','Antigravity','old','gemini','claude-opus-5',now-20,50)]
        self.assertEqual(self.tray.panel('gemini').quota_tones, ('','','active'))

    def test_chart_with_little_history_shows_all_of_it(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        reset = int(now + 4 * 3600 + 2400)                       # the window began with the first reading
        history = QuotaHistory(Path(self.folder.name) / 'first-reading.json')
        for age, used in ((1200, 10), (600, 11), (0, 12)):      # recorded for 20 minutes, slowly
            history.add('codex', now - age, used, reset)
        self.tray.history = history
        self.tray.snapshots['codex'] = QuotaSnapshot('codex', 'Codex', 300, 12, 88, reset, now, False, None)
        chart = self.tray.burn_chart('codex', now)
        self.assertEqual(chart.now - chart.start, 30 * 60)                      # the shortest span holding it all
        self.assertLessEqual(chart.start, chart.series[0].points[0][0])

    def test_gemini_forecast_names_only_pools_running_out(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        reset = int(now + 3 * 86400)

        def record(argon_left, gemini_rate):
            history = QuotaHistory(Path(self.folder.name) / f"pool-forecast-{argon_left}-{gemini_rate}.json")
            for index in range(13):
                at = now - 7200 + index * 600
                argon = argon_left + 2 * (12 - index)
                pools = [{"key": "argon", "label": "Argon", "used_percent": 100 - argon, "remaining_percent": argon,
                          "resets_at": reset, "window_minutes": 10080},
                         {"key": "claude_gpt", "label": "Claude/GPT", "used_percent": 20.0, "remaining_percent": 80.0,
                          "resets_at": reset, "window_minutes": 10080},
                         {"key": "gemini", "label": "Gemini", "used_percent": 10 + gemini_rate * index,
                          "remaining_percent": 90 - gemini_rate * index, "resets_at": reset, "window_minutes": 10080}]
                snapshot = QuotaSnapshot("gemini", "Gemini", 10080, 100 - argon, argon, reset, at, False, None, pools=pools)
                history.record(snapshot)
            self.tray.snapshots["gemini"], self.tray.history = snapshot, history
            return self.tray.pool_forecast("gemini", now)

        text, tone = record(26, 1)        # Argon 12 %/h with 26 % left; Gemini 6 %/h with 78 % left
        self.assertEqual(text, "Argon 预计 2 小时后用完；Gemini 预计 13 小时后用完")
        self.assertEqual(tone, "warn")
        self.assertEqual(self.tray.headline_forecast("gemini"), self.tray.pool_forecast("gemini"))
        text, _ = record(5, 1)            # under 10 % left: its run-out time is not announced
        self.assertNotIn("Argon 预计", text)
        self.assertIn("Argon 低额度", text)
        self.assertIn("Gemini 预计", text)
        self.assertEqual(record(5, 0), ("Argon 低额度，剩余 5%", "warn"))
        self.tray.history = None
        self.assertEqual(self.tray.pool_forecast("gemini", now), ("", "unknown"))

    def test_mimo_and_grok_chart_labels_are_the_model_name_only(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        self.tray.history = QuotaHistory(Path(self.folder.name) / "short-names.json")
        self.tray.snapshots["mimo"] = QuotaSnapshot("mimo", "Xiaomi MiMo", 525600, 3, 97, int(now + 86400), now, False, None)
        self.tray.snapshots["grok"] = QuotaSnapshot("grok", "Grok", 10080, 35, 65, int(now + 86400), now, False, None)
        self.tray.agents = []
        chart = self.tray.burn_chart("codex", now)
        self.assertEqual([s.label for s in chart.series], ["Grok", "MiMo"])

    def test_every_gemini_pool_stays_on_the_chart(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        history = QuotaHistory(Path(self.folder.name) / "pools.json")
        reset = int(now + 3 * 86400)
        for index in range(13):
            at = now - 7200 + index * 600
            pools = [{"key": "argon", "label": "Argon", "used_percent": 50 + 2 * index, "remaining_percent": 50 - 2 * index,
                      "resets_at": reset, "window_minutes": 10080},
                     {"key": "claude_gpt", "label": "Claude/GPT", "used_percent": 20.0, "remaining_percent": 80.0,
                      "resets_at": reset, "window_minutes": 10080},
                     {"key": "gemini", "label": "Gemini", "used_percent": 10 + index, "remaining_percent": 90 - index,
                      "resets_at": reset, "window_minutes": 10080}]
            snapshot = QuotaSnapshot("gemini", "Gemini", 10080, pools[0]["used_percent"], pools[0]["remaining_percent"], reset,
                                     at, False, None, pools=pools)
            history.record(snapshot)
        self.tray.snapshots["gemini"], self.tray.history = snapshot, history
        self.tray.agents = [{"provider":"gemini", "live":True, "model":"argon"},
                            {"provider":"gemini", "live":True, "model":"gemini-3.8-flash"}]
        chart = self.tray.burn_chart("gemini", now)
        self.assertEqual([(s.label, s.slot) for s in chart.series],
                         [("Gemini · Argon", 0), ("Gemini · Claude/GPT", 1), ("Gemini", 2)])
        self.assertEqual([round(s.points[-1][1]) for s in chart.series], [26, 80, 78])
        with patch.object(self.tray, "agents", []):
            self.assertEqual([s.label for s in self.tray.burn_chart("gemini", now).series],
                             ["Gemini · Argon", "Gemini · Claude/GPT", "Gemini"])
        self.tray.agents = [{"provider":"gemini", "live":True, "model":"claude-opus-5-5"}]
        self.assertEqual([s.label for s in self.tray.burn_chart("codex", now).series],
                         ["Gemini · Argon", "Gemini · Claude/GPT", "Gemini"])
        # Restore normal bubble records before exercising the complete renderer.
        self.tray.agents = []
        model = self.tray.panel("gemini")
        self.assertEqual([q[2] for q in model.quota], ["Argon", "Claude/GPT", "Gemini"])
        self.assertEqual([s.label for s in model.burn.series], ["Gemini · Argon", "Gemini · Claude/GPT", "Gemini"])
        scene = agent_panel.Scene()
        scene.set_model(model, 0.0)
        self.assertIsNotNone(scene.render(1.25))

    def test_idle_source_shows_its_low_weekly_balance(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = 1_800_000_000.0
        history = QuotaHistory(Path(self.folder.name) / "idle.json")
        reset = int(now + 3600)
        for index in range(13):
            history.add("codex", now - 7200 + index * 600, 30, reset)
            history.add("codex:secondary", now - 7200 + index * 600, 95, reset + 86400)
        self.tray.snapshots["codex"] = QuotaSnapshot("codex", "Codex", 300, 30, 70, reset, now, False, None, 10080, 95, 5, reset + 86400)
        self.tray.history = history
        self.tray.agents = []
        chart = self.tray.burn_chart("codex", now)
        self.assertEqual([s.label for s in chart.series], ["Codex · 每周"])
        self.assertAlmostEqual(chart.series[0].points[-1][1], 5, delta=0.01)

    def test_every_model_with_a_reading_shares_one_chart(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / 'global.json')
        for provider in ('codex', 'claude', 'grok'):
            self.tray.snapshots[provider] = QuotaSnapshot(provider, provider, 300, 25, 75,
                                                         int(now + 3600), now, False, None)
        self.tray.agents = [{'provider':'codex', 'live':False}, {'provider':'claude', 'live':True}]
        self.tray.performance['providers']['grok']['active_sessions'] = 1
        first = self.tray.burn_chart('codex', now)
        self.assertEqual({s.letter for s in first.series}, {'A', 'C', 'X'})
        self.assertEqual(first, self.tray.burn_chart('gemini', now))
        self.tray.agents = []
        self.tray.performance['providers']['grok']['active_sessions'] = 0
        self.assertEqual({s.letter for s in self.tray.burn_chart('grok', now).series}, {'A', 'C', 'X'})

    def test_mimo_today_stat_uses_current_cache_and_never_yesterdays_total(self):
        from datetime import datetime
        snapshot = tray_app.placeholder("mimo")
        snapshot.today_used = 1.53e9
        snapshot.today_date = datetime.now().strftime("%Y-%m-%d")
        self.tray.snapshots["mimo"] = snapshot
        self.tray.headline_forecast = Mock(return_value=("", "unknown"))
        with patch("tray_app.mimo_tracker") as tracker:
            tracker.return_value.tokens_today.return_value = None
            self.assertEqual(self.tray.panel("mimo").today_used, 1.53e9)
            self.assertIsNone(self.tray.panel("mimo").plan_tokens)
            tracker.return_value.view.assert_not_called()
            snapshot.today_count = 5e6                                        # synced from another device
            self.assertEqual(self.tray.panel("mimo").plan_tokens, 5e6)
            tracker.return_value.tokens_today.return_value = 7e6              # this one saw more of the day
            self.assertEqual(self.tray.panel("mimo").plan_tokens, 7e6)
            snapshot.today_date = "2000-01-01"
            tracker.return_value.view.return_value.today_used = 1234
            self.assertEqual(self.tray.panel("mimo").today_used, 1234)
            tracker.return_value.tokens_today.return_value = 0.0
            self.assertEqual(self.tray.panel("mimo").plan_tokens, 0.0)        # not yesterday's 5M

    def test_panel_carries_todays_tokens_from_the_monitor(self):
        self.tray.headline_forecast = Mock(return_value=("", "unknown"))
        self.tray.performance['providers']['codex']['today_tokens'] = 1.2e9
        self.assertEqual(self.tray.panel("codex").tokens_text, "1.2B")
        self.tray.performance['providers']['codex'].pop('today_tokens')
        self.assertEqual(self.tray.panel("codex").tokens_text, "")

    def test_claude_stays_on_the_chart_after_its_reply(self):
        from pathlib import Path
        from forecast import QuotaHistory
        from tps_sources import Observation
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / 'completed.json')
        self.tray.snapshots['claude'] = QuotaSnapshot('claude', 'Claude Code', 300, 15, 85, int(now+3600), now, False, None)
        self.tray.agents = []
        self.tray.tps_monitor.events = [Observation('done', 'Claude Code', 'session', 'claude', 'claude-opus-5-5', now-1200, 571)]
        chart = self.tray.burn_chart('gemini', now)
        self.assertEqual([s.letter for s in chart.series], ['A'])
        self.assertEqual(chart, self.tray.burn_chart('claude', now))
        self.assertEqual([s.letter for s in self.tray.burn_chart('claude', now + 601).series], ['A'])

    def test_claude_stays_on_the_chart_without_a_recent_desktop_reading(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / 'desktop.json')
        self.tray.snapshots['claude'] = QuotaSnapshot('claude', 'Claude Code', 300, 15, 85, int(now+3600), now, False, None)
        self.tray.agents = []
        self.tray.tps_monitor.claude_desktop_last_use = now-20
        self.assertEqual([s.letter for s in self.tray.burn_chart('codex', now).series], ['A'])
        self.tray.tps_monitor.claude_desktop_last_use = 0
        self.assertEqual([s.letter for s in self.tray.burn_chart('claude', now).series], ['A'])

    def test_panel_for_every_provider_same_layout_and_schedules_apart(self):
        idle = self.tray.panel("gemini")
        self.assertNotEqual(idle.status_tone, "live")
        self.assertEqual(len(idle.bubbles), 3)
        model = self.tray.panel("codex")
        self.assertEqual(model.status, "2 个在工作")
        self.assertNotIn("s1", [key for bubble in model.bubbles for key in bubble.keys])
        self.assertFalse(hasattr(model, "schedules"))
        self.assertIsInstance(model.forecast, str)
        self.assertEqual(model.tps, 42.0)
        self.assertEqual(sorted(bubble.focus for bubble in model.bubbles), [False, True, True])
        # Same bubbles, order and header height on every icon: the panel never changes size when switching.
        other = self.tray.panel("grok")
        self.assertEqual([b.key for b in other.bubbles], [b.key for b in model.bubbles])
        self.assertEqual(agent_panel.field_top(other), agent_panel.field_top(model))
        self.assertEqual(model.hints, other.hints)
        self.assertEqual(other.tps, 42.0)
        group = next(bubble for bubble in model.bubbles if bubble.members)
        self.assertEqual(len(group.members), 2)
        self.assertTrue(model.quota)

    def test_gemini_pools_fill_the_panel_header(self):
        snapshot = tray_app.placeholder("gemini")
        snapshot.error, snapshot.remaining_percent, snapshot.used_percent = None, 25.0, 75.0
        snapshot.pools = [{"key": "argon", "label": "Argon", "remaining_percent": 25.0, "resets_at": int(time.time()) + 3600},
                          {"key": "claude_gpt", "label": "Claude/GPT", "remaining_percent": 40.0, "resets_at": None},
                          {"key": "gemini", "label": "Gemini", "remaining_percent": 90.0, "resets_at": int(time.time()) + 3 * 86400}]
        self.tray.snapshots["gemini"] = snapshot
        model = self.tray.panel("gemini")
        self.assertEqual([item[1] for item in model.quota], [25.0, 40.0, 90.0])
        self.assertIn("小时", model.quota[0][0])      # countdown on top, model name under the bar
        self.assertEqual(model.quota[0][2], "Argon")
        self.assertEqual(model.quota[1][:3:2], ("Claude/GPT", ""))   # no reset known: the name stays on top
        self.assertEqual((model.quota[2][0][-1], model.quota[2][2]), ("天", "Gemini"))
        self.assertIn("Claude/GPT 40%", tray_app.quota_line(snapshot))
        self.assertEqual(len(tray_app.pool_lines(snapshot)), 3)

    @staticmethod
    def two_window_pools(now, *, week=69.0, keys=(("claude_gpt", "Claude/GPT"), ("gemini", "Gemini"))):
        pools = []
        for index, (key, label) in enumerate(keys):
            windows = [{"window_minutes": 300, "remaining_percent": 31.0 + index, "resets_at": now + 7200 + 30},
                       {"window_minutes": 10080, "remaining_percent": week + index, "resets_at": now + 5 * 86400 + 30}]
            pools.append({"key": key, "label": label, "windows": windows, **windows[0]})
        return tray_app.QuotaSnapshot("gemini", "Gemini", 300, 69.0, 31.0, now + 7230, now, False, None, pools=pools)

    def test_gemini_panel_shows_both_windows_of_each_pool(self):
        now = time.time()
        self.tray.pool_periods = True              # Windows; also checked on the Mac's CI
        self.tray.snapshots["gemini"] = self.two_window_pools(now)
        self.tray.agents = [dict(self.tray.agents[0], provider="gemini", live=True, model="gemini-3.8-flash")]
        model = self.tray.panel("gemini")
        self.assertEqual([item[1] for item in model.quota], [31, 32, 70])       # Claude/GPT: only its 5 hours
        self.assertEqual([item[2] for item in model.quota], ["5 小时", "5 小时", "7 天"])
        self.assertEqual(model.quota_groups, ("Claude/GPT", "Gemini", "Gemini"))
        self.assertEqual(model.quota_slots, (0, 1, 1))                 # a pool's columns and chart line share a colour
        self.assertEqual(model.quota_minutes, (300, 300, 10080))
        self.assertEqual(model.quota_tones, ("", "active", "active"))
        columns = model.columns()
        self.assertEqual(len(columns), 3)
        self.assertLessEqual(columns[-1][1], agent_panel.WIDTH - agent_panel.PAD)
        # The card is as tall as with one column per pool: no jump between icons.
        self.tray.pool_periods = False
        single = self.tray.panel("gemini")
        self.assertEqual([item[2] for item in single.quota], ["Claude/GPT", "Gemini"])
        self.assertEqual((single.quota_groups, single.quota_slots), ((), (0, 1)))
        self.assertEqual(agent_panel.field_top(model), agent_panel.field_top(single))
        scene = agent_panel.Scene()
        for step, shown in enumerate((single, model, self.tray.panel("codex"), model)):
            scene.set_model(shown, step)
            for scale in (1, 1.25, 1.5):
                self.assertIsNotNone(scene.render(scale))

    def test_claude_gpt_chart_line_is_the_window_in_the_header(self):
        from pathlib import Path
        from forecast import QuotaHistory
        now = time.time()
        self.tray.history = QuotaHistory(Path(self.folder.name) / "short-only.json")
        snapshot = self.tray.snapshots["gemini"] = self.two_window_pools(now)
        snapshot.pools[0]["windows"][0]["remaining_percent"] = 100.0      # above its week
        for periods, left in ((True, 100), (False, 69)):                  # the Mac keeps the lowest window
            self.tray.pool_periods = periods
            line = next(s for s in self.tray.burn_chart("gemini", now).series if "Claude/GPT" in s.label)
            self.assertEqual(round(line.points[-1][1]), left)

    def test_gemini_panel_leaves_out_windows_that_cannot_be_used_or_shown(self):
        now = time.time()
        self.tray.pool_periods = True
        snapshot = self.tray.snapshots["gemini"] = self.two_window_pools(now)
        snapshot.pools[0]["windows"][1]["remaining_percent"] = 0.0        # the used-up week locks its 5 hours
        model = self.tray.panel("gemini")
        self.assertEqual([(group, item[1], item[2]) for group, item in zip(model.quota_groups, model.quota)],
                         [("Claude/GPT", 0, "7 天"), ("Gemini", 32, "5 小时"), ("Gemini", 70, "7 天")])
        # With one window left in the other pool too, it is still the 5 hours of this one.
        snapshot = self.tray.snapshots["gemini"] = self.two_window_pools(now)
        snapshot.pools[0]["windows"][0]["remaining_percent"] = 100.0
        snapshot.pools[1]["windows"][1]["remaining_percent"] = 0.0
        self.assertEqual([item[1] for item in self.tray.panel("gemini").quota], [100, 0])
        snapshot.pools[0]["windows"][1]["remaining_percent"] = 4.0        # the week is what limits it: shown instead
        self.assertEqual([item[1] for item in self.tray.panel("gemini").quota], [4, 0])
        snapshot = self.tray.snapshots["gemini"] = self.two_window_pools(now)
        snapshot.pools[0]["windows"][0]["resets_at"] = None               # not started: its period is the title
        self.assertEqual(self.tray.panel("gemini").quota[0], ("5 小时", 31, ""))
        # Six windows do not fit: one column per pool, as before.
        three = (("argon", "Argon"), ("claude_gpt", "Claude/GPT"), ("gemini", "Gemini"))
        self.tray.snapshots["gemini"] = self.two_window_pools(now, keys=three)
        model = self.tray.panel("gemini")
        self.assertEqual([item[2] for item in model.quota], ["Argon", "Claude/GPT", "Gemini"])
        self.assertEqual(model.quota_groups, ())
        for pool in self.tray.snapshots["gemini"].pools:                  # nothing known yet: still a panel
            for window in pool["windows"]:
                window["remaining_percent"] = None
        self.assertEqual([item[1] for item in self.tray.panel("gemini").quota], [None] * 3)

    def test_codex_at_zero_shows_its_purchased_credits_instead_of_zero_percent(self):
        now = time.time()
        codex = tray_app.QuotaSnapshot("codex", "Codex", 300, 100.0, 0.0, int(now + 3600), now, False, None,
                                       10080, 40.0, 60.0, int(now + 86400), credits_balance=59773.36)
        self.tray.snapshots["codex"] = codex
        model = self.tray.panel("codex")
        self.assertEqual(model.figure_of(0), ("59.8", "K"))
        self.assertEqual((model.quota[0][2], model.tone_of(0)), ("购买额度", "paid"))
        self.assertIsNone(model.figure_of(1))                      # the weekly window keeps its %
        scene = agent_panel.Scene()
        scene.set_model(model, 0)
        self.assertIsNotNone(scene.render(1.25))
        codex.credits_balance = float("inf")
        self.assertEqual(self.tray.panel("codex").figure_of(0), ("∞", ""))
        codex.credits_balance = 0                                  # nothing to spend: waiting shows 0 %
        self.assertIsNone(self.tray.panel("codex").figure_of(0))

    def test_quota_columns_are_titled_by_the_time_left_until_reset(self):
        distance = tray_app.reset_distance
        self.assertEqual(distance(1000 + 4 * 3600 + 32 * 60, 1000), "4小时32分钟")
        self.assertEqual(distance(1000 + 3 * 86400 + 7 * 3600 + 50, 1000), "3天7小时")
        self.assertEqual(distance(1000 + 323 * 86400 + 5 * 3600, 1000), "323天")
        self.assertEqual(distance(1000 + 2 * 3600, 1000), "2小时")
        self.assertEqual(distance(1000 + 10, 1000), "1分钟")
        self.assertIsNone(distance(None, 1000))
        self.assertIsNone(distance(900, 1000))
        now = time.time()
        snapshot = tray_app.QuotaSnapshot("claude", "Claude Code", 300, 20.0, 80.0, int(now + 4 * 3600 + 32 * 60 + 30), now,
                                          False, None, 10080, 10.0, 90.0, int(now + 3 * 86400 + 7 * 3600 + 30))
        self.tray.snapshots["claude"] = snapshot
        self.assertEqual([item[0] for item in self.tray.panel("claude").quota], ["4小时33分钟", "3天7小时"])
        snapshot.resets_at = None      # window not started: keep its name
        self.assertEqual(self.tray.panel("claude").quota[0][0], "5 小时")

    def test_quota_line_keeps_the_known_window_and_names_an_idle_one(self):
        snapshot = tray_app.QuotaSnapshot("claude", "Claude Code", 300, None, None, None, time.time(), False, None,
                                          10080, 10.0, 90.0, int(time.time()) + 86400)
        self.assertNotIn("未知/获取失败", tray_app.quota_line(snapshot))
        self.assertIn("90%", tray_app.quota_line(snapshot))
        snapshot.used_percent, snapshot.remaining_percent = 0.0, 100.0
        self.tray.snapshots["claude"] = snapshot
        self.assertIn("剩余 100%", tray_app.quota_line(snapshot))
        self.assertIn("未开始", self.tray.menu_reset("claude"))
        self.assertIn("未开始", self.tray.menu_countdown("claude"))

    def test_account_pool_change_rebuilds_header_and_countdowns(self):
        now = time.time()
        snapshot = self.tray.snapshots["gemini"]
        native = {"key": "gemini", "label": "Gemini", "remaining_percent": 90, "resets_at": now + 3600}
        third = {"key": "claude_gpt", "label": "Claude/GPT", "remaining_percent": 50, "resets_at": now + 7200}
        snapshot.pools = [{"key": "argon", "label": "Argon", "remaining_percent": 30, "resets_at": now + 86400}, third, native]
        scene = agent_panel.Scene()
        scene.set_model(self.tray.panel("gemini"), 0)
        snapshot.pools = [third, native]
        model = self.tray.panel("gemini")
        self.assertNotIn("Argon", [q[0] for q in model.quota] + [q[2] for q in model.quota])
        scene.set_model(model, 1)
        for scale in (1, 1.25, 1.5):
            self.assertIsNotNone(scene.render(scale))

    def test_refresh_clears_only_changed_gemini_pool_history(self):
        from forecast import QuotaHistory
        from pathlib import Path
        tray = self.tray
        old = tray.snapshots["gemini"]
        old.pools = [{"key": "argon", "window_minutes": 10080}]
        now = time.time()
        fresh = tray_app.placeholder("gemini")
        fresh.pools = [{"key": "gemini", "window_minutes": 300}]
        fresh.error, fresh.used_percent, fresh.remaining_percent, fresh.updated_at = None, 20, 80, now
        tray.history = QuotaHistory(Path(self.folder.name) / "history.json")
        tray.history.add("gemini", now - 3600, 10, None)
        tray.history.add("codex", now - 3600, 10, None)
        tray.update_ui, tray.announce_resets = Mock(), Mock()
        with patch("tray_app.collect", return_value={"gemini": fresh}):
            tray.refresh_providers(["gemini"])
        self.assertEqual([sample.at for sample in tray.history.samples("gemini")], [now])
        self.assertEqual(len(tray.history.samples("codex")), 1)

    def test_forecast_replaces_schedules_in_hover_footer(self):
        self.tray.headline_forecast = Mock(return_value=("按当前速度，可用到下次重置", "ok"))
        model = self.tray.panel("codex")
        self.assertEqual((model.forecast, model.forecast_tone), ("按当前速度，可用到下次重置", "ok"))
        scene = agent_panel.Scene()
        scene.set_model(model, 0)
        self.assertIsNotNone(scene.render(1.25))


class RefreshConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.tray = t = QuotaTray.__new__(QuotaTray)
        self.fresh = QuotaSnapshot("codex", "Codex", 300, 29, 71, self.now + 7200, self.now, False, None)
        self.old = QuotaSnapshot("codex", "Codex", 300, 100, 0, self.now + 180, self.now - 60, False, None)
        t.snapshots = {"codex": self.fresh}
        self.scheduler = t.scheduler = RefreshScheduler(["codex"], self.now)
        t.refresh_lock = threading.Lock()
        t.wake = threading.Event()
        t.history = None
        t.update_ui = Mock()
        t.announce_resets = Mock()
        self.scheduler.take_due(self.now)

    def test_late_results_keep_latest_values_in_both_places(self):
        with patch("tray_app.collect", return_value={"codex": self.old}):
            self.tray.refresh_one("codex")
        self.assertEqual(self.scheduler.shown["codex"][0], 71)
        self.assertEqual(self.scheduler.resets["codex"], (self.now + 7200,))
        self.assertFalse(self.scheduler.running)
        self.old.stale, self.old.error = True, "timeout"
        self.assertFalse(self.tray.accept_snapshot("codex", self.old))
        shown = self.tray.snapshots["codex"]
        self.assertEqual((shown.remaining_percent, shown.error), (71, "timeout"))
        self.assertEqual(shown.resets_at, self.now + 7200)
        self.tray.announce_resets.assert_not_called()

    def test_late_error_cannot_complete_new_claim(self):
        def second():
            self.scheduler.request(["codex"], self.now)
            self.assertEqual(self.scheduler.take_due(self.now), ["codex"])
            raise RuntimeError("after first completion")
        self.tray.update_ui = second
        with patch("tray_app.collect", return_value={"codex": self.fresh}), patch("tray_app.log.exception"):
            self.tray.refresh_one("codex")
        self.assertIn("codex", self.scheduler.running)
        self.assertEqual(self.scheduler.failures["codex"], 0)

    def test_generation_end_survives_completion_but_honors_backoff(self):
        s = self.scheduler
        s.activity("codex", True, False, self.now + 1)
        s.activity("codex", False, True, self.now + 2)
        s.completed("codex", self.fresh, self.now + 3)
        self.assertEqual(s.due["codex"], self.now + 7)
        s.take_due(self.now + 8)
        s.activity("codex", False, True, self.now + 9)
        self.old.error = "timeout"
        s.completed("codex", self.old, self.now + 10)
        self.assertEqual(s.reason["codex"], "重试")

    def test_uncertain_zero_stays_visible(self):
        from tray_icons import used_up_until
        self.assertEqual(used_up_until(self.old, self.now), self.now + 180)
        for field in ("stale", "error", "held"):
            setattr(self.old, field, True)
            self.assertIsNone(used_up_until(self.old, self.now))
            setattr(self.old, field, False)

    def test_last_source_cannot_be_disabled_from_the_tray(self):
        tray = QuotaTray.__new__(QuotaTray)
        with patch.object(tray_app, "PROVIDERS", {"claude": "A"}), patch.object(tray, "set_providers") as update:
            tray.toggle_claude()
            update.assert_not_called()

    def test_last_source_guard_runs_before_save_or_restart(self):
        with patch.object(tray_app, "PROVIDERS", {"codex": "C"}), patch("providers.set_provider_choices") as save:
            with self.assertRaises(ValueError):
                self.tray.set_providers({"codex": False})
            save.assert_not_called()
