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
        path.with_suffix(".tmp").replace(path)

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
