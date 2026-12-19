"""Quota warnings are not evidence of paid usage, on either desktop frontend."""
import dataclasses
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import mac_menu
import quota_charts
import sync_hub
import tray_app
from forecast import QuotaHistory
from quota_sources import QuotaSnapshot
from tray_app import QuotaTray


class QuotaModeTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.tray = QuotaTray.__new__(QuotaTray)
        self.tray.snapshots = {}
        self.tray.agents = []
        self.tray.performance = {"providers": {}}
        self.tray.agent_groups = SimpleNamespace(compose=lambda agents: [])
        self.tray.tps_monitor = SimpleNamespace(events=[])
        self.tray.history = None

    def reading(self, five=92.0, week=6.0, provider="codex", credits=60_000):
        snapshot = QuotaSnapshot(provider, provider, 300, 100-five, five,
                                 int(self.now+3600), self.now, False, None,
                                 10080, None if week is None else 100-week, week,
                                 int(self.now+4*86400), credits_balance=credits)
        self.tray.snapshots[provider] = snapshot
        self.tray.performance["providers"][provider] = {"active_sessions": 1}
        return snapshot

    def test_positive_windows_never_claim_extra_credit_mode(self):
        for provider in ("codex", "claude", "grok"):
            for five, week in ((92, 6), (6, 92), (1, 1), (0.1, 60), (60, 0.1)):
                with self.subTest(provider=provider, five=five, week=week):
                    self.reading(five, week, provider)
                    model = self.tray.panel(provider)
                    self.assertNotIn("额度模式", model.status)
                    self.assertNotIn("购买额度", model.status)
                    self.assertIn("在工作", model.status)
                    self.assertFalse(any(model.quota_figures))
                    self.assertNotIn("已用完", model.forecast)

    def test_positive_five_hour_window_stays_on_its_own_chart(self):
        with tempfile.TemporaryDirectory() as folder:
            self.tray.history = QuotaHistory(Path(folder) / "history.json")
            for five in (10, 6, 1, 0.1):
                with self.subTest(five=five):
                    self.reading(five, 60)
                    self.assertFalse(self.tray.codex_quota_mode())
                    series = self.tray.burn_chart("codex", self.now).series
                    self.assertEqual([(s.label, s.slot) for s in series], [("Codex · 5 小时", 0)])

    def test_purchased_credits_replace_only_a_truly_empty_window(self):
        self.reading(0, 6)
        self.assertEqual(self.tray.exhausted_state("codex"), ("paid", (0,)))
        model = self.tray.panel("codex")
        self.assertIsNotNone(model.figure_of(0))
        self.assertIsNone(model.figure_of(1))
        self.assertEqual(model.quota[1][1], 6)
        self.assertNotIn("购买额度", model.quota[1][2])
        self.assertNotIn("每周额度已用完", model.forecast)
        self.assertNotIn("4天", model.forecast)  # only the empty 5-hour window must recover

    def test_a_used_up_week_leaves_out_the_five_hours_it_locks(self):
        """With the week at 0 % nothing of the 5-hour window can be used: no "100 %" that says otherwise."""
        import settings_view
        for credits, figure, tone in ((60_000, True, "paid"), (0, False, "blocked")):
            for five in (100, 6, 0):
                with self.subTest(credits=credits, five=five):
                    snapshot = self.reading(five, 0, credits=credits)
                    self.tray.performance["providers"]["codex"]["active_sessions"] = 0
                    self.assertEqual(self.tray.exhausted_state("codex"), (tone, (1,)))
                    model = self.tray.panel("codex")
                    self.assertEqual([(name, item[1]) for name, item in zip(model.quota_names, model.quota)], [("每周", 0)])
                    self.assertEqual(model.figure_of(0) is not None, figure)
                    self.assertEqual(model.tone_of(0), tone)
                    self.assertIn("每周额度已用完", model.forecast)
                    self.assertNotIn("5 小时", model.forecast)
                    self.assertFalse(self.tray.codex_quota_mode())
                    self.assertEqual([row[0] for row in settings_view.detail_quota_rows(snapshot, self.now)], ["每周"])
                    self.assertEqual(len(mac_menu.quota_rows(snapshot, self.now)), 1)
                    self.assertNotIn("100%", tray_app.quota_line(snapshot))

    def test_five_hours_stay_when_they_count_again_before_they_reset(self):
        snapshot = self.reading(60, 0, credits=0)
        back = dataclasses.replace(snapshot, secondary_resets_at=int(self.now + 600))       # the week is back first
        past = dataclasses.replace(snapshot, secondary_resets_at=int(self.now - 5))         # already back, not read yet
        left = dataclasses.replace(snapshot, secondary_remaining_percent=0.4)
        short = dataclasses.replace(snapshot, remaining_percent=0, secondary_remaining_percent=60)
        # A small positive week is still usable. Only its summary is collapsed.
        self.assertEqual(len(quota_charts.detail_windows(left)), 2)
        self.assertEqual([row[0] for row in quota_charts.panel_windows(left)], ["每周"])
        for reading in (back, past, short):
            self.assertEqual(len(quota_charts.panel_windows(reading)), 2)
        unknown = dataclasses.replace(snapshot, resets_at=None, secondary_resets_at=None)
        self.assertEqual([row[0] for row in quota_charts.panel_windows(unknown)], ["每周"])

    def test_each_model_pool_has_its_own_lock(self):
        windows = lambda week: [{"window_minutes": 300, "remaining_percent": 80, "resets_at": self.now + 3600},   # noqa: E731
                                {"window_minutes": 10080, "remaining_percent": week, "resets_at": self.now + 86400}]
        snapshot = dataclasses.replace(self.reading(80, None, "gemini"), pools=[
            {"key": "gemini", "label": "Gemini", "windows": windows(0)}, {"key": "claude_gpt", "label": "Claude/GPT", "windows": windows(40)}])
        self.assertEqual([row[0] for row in quota_charts.detail_windows(snapshot)],
                         ["Gemini · 7 天", "Claude/GPT · 5 小时", "Claude/GPT · 7 天"])

    def test_no_reset_notice_for_five_hours_that_stay_locked(self):
        old = self.reading(0, 0, credits=0)
        new = dataclasses.replace(old, remaining_percent=100, resets_at=int(self.now + 5 * 3600))
        self.assertEqual(tray_app.reset_changes(old, new, self.now), [])
        free = [dataclasses.replace(item, secondary_remaining_percent=50) for item in (old, new)]
        self.assertEqual(len(tray_app.reset_changes(*free, self.now)), 1)

    def test_only_zero_five_hour_plus_work_enables_weekly_mode(self):
        self.reading(0, 60, credits=0)
        self.assertTrue(self.tray.codex_quota_mode())
        self.assertEqual(self.tray.panel("codex").status, "额度模式工作")
        self.tray.performance["providers"]["codex"]["active_sessions"] = 0
        self.assertFalse(self.tray.codex_quota_mode())
        self.assertEqual(self.tray.panel("codex").status, "等待重置")

    def test_stale_or_failed_reading_cannot_enable_weekly_mode(self):
        snapshot = self.reading(0, 60)
        for changes in ({"stale": True}, {"error": "读取超时"}):
            with self.subTest(changes=changes):
                self.tray.snapshots["codex"] = dataclasses.replace(snapshot, **changes)
                self.assertFalse(self.tray.codex_quota_mode())
                self.assertEqual(self.tray.exhausted_state("codex"), (None, ()))

    def test_idle_low_quota_is_only_a_warning(self):
        self.reading(92, 6)
        self.tray.performance["providers"]["codex"]["active_sessions"] = 0
        self.assertEqual(self.tray.panel("codex").status, "接近用尽")
        self.assertFalse(self.tray.codex_quota_mode())

    def test_mac_menu_keeps_positive_percent_with_purchased_credits_available(self):
        for five, week in ((92, 6), (6, 92), (0.1, 6)):
            with self.subTest(five=five, week=week):
                rows = mac_menu.quota_rows(self.reading(five, week), self.now)
                self.assertTrue(all("剩余" in row for row in rows))
                self.assertFalse(any("已用完" in row or "购买额度" in row for row in rows))

    def test_mac_menu_marks_only_actual_zero_as_purchased(self):
        rows = mac_menu.quota_rows(self.reading(0, 6), self.now)
        self.assertIn("购买额度", rows[0])
        self.assertIn("剩余 6%", rows[1])
        self.assertNotIn("购买额度", rows[1])

    def test_legacy_and_current_synced_readings_use_same_mode_decision(self):
        snapshot = self.reading()
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                remote = dataclasses.replace(snapshot, updated_at=self.now+1).to_dict()
                if legacy:
                    # Ignore an older client's presentation fields; recompute from numbers.
                    remote.update(quota_mode=True, status="额度模式工作")
                payloads = {"mac": {"payload": {"snapshots": {"codex": remote}}}}
                taken = sync_hub.merge_snapshots(payloads, "win", self.tray.snapshots,
                                                self.tray.accept_snapshot)
                self.assertEqual(len(taken), 1)
                self.assertNotIn("额度模式", self.tray.panel("codex").status)
                self.tray.snapshots["codex"] = snapshot

    def test_remote_activity_with_positive_quota_shows_working(self):
        self.reading(92, 60)
        local = {"providers": {"codex": {"active_sessions": 0}}}
        remote = {"mac": {"received_at": self.now, "payload": {"label": "Mac", "providers": {
            "codex": {"active": 2, "tps": 40, "age": 0, "tokens_60": 80}}}}}
        self.tray.performance = sync_hub.combine(local, remote, self.now, "win", self.now)
        self.assertEqual(self.tray.panel("codex").status, "2 个在工作")


if __name__ == "__main__":
    unittest.main()
