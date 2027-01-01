"""Claude Code's own usage answer and the boundaries of a forced read."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import accounts
from local_files import replace_settings
import quota_sources as q
from refresh_scheduler import RefreshScheduler


class UsageCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = int(time.time())
        self.answer = {"accountUuid": "a", "fetchedAtMs": (self.now - 12) * 1000,
                       "utilization": {"five_hour": self.window(5, 800), "seven_day": self.window(32, 40000)}}
        self.answer["utilization"]["five_hour"]["utilization_precise"] = 4.2
        self.live = q.QuotaSnapshot("claude", "Claude", 300, 8, 92, self.now + 800, self.now, False, None,
                                    10080, 33, 67, self.now + 40000)
        self.enterContext(patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root)}))
        self.enterContext(patch.dict(q._CLAUDE_PROBE, clear=True))
        self.enterContext(patch.dict(q.ACCOUNT_SINCE, clear=True))
        self.enterContext(patch.object(q, "ACTIVE", frozenset()))
        self.enterContext(patch.object(q, "WATCHED", frozenset()))
        self.native = self.enterContext(patch("claude_status.latest", return_value=None))
        self.read_page = q._claude_probe
        self.probe = self.enterContext(patch.object(q, "_claude_probe", return_value=self.live))
        self.save()

    def window(self, pct, seconds):
        return {"utilization": pct, "resets_at": datetime.fromtimestamp(self.now + seconds, timezone.utc).isoformat()}

    def save(self):
        data = {"oauthAccount": {"accountUuid": "a"}, "cachedUsageUtilization": self.answer}
        path = self.root / ".claude.json"
        path.with_suffix(".tmp").write_text(json.dumps(data))
        replace_settings(path.with_suffix(".tmp"), path)

    def test_fresh_dual_window_and_original_timestamp_survive_repeated_looks(self):
        with patch.object(q, "WATCHED", {"claude"}), patch.dict(q.HOVER_STARTED, {"claude": self.now}):
            for _ in range(3):
                item = q.get_claude_quota()
                self.assertEqual((item.used_percent, item.secondary_used_percent), (4.2, 32))
                self.assertEqual(item.updated_at, self.now - 12)
                self.assertEqual(item.account, accounts.key("claude"))
                self.assertEqual((item.resets_at, item.secondary_resets_at), (self.now + 800, self.now + 40000))
        self.probe.assert_not_called()

    def test_status_line_ahead_and_active_verification_from_fresh_saved_answer(self):
        self.native.return_value = {"updated_at": self.now, "rate_limits": {
            "five_hour": {"used_percentage": 8, "resets_at": self.now + 800},
            "seven_day": {"used_percentage": 33, "resets_at": self.now + 40000}}}
        with patch.object(q, "ACTIVE", {"claude"}):
            self.assertEqual(q.get_claude_quota().used_percent, 8)
        self.probe.assert_not_called()

    def test_foreign_future_or_incomplete_data_never_blocks_live_query(self):
        for fields in ({"accountUuid": "b"}, {"fetchedAtMs": True}, {"fetchedAtMs": self.now * 1000 + 60000},
                       {"fetchedAtMs": (self.now - 999) * 1000}, {"utilization": {}}):
            with self.subTest(fields=fields), patch.dict(self.answer, fields):
                self.save()
                q._CLAUDE_PROBE.clear()
                self.assertIs(q.get_claude_quota(), self.live)
        self.assertEqual(self.probe.call_count, 5)

    def test_bad_window_or_passed_reset_is_not_a_new_quota(self):
        for fields in ({"utilization_precise": float("nan")}, {"utilization_precise": True},
                       {"utilization_precise": 101}, {"resets_at": None}, self.window(9, -1)):
            with self.subTest(fields=fields), patch.dict(self.answer["utilization"]["five_hour"], fields):
                self.save()
                self.assertIsNone(q._claude_saved(time.time(), 120, 0))

    def test_manual_held_switch_and_newer_device_readings_bypass_cache(self):
        self.assertIs(q.get_claude_quota(force=True), self.live)
        q._CLAUDE_PROBE["verify"] = True
        self.assertIs(q.get_claude_quota(), self.live)
        q._CLAUDE_PROBE.clear()
        self.assertIs(q.get_claude_quota(cached_at=self.now - 2), self.live)
        q._CLAUDE_PROBE.clear()
        q.ACCOUNT_SINCE["claude"] = self.now - 3
        self.assertIs(q.get_claude_quota(), self.live)
        self.assertEqual(self.probe.call_count, 4)

    def test_click_during_read_forces_only_next_read(self):
        s = RefreshScheduler(["claude"], self.now)
        s.take_due(self.now)
        s.request(None, self.now + 1)
        self.assertFalse(s.forced_read("claude"))
        s.completed("claude", self.live, self.now + 2)
        self.assertEqual(s.take_due(self.now + 2), ["claude"])
        self.assertTrue(s.forced_read("claude"))
        s.completed("claude", self.live, self.now + 5)
        self.assertFalse(s.forced_read("claude"))

    def test_old_precise_sample_does_not_receive_the_page_timestamp(self):
        page = {"window_minutes": 300, "used_percent": 6, "remaining_percent": 94,
                "resets_at": self.now + 800, "secondary_used_percent": 34, "secondary_remaining_percent": 66,
                "secondary_resets_at": self.now + 40000, "secondary_window_minutes": 10080}
        with patch("providers.find_claude", return_value="claude"), patch("cli_quota.read_usage", return_value=page):
            item = self.read_page()
        self.assertEqual((item.used_percent, item.secondary_used_percent), (6, 34))
        self.assertEqual(accounts.claude_usage().fetched, self.now - 12)

    def test_first_sample_can_replace_a_newer_loading_placeholder(self):
        from tray_app import QuotaTray
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"claude": q.placeholder("claude")}
        tray.history = None
        self.assertTrue(tray.accept_snapshot("claude", q.get_claude_quota(), "refresh"))
        self.assertEqual(tray.snapshots["claude"].updated_at, self.now - 12)

    def test_a_click_can_retry_a_failed_refresh_but_hover_does_not_skip_backoff(self):
        q._CLAUDE_PROBE.update(snapshot=self.live, at=self.now, note="limited")
        q._claude_probe_cached(0)
        self.probe.assert_not_called()
        q.get_claude_quota(force=True)
        self.probe.assert_called_once()

    def test_unchanged_rounded_page_keeps_original_precise_sample_and_time(self):
        page = {"window_minutes": 300, "used_percent": 5, "remaining_percent": 95,
                "resets_at": self.now + 800, "secondary_used_percent": 32, "secondary_remaining_percent": 68,
                "secondary_resets_at": self.now + 40000, "secondary_window_minutes": 10080}
        with patch("providers.find_claude", return_value="claude"), patch("cli_quota.read_usage", return_value=page):
            item = self.read_page()
        self.assertEqual((item.used_percent, item.secondary_used_percent), (4.2, 32))
        self.assertEqual(item.updated_at, self.now - 12)

    def test_idle_cache_keeps_unused_window_but_active_and_hover_verify_sooner(self):
        self.answer["fetchedAtMs"] = (self.now - 510) * 1000
        self.answer["utilization"]["five_hour"] = {"utilization": 0, "resets_at": None}
        self.save()
        item = q.get_claude_quota()
        self.assertEqual((item.used_percent, item.resets_at, item.updated_at), (0, None, self.now - 510))
        self.probe.assert_not_called()
        for mode in ("ACTIVE", "WATCHED"):
            with patch.object(q, mode, {"claude"}), patch.dict(q._CLAUDE_PROBE, clear=True):
                self.assertIs(q.get_claude_quota(), self.live)
        self.assertEqual(self.probe.call_count, 2)

    def test_same_size_in_place_account_change_is_not_a_cache_hit(self):
        self.assertIsNotNone(accounts.claude_usage())
        path = self.root / ".claude.json"
        stat = path.stat()
        data = json.loads(path.read_text())
        data["oauthAccount"]["accountUuid"] = "b"
        path.write_text(json.dumps(data))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(path.stat().st_size, stat.st_size)
        self.assertIsNone(accounts.claude_usage())
        self.assertEqual(accounts.key("claude"), accounts._claude(data).key)

    def test_newer_precise_sample_beats_same_rounded_windows(self):
        self.native.return_value = {"updated_at": self.now - 15, "rate_limits": {
            "five_hour": {"used_percentage": 5, "resets_at": self.now + 780},
            "seven_day": {"used_percentage": 32, "resets_at": self.now + 40000}}}
        item = q.get_claude_quota()
        self.assertEqual((item.used_percent, item.updated_at), (4.2, self.now - 12))
        self.probe.assert_not_called()

    def test_simultaneous_cache_write_for_different_reset_cannot_replace_live_page(self):
        self.answer["fetchedAtMs"] = self.now * 1000
        self.save()
        page = dict(window_minutes=300, used_percent=5, remaining_percent=95, resets_at=self.now + 800,
                    secondary_window_minutes=10080, secondary_used_percent=32, secondary_remaining_percent=68,
                    secondary_resets_at=self.now + 41000)
        with patch("time.time", return_value=self.now), patch("providers.find_claude", return_value="claude"), \
                patch("cli_quota.read_usage", return_value=page):
            self.assertEqual(self.read_page().secondary_resets_at, self.now + 41000)
            page["secondary_resets_at"] = self.now + 40000
            self.assertEqual(self.read_page().used_percent, 4.2)

    def test_failure_does_not_turn_older_saved_sample_into_a_success(self):
        failed = q.placeholder("claude", "timeout")
        q._CLAUDE_PROBE.update(snapshot=failed, at=self.now)
        self.assertEqual(q.get_claude_quota().error, "timeout")
        self.probe.assert_not_called()

    def test_collect_bypasses_cache_after_a_held_read_or_newer_device_sample(self):
        for held, age in ((True, 30), (False, 1)):
            with patch.dict(q._CLAUDE_PROBE, clear=True):
                previous = q.replace(self.live, held=held, updated_at=self.now-age)
                item = q.collect(["claude"], {"claude": previous})["claude"]
                self.assertEqual(item.used_percent, 8)
        self.assertEqual(self.probe.call_count, 2)
