"""End-to-end regressions for the shared chart, desktop pickers and quota readers."""
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
import json
import time
import unittest

import agent_panel as panel
import mac_engine
import mac_menu
import quota_sources
import refresh_scheduler
import reset_watch
import settings_view
import tray_app
import tray_icons
from forecast import QuotaHistory, Sample, history_curve
from quota_charts import panel_windows
from quota_sources import QuotaSnapshot
from quota_windows import binding_window, exhausted_reset, percent_number, window_tones
from test_tray_logic import PanelFixture


NOW = 1_800_000_000


def codex(short=76, week=15):
    return QuotaSnapshot("codex", "Codex", 300, 100-short, short, NOW+600, NOW, False, None,
                         10080, 100-week, week, NOW+86000, account="a")


def pool(name, short, week):
    return {"label": name, "key": name, "windows": [
        {"window_minutes": 300, "resets_at": NOW+300, "remaining_percent": short},
        {"window_minutes": 10080, "resets_at": NOW+90000, "remaining_percent": week}]}


def gemini(*pools):
    return QuotaSnapshot("gemini", "Gemini", 300, 20, 80, NOW+300, NOW, False, None,
                         pools=list(pools), account="g")


class ChartSelectionTests(PanelFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.path = Path(self.folder.name) / "history.json"
        self.history = self.tray.history = QuotaHistory(self.path)
        self.tray.snapshots = {}

    def chart(self, reading):
        self.tray.snapshots[reading.provider] = reading
        return self.tray.burn_chart("codex", NOW)

    def completed_cycles(self, reading, changes, short_use=80):
        base = 0
        for i, weekly_use in enumerate(changes):
            end = NOW - (len(changes) - i) * 20000
            for at, used, weekly in ((end-17000, 0, base), (end-60, short_use, base+weekly_use)):
                self.history.add(reading.provider, at, used, end)
                self.history.add(reading.provider + ":secondary", at, weekly, reading.secondary_resets_at)
            base += weekly_use

    @patch("time.time", return_value=NOW)
    def test_weekly_focus_uses_completed_cycles_and_keeps_the_weekly_key(self, _clock):
        item = codex(80, 9)
        self.completed_cycles(item, [10, 10, 10, 30])
        self.assertEqual(self.history.week_per_short("codex", "codex:secondary",
                                                     item.resets_at, item.secondary_resets_at, NOW), 0.125)
        self.tray.reset_outlook = reset_watch.ResetOutlook("s", "p", 91, 99, fetched_at=NOW,
                                                          signal_at=NOW-100, deadline=NOW+3600)
        chart = self.chart(item)
        self.assertEqual([s.key for s in chart.options], ["codex:secondary"])
        model = self.tray.panel("codex")
        self.assertEqual(model.quota_names, ("每周",))
        self.assertEqual(model.quota_resets, (NOW+3600,))
        self.assertEqual(model.quota_tones, ("scheduled",))
        self.assertTrue(model.header[5][0][0].startswith("每周 · "))
        self.assertEqual([s["tone"] for s in mac_engine.panel_view(model, NOW)["columns"]], ["scheduled"])
        self.assertEqual([w[0] for w in self.tray.window_outlooks("codex", NOW)], ["每周"])
        self.assertEqual(len(mac_menu.quota_rows(item, NOW, history=self.history)), 1)
        self.assertNotIn("80%", tray_app.quota_line(item, self.history))
        for other in (codex(80, 11), codex(60, 9), codex(49, 1), codex(1, 1), codex(100, 99),
                      replace(item, secondary_resets_at=NOW+200000), replace(item, provider="claude")):
            self.assertEqual(len(panel_windows(other, NOW, self.history)), 2)
        self.history.clear("codex")
        self.assertEqual(len(panel_windows(item, NOW, self.history)), 2)

    def test_coverage_at_equality_and_early_refill_without_a_new_deadline(self):
        item = codex(55, 7)
        self.completed_cycles(item, [7, 7, 7], short_use=55)
        self.assertEqual(len(panel_windows(item, NOW, self.history)), 1)
        self.assertEqual(len(panel_windows(codex(55, 7.01), NOW, self.history)), 2)
        for i, used in enumerate((0, 1, 2, 3, 93)):
            self.history.add("codex:secondary", NOW-5000+i*600, used, item.secondary_resets_at)
        self.assertEqual(len(panel_windows(item, NOW, self.history)), 2)

    def test_insufficient_or_contradictory_evidence(self):
        item = codex(80, 4)
        self.completed_cycles(item, [2, 2])
        self.assertEqual(len(panel_windows(item, NOW, self.history)), 1)
        self.assertEqual(len(panel_windows(codex(80, 6), NOW, self.history)), 2)
        self.history.clear("codex")
        self.completed_cycles(item, [2, 2, 2])
        self.assertEqual(len(panel_windows(item, NOW, self.history)), 2)
        self.assertEqual(len(panel_windows(codex(80, 2), NOW, self.history)), 1)

    @patch("time.time", return_value=NOW)
    def test_codex_notice_changes_the_forecast_not_the_sample_cycle(self, _clock):
        due, regular = NOW+7200, NOW+6*86400
        item = QuotaSnapshot("codex", "Codex", 10080, 40, 60, regular, NOW, False, None)
        for i in range(7):
            self.history.add("codex:weekly", NOW-3600+i*600, 34+i, regular)
        self.tray.snapshots = {"codex": item}
        self.tray.agents = []
        normal = self.tray.window_outlooks("codex", NOW)[0][1]
        self.assertTrue(normal.before_reset)
        self.tray.reset_outlook = reset_watch.ResetOutlook("source", "page", 10, 19, fetched_at=NOW,
                                                          signal_at=NOW-120, deadline=due)
        projected = self.tray.window_outlooks("codex", NOW)[0]
        self.assertFalse(projected[1].before_reset)
        self.assertEqual(projected[3], due)
        self.assertEqual(projected[1].rate_per_hour, normal.rate_per_hour)
        model = self.tray.panel("codex")
        self.assertEqual(model.tone_of(0), "scheduled")
        self.assertEqual(model.quota_resets, (due,))
        self.assertIn("预计剩 48%", model.forecast)
        self.assertNotIn("可多用", model.forecast)
        self.assertEqual(model.burn.series[0].reset_at, due)
        self.assertEqual(mac_engine.panel_view(model, NOW)["columns"][0]["reset_at"], due)
        self.assertIn("预告", self.tray.menu_reset("codex"))
        self.assertIn("预告", mac_menu.quota_rows(item, NOW, due)[0])
        rows = settings_view.detail_quota_rows(item, NOW, due)
        self.assertIsNone(rows[0][3])
        self.assertIn("预告", rows[0][2])
        self.assertNotIn("超前", rows[0][2])
        trend = settings_view.quota_trends(self.tray.snapshots, self.history, {}, NOW, due)[0]
        self.assertEqual(trend.reset, due)
        self.assertFalse(trend.runs_out)
        self.assertEqual(self.tray.snapshots["codex"].resets_at, regular)
        self.assertEqual({s.resets_at for s in self.history.samples("codex:weekly")}, {regular})
        for attrs in ({"banked": True}, {"deadline": None}, {"deadline": NOW},
                      {"last_reset_at": NOW-30}, {"fetched_at": NOW-20000}, {"signal_at": None}):
            with self.subTest(attrs=attrs):
                self.tray.reset_outlook = replace(reset_watch.ResetOutlook("s", "p", 99, 99, fetched_at=NOW,
                                                                          signal_at=NOW-120, deadline=due), **attrs)
                self.assertEqual(self.tray.panel("codex").quota_resets, (regular,))
                self.assertEqual(self.tray.window_outlooks("codex", NOW)[0][1], normal)

    @patch("time.time", return_value=NOW)
    def test_notice_preserves_earlier_short_reset_and_other_providers(self, _clock):
        self.tray.reset_outlook = reset_watch.ResetOutlook("s", "p", 93, 93, fetched_at=NOW,
                                                          signal_at=NOW-100, deadline=NOW+900)
        item = codex()
        self.chart(item)
        self.chart(replace(item, provider="claude"))
        model = self.tray.panel("codex")
        self.assertEqual(model.quota_resets, (NOW+600, NOW+900))
        self.assertEqual(self.tray.panel("claude").quota_resets, (NOW+600, NOW+86000))
        self.assertEqual([s.reset_at for s in model.burn.options if s.key.startswith("codex")], [NOW+600, NOW+900])
        self.tray.reset_outlook.deadline = NOW+300
        self.chart(codex(80, 1))
        low = self.tray.panel("codex")
        self.assertEqual((low.quota_names, low.quota_minutes, low.quota_resets), (("每周",), (10080,), (NOW+300,)))
        self.assertEqual(low.tone_of(0), "low")
        self.assertIn("5分钟", low.forecast)

    @patch("time.time", return_value=NOW)
    def test_low_week_only_affects_the_same_models_short_window(self, _clock):
        self.chart(codex())
        self.tray.agents = []
        self.history.add("claude", NOW - 80, 12, NOW + 600)
        for left in (5, 1, 0.1):
            with self.subTest(left=left):
                reading = replace(codex(85, left), provider="claude", label="Claude")
                chart = self.chart(reading)
                self.assertEqual([s.key for s in chart.options if s.key.startswith("claude")], ["claude:secondary"])
                focus = panel.inspected_chart(chart, "claude:secondary")
                self.assertEqual(focus.series[0].points[-1][1], left)
                self.assertEqual([s.key for s in focus.series if s.background], ["codex"])
                model = self.tray.panel("claude")
                self.assertEqual(model.status, "低额度")
                self.assertEqual(model.quota_names, ("每周",))
                self.assertEqual(model.quota_tones, ("low",))
                self.assertIn("每周剩余", model.forecast)
                self.assertNotIn("5 小时", model.forecast)
                wire = mac_engine.panel_view(model, NOW)
                self.assertEqual([s["tone"] for s in wire["columns"]], ["low"])
                self.assertEqual(mac_menu.bar_shown(["claude", "codex"], self.tray.snapshots, NOW)[1], {})
                self.assertFalse(tray_app.reset_changes(reading, replace(reading, remaining_percent=100,
                                                                         resets_at=NOW+18000), NOW))
        before = self.history.samples("claude")
        chart = self.chart(replace(codex(85, 5.01), provider="claude"))
        self.assertTrue(before)
        self.assertEqual(before, self.history.samples("claude"))
        self.assertEqual([s.key for s in chart.options if s.key.startswith("claude")], ["claude", "claude:secondary"])
        self.assertEqual(panel.preferred_chart_key(chart, "claude"), "claude")

    def test_low_week_does_not_suppress_an_independent_pool_or_real_depletion(self):
        item = gemini(pool("one", 65, 1), pool("two", 47, 53))
        chart = self.chart(item)
        self.assertEqual({s.key for s in chart.options}, {"gemini:pool:one:10080",
                                                          "gemini:pool:two:300", "gemini:pool:two:10080"})
        self.assertEqual([row[1] for row in panel_windows(item, NOW)], [1, 47])
        self.assertEqual(window_tones(codex(0, 1), NOW), {"codex:secondary": "low"})
        self.assertEqual(window_tones(codex(5, 70), NOW), {"codex": "low"})
        for attrs in ({"error": "offline"}, {"held": True}, {"stale": True}, {"secondary_resets_at": NOW}):
            self.assertFalse(window_tones(replace(codex(85, 1), **attrs), NOW))

    def test_auto_hide_only_on_mac_and_only_at_zero(self):
        from threading import RLock
        self.chart(codex())
        keys = ["claude", "codex"]
        icon = Mock(visible=True, icon_failed=False)
        self.tray.icons = {"claude": icon}
        self.tray.ui_lock = RLock()
        self.tray.tooltip = Mock(return_value="Claude")
        self.tray.maybe_reorder = Mock()
        with patch.object(tray_app, "PROVIDERS", {"claude": "C"}), patch("tray_slots.save_cached_snapshots"), \
                patch("time.time", return_value=NOW):
            for week in (5, 1, 0.01, 0, 100):
                self.chart(replace(codex(85, week), provider="claude"))
                shown, waiting = mac_menu.bar_shown(keys, self.tray.snapshots, NOW)
                self.assertEqual(shown, keys if week else ["codex"])
                self.assertEqual(bool(waiting), week == 0)
                self.assertEqual(mac_menu.bar_shown(keys, self.tray.snapshots, NOW, ["claude"])[0], keys)
                self.assertEqual(mac_menu.bar_shown(["claude"], self.tray.snapshots, NOW)[0], ["claude"])
                self.tray.update_ui()
                self.assertTrue(icon.visible)
        self.assertEqual(icon.update_menu.call_count, 5)

    def test_mac_wire_preserves_period_order_without_repeating_curves(self):
        chart = self.chart(codex())
        payload = mac_engine.chart_view(chart, NOW)
        self.assertEqual(payload["order"], ["codex", "codex:secondary"])
        self.assertEqual([s["key"] for s in payload["series"]], ["codex"])
        self.assertEqual([s["period"] for s in payload["alternatives"]], ["每周"])
        self.assertEqual(payload["alternatives"][0]["points"][-1][1], 15)

    def test_windows_select_switch_return_and_drop_missing_key(self):
        chart = self.chart(codex())
        model = panel.PanelModel("codex", "X", "Codex", "", (), None, (), burn=chart)
        scene = panel.Scene()
        scene.set_model(model, 0)
        for i in range(80):
            scene.step(i/60, None, False, False)
        for i, key in enumerate(("codex", "codex:secondary", "", "codex", "codex:secondary")):
            box = next(b for b in panel.chart_tabs(chart, scene.chart_key) if b[5] == key)
            xy = (box[0]+5, panel.chart_top(model, scene.field.value)+box[1]+5)
            for down in (True, False):
                scene.step(2+i, xy, down, False)
            self.assertEqual(scene.chart_key, key)
            for scale in (1, 1.25, 1.5):
                self.assertIsNotNone(scene.render(scale))
        scene.set_model(replace(model, burn=replace(chart, options=chart.options[:1])), 9)
        self.assertEqual(scene.chart_key, "codex")

    def test_idle_inspection_has_no_prediction_and_keeps_five_hours(self):
        self.tray.agents = []
        chart = self.chart(replace(codex(), stale=True))
        inspection = panel.inspected_chart(chart, "codex:secondary")
        self.assertEqual(inspection.now - inspection.start, 18000)
        line = inspection.series[0]
        self.assertTrue(line.stale)
        self.assertFalse(line.idle)
        self.assertIsNone(line.rate)
        self.assertEqual(panel.burn_points(line, inspection)[1], [])

    def test_selected_model_keeps_both_periods_and_others_as_background(self):
        self.chart(codex(18, 8))
        chart = self.chart(gemini(pool("one", 87, 76), pool("two", 97, 98)))
        self.assertEqual(panel.preferred_chart_key(chart, "codex"), "codex")
        for key in ("codex", "codex:secondary"):
            focused = panel.inspected_chart(chart, key)
            primary, peer, *others = focused.series
            self.assertEqual(primary.key, key)
            self.assertEqual(primary.group, peer.group)
            self.assertTrue(peer.companion)
            self.assertNotEqual(peer.comparison_color, primary.comparison_color)
            self.assertEqual({s.group for s in others}, {"one", "two"})
            self.assertTrue(all(s.background and s.idle and s.rate is None for s in others))
            self.assertGreaterEqual(panel.burn_axis(focused).top, 97)
            self.assertEqual(panel.chart_extra(focused), 0)

    def test_blocked_short_window_does_not_reappear_when_week_reaches_zero(self):
        for item in (codex(80, 0), gemini(pool("one", 80, 0))):
            self.tray.snapshots.clear()
            chart = self.chart(item)
            self.assertEqual([row[3] for row in panel_windows(item, NOW)], [10080])
            self.assertEqual([s.period for s in chart.series], ["每周"])
            self.assertEqual([s.period for s in chart.options], ["每周"])

    def test_single_pool_binding_switch_does_not_join_histories(self):
        first = gemini(pool("one", 65, 73))
        last = gemini(pool("one", 60, 36))
        self.history.record(replace(first, updated_at=NOW-200))
        self.history.record(last)
        chart = self.chart(last)
        self.assertEqual([s.key for s in chart.series], ["gemini:pool:one:10080"])
        self.assertEqual([[p[1] for p in s.points[-2:]] for s in chart.options], [[65, 60], [73, 36]])
        self.assertEqual(tray_icons.icon_windows(last, "A")[0], (36,))
        self.assertNotEqual(refresh_scheduler.figures(last),
                            refresh_scheduler.figures(gemini(pool("one", 58, 36))))

    def test_cursor_follows_plateau_and_uses_post_reset_height(self):
        line = panel.BurnSeries("A", 0, ((1, 10), (9000, 10), (9000, 100), (9500, 90)))
        chart = panel.BurnChart(0, 11000, 10000, (line,))
        axis = panel.burn_axis(chart)
        self.assertIsNone(panel.cursor_level(chart, 0))
        self.assertAlmostEqual(panel.cursor_level(chart, 4500), axis.position(10))
        self.assertEqual(panel.cursor_level(chart, 9000), axis.position(100))
        self.assertAlmostEqual(panel.cursor_level(chart, 9250), axis.position(90) / 2)
        self.assertIsNone(panel.cursor_level(chart, 9600))

    def test_resorting_and_removing_one_pool_keeps_the_other(self):
        a, b = pool("a", 72, 80), pool("b", 73, 79)
        for i, pools in enumerate(((a, b), (b, a), (pool("a", 70, 80),))):
            snap = replace(gemini(*pools), updated_at=NOW-10+i)
            self.assertTrue(self.tray.accept_snapshot("gemini", snap, "sync:device"))
        self.assertEqual([s.used for s in self.history.samples("gemini:pool:a:300")], [28, 28, 30])

    def test_period_change_is_confirmed_by_a_direct_read_only(self):
        short = codex(0)
        week = QuotaSnapshot("codex", "Codex", 10080, 1, 99, NOW+590000, NOW+1, False, None, account="a")
        self.tray.accept_snapshot("codex", short, "refresh")
        for source in ("session record", "sync:other"):
            self.assertFalse(self.tray.accept_snapshot("codex", week, source))
        self.assertTrue(self.tray.accept_snapshot("codex", week, "refresh"))
        self.assertFalse(self.tray.accept_snapshot("codex", replace(short, updated_at=NOW+2), "session record"))
        self.assertFalse(tray_app.reset_changes(short, week, NOW))
        self.assertEqual([s.used for s in self.history.samples("codex:weekly")], [1])
        self.assertEqual([s.used for s in self.history.samples("codex")], [100])
        self.assertIsNone(week.secondary_remaining_percent)

    def test_legacy_weekly_cycle_moves_once_including_final_hours(self):
        reset = NOW + 100
        rows = [[NOW-600000, 100, NOW-599000], [NOW-500000, 25, reset], [NOW, 93, reset]]
        self.path.write_text(json.dumps({"series": {"codex": rows}}), encoding="utf-8")
        data = QuotaHistory(self.path)
        data.save(force=True)
        for history in (data, QuotaHistory(self.path)):
            self.assertEqual([s.used for s in history.samples("codex")], [100])
            self.assertEqual([s.used for s in history.samples("codex:weekly")], [25, 93])

    def test_newer_sync_account_cannot_be_overwritten_by_inflight_refresh(self):
        self.tray.accept_snapshot("codex", codex(), "refresh")
        self.tray.update_ui, self.tray.announce_resets = Mock(), Mock()
        new = replace(codex(12), account="b", updated_at=NOW+1)

        def collect(keys, previous):
            self.tray.accept_snapshot("codex", new, "sync:device")
            return {"codex": replace(codex(), updated_at=NOW+2)}
        with patch("tray_app.collect", collect):
            self.tray.refresh_providers(["codex"])
        self.assertIs(self.tray.snapshots["codex"], new)
        self.assertEqual([s.used for s in self.history.samples("codex")], [88])

    def test_held_and_stale_readings_never_replace_newer_values_in_history(self):
        self.tray.accept_snapshot("codex", codex(), "refresh")
        held = replace(codex(3), held=True, error="held", updated_at=NOW-2)
        self.assertFalse(self.tray.accept_snapshot("codex", held, "refresh"))
        self.assertFalse(self.history.record(replace(codex(54), stale=True, updated_at=NOW+2)))
        self.assertEqual(self.tray.snapshots["codex"].remaining_percent, 76)
        self.assertEqual([s.used for s in self.history.samples("codex")], [24])

    def test_zero_and_positive_sub_percent_balances_are_distinct(self):
        for value, text in ((0.02, "<0.1"), (0.1, "0.1"), (0.4, "0.4")):
            snap = codex(value)
            self.assertEqual(percent_number(value), text)
            self.assertFalse(self.tray.codex_quota_mode(snap, NOW))
            self.assertEqual(exhausted_reset(snap), (False, None))
            self.assertIsNone(tray_icons.used_up_until(snap, NOW))
        self.assertTrue(self.tray.codex_quota_mode(codex(0), NOW))

    def test_pool_recovery_obeys_all_periods_but_independent_models(self):
        one = pool("one", 0, 0)
        self.assertEqual(binding_window(one)["window_minutes"], 10080)
        self.assertEqual(exhausted_reset(gemini(one)), (True, NOW+90000))
        self.assertEqual(exhausted_reset(gemini(one, pool("two", 0, 12))), (True, NOW+300))
        self.assertEqual(exhausted_reset(gemini(one, pool("two", 1, 12))), (False, None))

    def test_same_second_correction_and_flat_history_over_left_edge(self):
        self.history.add("x", NOW-20000, 40, None)
        self.history.add("x", NOW, 40, None)
        points, _ = history_curve(self.history.samples("x"), NOW-18000, NOW)
        self.assertEqual(points, [(NOW-18000, 60), (NOW, 60)])
        self.history.add("x", NOW, 42, None)
        self.assertEqual([s.used for s in self.history.samples("x")], [40, 42])

    def test_dense_curve_retains_resets_and_samples_near_the_right_edge(self):
        points = tuple((i, 100 - (i % 70)) for i in range(1200))
        line = self.tray._fit_points(panel.BurnSeries("test", 0, points), 0)
        self.assertEqual(len(line.points), self.tray.CHART_POINTS)
        self.assertEqual(line.points[0], points[0])
        self.assertEqual(line.points[-1], points[-1])
        self.assertIn(points[70], line.points)
        self.assertIn(points[69], line.points)
        self.assertTrue(any(1140 < t < 1189 for t, _ in line.points))

    def test_weekly_only_sessions_after_an_account_switch(self):
        shown = replace(codex(), window_minutes=10080, resets_at=NOW+500000, secondary_resets_at=None)
        with patch.dict(quota_sources.ACCOUNT_SINCE, {"codex": NOW-60}):
            self.assertTrue(self.tray.codex_record_is_ours(shown, shown))
            self.assertFalse(self.tray.codex_record_is_ours(replace(shown, resets_at=NOW+36000), shown))

    def test_older_native_claude_reading_rechecks_restored_cache_once(self):
        now = time.time()
        reset = int(now + 2000)
        cached = QuotaSnapshot("claude", "Claude", 300, 15, 85, reset, now-200, True, None)
        report = {"updated_at": now, "observed_at": now-203,
                  "rate_limits": {"five_hour": {"used_percentage": 15, "resets_at": reset}}}
        confirmed = replace(cached, updated_at=now, stale=False)
        with patch("claude_status.latest", return_value=report), patch("quota_sources.follow_account"), \
                patch.dict(quota_sources._CLAUDE_PROBE, clear=True), patch.dict(quota_sources.ACCOUNT_SINCE, clear=True), \
                patch("quota_sources.WATCHED", frozenset()), patch("quota_sources.ACTIVE", frozenset()), \
                patch("quota_sources._claude_probe", return_value=confirmed) as probe:
            for _ in range(2):
                result = quota_sources.collect(["claude"], {"claude": cached})["claude"]
                self.assertEqual(result.updated_at, now)
                self.assertFalse(result.stale)
            probe.assert_called_once()

    def test_newer_native_claude_reading_confirms_cache_without_probe(self):
        now = time.time()
        reset = int(now + 2000)
        report = {"updated_at": now, "observed_at": now-10,
                  "rate_limits": {"five_hour": {"used_percentage": 16, "resets_at": reset}}}
        with patch("claude_status.latest", return_value=report), patch("quota_sources.WATCHED", frozenset()), \
                patch("quota_sources.ACTIVE", frozenset()), patch.dict(quota_sources._CLAUDE_PROBE, clear=True), \
                patch.dict(quota_sources.ACCOUNT_SINCE, clear=True), patch("quota_sources._claude_probe") as probe:
            self.assertEqual(quota_sources.get_claude_quota(cached_at=now-200).remaining_percent, 84)
            probe.assert_not_called()
