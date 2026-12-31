"""End-to-end regressions for the shared chart, Mac picker and quota readers."""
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

    @patch("time.time", return_value=NOW)
    def test_mac_codex_duration_panel_omits_usage_advice_but_keeps_card_notice(self, _clock):
        self.tray.compact_resets = False
        self.tray.agents = []
        self.tray.snapshots = {"codex": codex()}
        self.tray.reset_outlook = reset_watch.ResetOutlook("source", "page", 93, 96, fetched_at=NOW,
                                                           signal_at=NOW-120, deadline=NOW+1800)
        self.tray.spare_hints = lambda now: (("spare", "codex", "优先用 Codex"),)
        self.tray.claude_card_hint = lambda now: "Claude 重置卡今天到期"
        model = self.tray.panel("codex")
        self.assertIsNotNone(model.quota_plan)
        self.assertEqual([text for kind, _, text in model.hints if kind == "spare"], ["Claude 重置卡今天到期"])
        self.tray.reset_outlook = None
        self.assertIn("优先用 Codex", [text for _, _, text in self.tray.panel("codex").hints])

    @patch("time.time", return_value=NOW)
    def test_official_gold_excludes_probabilities_expired_notices_and_other_providers(self, _clock):
        self.tray.agents = []
        self.tray.snapshots = {"codex": codex(), "claude": replace(codex(), provider="claude")}
        live = reset_watch.ResetOutlook("source", "page", 99, 99, fetched_at=NOW, signal_at=NOW-120,
                                        deadline=NOW+1800)
        self.tray.reset_outlook = live
        model = self.tray.panel("codex")
        self.assertTrue(model.reset_announced)
        self.assertEqual(model.announced_slots, (1,))  # The 5h window resets sooner, on its usual schedule.
        native = mac_engine.panel_view(model, NOW)
        self.assertEqual(native["color"], "#f1ce79")
        self.assertNotEqual(native["columns"][0]["color"], "#f1ce79")
        self.assertEqual(native["columns"][1]["color"], "#f1ce79")
        self.assertFalse(self.tray.panel("claude").reset_announced)
        self.tray.reset_outlook = replace(live, deadline=None)
        undated = self.tray.panel("codex")
        self.assertTrue(undated.reset_announced)
        self.assertTrue(mac_engine.panel_view(undated, NOW)["reset_announced"])
        self.assertEqual(undated.announced_slots, (1,))
        self.assertEqual(undated.quota[1][0], "官方重置")
        self.assertEqual(undated.quota_resets, (NOW+600, NOW+86000))
        self.assertNotEqual(undated.quota[0][0], "官方重置")
        self.assertIsNone(undated.quota_plan)
        for change in (dict(signal_at=None), dict(banked=True), dict(fetched_at=NOW-reset_watch.STALE_SECONDS-1),
                       dict(deadline=NOW), dict(last_reset_at=NOW-10)):
            with self.subTest(change=change):
                self.tray.reset_outlook = replace(live, **change)
                regular = self.tray.panel("codex")
                self.assertFalse(regular.reset_announced)
                self.assertEqual(regular.announced_slots, ())
                self.assertNotEqual(mac_engine.panel_view(regular, NOW)["color"], "#f1ce79")

    @patch("time.time", return_value=NOW)
    def test_undated_official_week_has_no_invented_countdown(self, _clock):
        self.tray.agents = []
        week = QuotaSnapshot("codex", "Codex", 10080, 39, 61, NOW+6*86400, NOW, False, None)
        self.tray.snapshots = {"codex": week}
        self.tray.reset_outlook = reset_watch.ResetOutlook("willcodexreset.com", reset_watch.RADAR_PAGE,
                                                          89, 99, fetched_at=NOW, signal_at=NOW-120,
                                                          signal_expires_at=NOW+36000)
        self.tray.compact_resets = True
        model = self.tray.panel("codex")
        self.assertEqual(model.quota[0][:2], ("官方重置", 61))
        self.assertEqual(model.quota_resets, (week.resets_at,))
        self.assertIsNone(model.quota_plan)
        self.assertIn("时间待定", self.tray.reset_detail(NOW))
        self.assertIn("重置时间待定", model.forecast)
        with patch.object(self.tray, "window_outlooks", return_value=[
                ("每周", tray_app.Forecast("danger", "", 60, NOW+1800, True), 61, week.resets_at, 10080)]):
            message, tone = self.tray.headline_forecast("codex")
            self.assertEqual(tone, "danger")
            self.assertIn("用完", message)
            self.assertIn("时间待定", message)
            self.assertNotIn("早于重置", message)
        self.tray.snapshots["codex"] = replace(week, remaining_percent=0, used_percent=100)
        self.assertIn("已用完", self.tray.headline_forecast("codex")[0])
        self.assertIn("时间待定", self.tray.headline_forecast("codex")[0])
        self.tray.snapshots["codex"] = week
        self.assertFalse(self.tray._menu_time("codex")[1])
        scene = panel.Scene()
        scene.set_model(model, 0)
        from test_plan_readings import render
        for scale in (1, 1.25, 1.5, 2):
            self.assertEqual(render(scene, scale)["官方重置"][0][1], panel.RESET_GOLD)
        self.tray.compact_resets = False
        native = mac_engine.panel_view(self.tray.panel("codex"), NOW)
        self.assertEqual(native["columns"][0]["plan_label"], "官方重置")
        self.assertEqual(native["columns"][0]["reset_at"], week.resets_at)
        self.assertFalse(native["quota_reset"])
        self.assertIn("时间待定", native["banner"])

    @patch("time.time", return_value=NOW)
    def test_windows_reset_hint_requires_a_decision_and_keeps_the_aa_row(self, _clock):
        self.tray.compact_resets = True
        self.tray.agents = []
        week = QuotaSnapshot("codex", "Codex", 10080, 40, 60, NOW+6*86400, NOW, False, None)
        self.tray.snapshots = {"codex": week, "claude": replace(codex(), provider="claude")}
        outlook = reset_watch.ResetOutlook("source", "page", 93, 96, fetched_at=NOW, signal_at=NOW-120,
                                          deadline=NOW+1800)
        self.tray.reset_outlook = outlook
        for provider in ("codex", "claude"):
            card = self.tray.panel(provider)
            self.assertEqual((card.banner, card.banner_alert, panel.header_offset(card)), ("", "", 32))
            notices = [text for _, _, text in card.hints if "预告" in text]
            self.assertEqual(len(notices), 1)
        codex_card, claude_card = self.tray.panel("codex"), self.tray.panel("claude")
        self.assertEqual(codex_card.hints, claude_card.hints)
        for size in (96, 320):
            for position in (panel.chart_top, panel.footer_middle, panel.panel_height, panel.gear_center):
                self.assertEqual(position(codex_card, size), position(claude_card, size))
        self.assertIn("周额度现剩 60%", self.tray.codex_reset_hint(NOW))
        for attrs in ({"signal_at": None}, {"banked": True}, {"deadline": None}, {"deadline": NOW},
                      {"deadline": NOW+7200}, {"fetched_at": NOW-20000}, {"last_reset_at": NOW-5}):
            self.tray.reset_outlook = replace(outlook, **attrs)
            self.assertEqual(self.tray.codex_reset_hint(NOW), "")
            self.assertFalse(self.tray.panel("claude").banner)
        self.tray.reset_outlook = outlook
        for attrs in ({"stale": True}, {"held": True}, {"error": "offline"}, {"updated_at": NOW-7201},
                      {"resets_at": NOW+600}, {"remaining_percent": 12}):
            self.tray.snapshots["codex"] = replace(week, **attrs)
            self.assertEqual(self.tray.codex_reset_hint(NOW), "")
        self.tray.snapshots["codex"] = week
        for i in range(7):
            self.history.add("codex:weekly", NOW-3600+i*600, 34+i, week.resets_at)
        self.assertIn("约剩 57%", self.tray.codex_reset_hint(NOW))
        self.tray.snapshots["codex"] = replace(week, remaining_percent=2, used_percent=98)
        self.assertIn("约 ", self.tray.codex_reset_hint(NOW))
        self.assertIn("用完", self.tray.codex_reset_hint(NOW))
        blocked = replace(week, remaining_percent=0, used_percent=100)
        self.tray.snapshots["codex"] = blocked
        self.assertIn("已用完", self.tray.codex_reset_hint(NOW))
        self.tray.notify = Mock()
        self.tray.reset_outlook = None
        fresh = replace(week, remaining_percent=100, used_percent=0, resets_at=NOW+7*86400)
        self.tray.snapshots["codex"] = fresh
        self.tray.announce_resets("codex", blocked, fresh, NOW)
        self.assertIn("恢复可用", self.tray.codex_reset_hint(NOW+1))
        self.assertEqual(self.tray.codex_reset_hint(NOW+180), "")
        self.tray.snapshots["codex"] = blocked
        self.assertEqual(self.tray.codex_reset_hint(NOW+2), "")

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
        self.assertTrue(model.header[5][0][0].endswith("前重置"))
        self.assertNotIn("每周", model.header[5][0][0])                 # its only window: the time alone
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
        self.assertEqual(len(model.quota_plan.rows), 1)
        reading = model.quota_plan.rows[0]
        self.assertEqual(reading.heading, model.quota_plan.notice)
        self.assertIn("周额度 · 官方预告", reading.hint)
        self.assertEqual((reading.estimate, reading.compact), ("重置时约剩 48%", "届时约剩 48%"))
        self.assertEqual((model.banner, model.banner_alert), ("", ""))
        wire = mac_engine.panel_view(model, NOW)
        self.assertEqual((wire["forecast"], wire["banner"], wire["columns"][0]["estimate"]),
                         ("", "", "重置时约剩 48%"))
        self.assertIn("前重置", wire["quota_reset"])
        self.assertFalse(wire["shared_reset"])
        self.assertEqual(wire["columns"][0]["plan_label"], wire["quota_reset"])
        self.assertEqual(wire["columns"][0]["estimate_short"], reading.compact)
        self.assertEqual(model.burn.series[0].reset_at, due)
        self.assertEqual(mac_engine.panel_view(model, NOW)["columns"][0]["reset_at"], due)
        self.assertIn("预告", self.tray.menu_reset("codex"))
        self.assertIn("预告", mac_menu.quota_rows(item, NOW, due)[0])
        rows = settings_view.detail_quota_rows(item, NOW, due)
        self.assertIsNone(rows[0][3])
        self.assertIn("预告", rows[0][2])
        self.assertNotIn("超前", rows[0][2])
        trend = settings_view.quota_trends(self.tray.snapshots, self.history, {}, NOW, {"codex": due})[0]
        self.assertEqual(trend.reset, due)
        self.assertFalse(trend.runs_out)
        self.assertEqual(self.tray.snapshots["codex"].resets_at, regular)
        self.assertEqual({s.resets_at for s in self.history.samples("codex:weekly")}, {regular})
        for attrs in ({"banked": True}, {"deadline": None}, {"deadline": NOW},
                      {"last_reset_at": NOW-30}, {"fetched_at": NOW-20000}, {"signal_at": None}):
            with self.subTest(attrs=attrs):
                self.tray.reset_outlook = replace(reset_watch.ResetOutlook("s", "p", 99, 99, fetched_at=NOW,
                                                                          signal_at=NOW-120, deadline=due), **attrs)
                card = self.tray.panel("codex")
                self.assertEqual(card.quota_resets, (regular,))
                self.assertIsNone(card.quota_plan)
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
        self.assertIn("5h 限额 · ", model.quota_plan.rows[0].hint)
        self.assertIn("周额度 · ", model.quota_plan.notice)
        self.assertEqual([row.estimate for row in model.quota_plan.rows], ["", ""])   # no history
        self.assertIsNone(self.tray.panel("claude").quota_plan)
        self.assertEqual(self.tray.panel("claude").quota_resets, (NOW+600, NOW+86000))
        self.assertEqual([s.reset_at for s in model.burn.options if s.key.startswith("codex")], [NOW+600, NOW+900])
        self.tray.reset_outlook.deadline = NOW+300
        self.chart(codex(80, 1))
        low = self.tray.panel("codex")
        self.assertEqual((low.quota_names, low.quota_minutes, low.quota_resets), (("每周",), (10080,), (NOW+300,)))
        self.assertEqual(low.tone_of(0), "low")
        self.assertIn("5分钟", low.forecast)
        self.assertEqual(low.quota_plan.rows[0].heading, low.quota_plan.notice)

    @patch("time.time", return_value=NOW)
    def test_windows_restores_both_countdowns_and_keeps_the_chart_and_footer(self, _clock):
        self.tray.compact_resets = True
        self.tray.reset_outlook = reset_watch.ResetOutlook("s", "p", 50, 50, fetched_at=NOW,
                                                         signal_at=NOW-100, deadline=NOW+2700)
        item = replace(codex(9, 24), resets_at=NOW+7200)
        for i in range(7):
            self.history.add("codex", NOW-3600+i*600, 71+i*20/6, item.resets_at)
            self.history.add("codex:secondary", NOW-3600+i*600, 56+i*20/6, item.secondary_resets_at)
        self.chart(item)
        card = self.tray.panel("codex")
        rows = card.quota_plan.rows
        self.assertEqual([r.heading for r in rows], ["5h", "每周"])
        self.assertTrue(card.quota_plan.shared)
        self.assertEqual(card.quota_plan.urgent, 0)
        self.assertIn(time.strftime("%H:%M", time.localtime(NOW+27*60)), rows[0].estimate)
        self.assertIn("用完", rows[0].estimate)
        self.assertEqual(rows[1].estimate, "重置时约剩 9%")
        self.assertNotIn("周额度", card.quota_plan.notice)
        self.assertEqual(len(card.burn.series), 1)
        live = replace(card.burn.series[0], idle=False, rate=20)
        card = replace(card, burn=replace(card.burn, series=(live,)))
        scene = panel.Scene()
        scene.set_model(card, 0)
        for scale in (1, 1.25, 1.5, 2):
            words = []
            draw_text = panel.ImageDraw.ImageDraw.text
            def record(draw, xy, text, *args, **kw):
                words.append(text)
                return draw_text(draw, xy, text, *args, **kw)
            with patch.object(panel.ImageDraw.ImageDraw, "text", record):
                scene.render(scale)
            self.assertEqual(words.count("45分钟"), 2)
            self.assertIn("接近用尽", words)
            self.assertIn("宽裕 24%", words)
            self.assertNotIn("超前 6%", words)  # never overprint a low-balance warning
            self.assertIn(card.forecast, words)
            self.assertNotIn("官方预告", words)
            self.assertNotIn("5h · " + card.quota_plan.notice, words)
            self.assertNotIn("每周 · " + card.quota_plan.notice, words)
            self.assertTrue(any("预告" in text and "用完" in text for text in words))
        gear = panel.gear_center(card, scene.field.value)
        self.assertEqual(panel.field_top(card), panel.field_top(replace(card, quota_plan=None)))
        self.assertEqual(gear, panel.gear_center(replace(card, quota_plan=None), scene.field.value + 100))
        self.assertEqual(gear[1], panel.PAD + panel.header_offset(card) + 9)
        self.assertFalse(panel.over_banner(card, (gear[0], gear[1] - panel.GEAR_HIT)))
        self.assertFalse(scene.over_gear((gear[0], panel.field_top(card) - 24)))
        scene.step(1, gear, True, False)
        self.assertIn(("settings",), scene.step(1.1, gear, False, False))
        for bad in (replace(item, stale=True), replace(item, held=True), replace(item, error="offline"),
                    replace(item, used_percent=100, remaining_percent=0, credits_balance=100)):
            self.chart(bad)
            self.assertIsNone(self.tray.panel("codex").quota_plan)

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
                overview = {s.key: s for s in chart.series}
                self.assertEqual(overview["claude:secondary"].points[-1][1], left)
                self.assertEqual(set(overview), {"codex", "claude:secondary"})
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
        self.assertIn("claude", [s.key for s in chart.series])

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

    def test_windows_overview_ignores_mac_picker_and_keeps_zooming_across_refreshes(self):
        self.chart(codex())
        chart = self.chart(replace(codex(), provider="claude", label="Claude"))
        chart = replace(chart, start=NOW-600, end=NOW+60)
        model = panel.PanelModel("codex", "C", "Codex", "", (), None, (), burn=chart)
        scene = panel.Scene()
        scene.set_model(model, 1)
        self.assertEqual(len(chart.options), 4)
        self.assertEqual(scene.model.burn.options, ())
        self.assertEqual(panel.chart_extra_for(model), panel.chart_extra(chart))
        self.assertEqual(panel.CHART_H, 64 + panel.CHART_AXIS)
        xy = (70, panel.chart_top(model, scene.field.value)+8)
        with patch.object(panel, "burn_sprite", wraps=panel.burn_sprite) as render:
            for i, (elapsed, minutes) in enumerate(((0, 10), (1.3, 30), (3, 30), (5, 120), (9, 300))):
                if i == 2:
                    scene.set_model(replace(model, provider="claude", letter="A"), 1+elapsed)
                for down in (True, False):
                    self.assertEqual(scene.step(1+elapsed, xy, down, False), [])
                for scale in (1, 1.25, 1.5, 2):
                    scene.render(scale)
                    drawn = render.call_args.args[0]
                    self.assertEqual(drawn.now - drawn.start, minutes*60)
                    self.assertEqual({line.key for line in drawn.series}, {"codex", "claude"})

    def test_idle_mac_alternative_and_windows_series_have_no_projection(self):
        self.tray.agents = []
        chart = self.chart(replace(codex(), stale=True))
        wire = mac_engine.chart_view(chart, NOW)
        for line in wire["series"] + wire["alternatives"]:
            self.assertTrue(line["stale"])
            self.assertIsNone(line["rate"])
            self.assertEqual(line["forecast"], [])
        self.assertEqual(panel.burn_points(chart.series[0], chart)[1], [])

    def test_model_pool_overview_and_mac_periods_are_independent(self):
        self.chart(codex(18, 8))
        chart = self.chart(gemini(pool("one", 87, 76), pool("two", 97, 98)))
        self.assertEqual({s.key for s in chart.series}, {"codex", "gemini:pool:one:10080", "gemini:pool:two:300"})
        wire = mac_engine.chart_view(chart, NOW)
        for group in ("Codex", "one", "two"):
            self.assertEqual({s["window_minutes"] for s in wire["series"] + wire["alternatives"]
                              if s["group"] == group}, {300, 10080})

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
        with patch("accounts.claude_usage", return_value=None), patch("claude_status.latest", return_value=report), patch("quota_sources.follow_account"), \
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
        with patch("accounts.claude_usage", return_value=None), patch("claude_status.latest", return_value=report), patch("quota_sources.WATCHED", frozenset()), \
                patch("quota_sources.ACTIVE", frozenset()), patch.dict(quota_sources._CLAUDE_PROBE, clear=True), \
                patch.dict(quota_sources.ACCOUNT_SINCE, clear=True), patch("quota_sources._claude_probe") as probe:
            self.assertEqual(quota_sources.get_claude_quota(cached_at=now-200).remaining_percent, 84)
            probe.assert_not_called()
