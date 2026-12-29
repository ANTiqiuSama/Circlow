"""Standalone tests using only synthetic session logs and a private snapshot."""
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from usage_ledger import LEDGER_DAYS, SavedLedger, UsageLedger, local_day


class LedgerRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cache = self.root / "usage_ledger.json"
        self.logs = self.root / "projects"
        self.logs.mkdir()
        self.today = local_day(time.time())
        self.now = self.today + 43200
        self.yesterday = local_day(self.today - 43200)
        price = patch("pricing.TABLE.cost", return_value=1.0)
        self.price = price.start()
        self.addCleanup(price.stop)

    def ledger(self):
        return UsageLedger([self.logs], [], None)

    def log(self, name, tokens, day=None):
        moment = datetime.fromtimestamp((day or self.today) + 3600, timezone.utc).isoformat()
        record = {"timestamp": moment, "requestId": name, "message": {
            "id": name, "model": "claude-opus-5-6", "usage": {"output_tokens": tokens}}}
        (self.logs / (name + ".jsonl")).write_text(json.dumps(record) + "\n", encoding="utf-8")

    def seed(self, stamp=None):
        saved = self.ledger()
        saved.refreshed_at = self.now - 3600 if stamp is None else stamp
        saved.totals = {"claude": {self.yesterday: 200, self.today: 300}, "codex": {self.today: 500}}
        saved.costs = {"claude": {self.yesterday: 2.0, self.today: 3.0}, "codex": {self.today: 5.0}}
        saved.save(self.cache)
        return saved

    def test_reload_offline_preserves_days_without_relaxing_mac_freshness(self):
        before = self.seed()
        self.assertIsNone(SavedLedger.load(self.cache, self.now))
        for _ in range(2):
            active = self.ledger()
            self.assertTrue(active.restore_saved(self.cache, self.now))
            self.assertEqual(active.refreshed_at, before.refreshed_at)
            self.assertEqual(active.totals, before.totals)
            active.refresh(self.now)
            active.save(self.cache)
            saved = SavedLedger.load(self.cache, self.now)
            self.assertEqual(saved.totals, before.totals)
            self.assertEqual(saved.costs, before.costs)
            before = saved

    def test_partial_full_and_growing_scans_never_add_the_snapshot(self):
        self.seed()
        self.log("first", 100)
        active = self.ledger()
        active.restore_saved(self.cache, self.now)
        self.price.return_value = 9.0
        active.refresh(self.now)
        self.assertEqual((active.day("claude", self.today), active.cost("claude", self.today)), (300, 3.0))
        self.price.return_value = 1.0
        self.log("second", 200)
        active.refresh(self.now)
        self.assertEqual((active.day("claude", self.today), active.cost("claude", self.today)), (300, 2.0))
        self.log("extra", 40)
        active.refresh(self.now)
        self.assertEqual(active.day("claude", self.today), 340)
        self.assertEqual(active.day("codex", self.today), 500)
        self.assertEqual(active.day("claude", self.yesterday), 200)
        with patch.object(active, "_candidates", return_value=[]):
            active.refresh(self.now)
            self.assertEqual(active.day("claude", self.today), 340)
        active.refresh(self.now)
        self.assertEqual(active.day("claude", self.today), 340)

    def test_replaced_partial_log_is_recounted_and_excludes_future_days(self):
        self.seed()
        self.log("partial", 100)
        active = self.ledger()
        active.restore_saved(self.cache, self.now)
        active.refresh(self.now)
        self.log("recovered", 500)
        (self.logs / "recovered.jsonl").replace(self.logs / "partial.jsonl")
        self.log("tomorrow", 1000, local_day(self.now + 86400))
        active.refresh(self.now)
        self.assertEqual(active.totals["claude"], {self.yesterday: 200, self.today: 500})

    def test_expiry_only_the_original_calendar_window_and_real_days(self):
        self.seed(self.yesterday + 3600)
        active = self.ledger()
        self.assertTrue(active.restore_saved(self.cache, self.now))
        self.assertTrue(active.covers(self.yesterday, self.now))
        self.assertFalse(active.covers(self.today, self.now))
        self.assertEqual(active.totals, {"claude": {self.yesterday: 200}})
        active.refresh(self.now + (LEDGER_DAYS - 1) * 86400)
        self.assertEqual((active.totals, active.costs), ({}, {}))
        self.assertFalse(self.ledger().restore_saved(self.cache, self.now + LEDGER_DAYS * 86400))

    def test_unreadable_snapshot_is_not_replaced_and_is_retried(self):
        self.seed()
        original = self.cache.read_bytes()
        active = self.ledger()
        with patch.object(Path, "read_text", side_effect=PermissionError()):
            self.assertFalse(active.restore_saved(self.cache, self.now))
            active.refresh(self.now)
            active.save(self.cache)
        self.assertEqual(self.cache.read_bytes(), original)
        active.refresh(self.now)
        self.assertEqual(active.day("codex", self.today), 500)

    def test_missing_price_keeps_estimate_until_a_complete_reprice(self):
        self.seed()
        self.log("all", 300)
        active = self.ledger()
        active.restore_saved(self.cache, self.now)
        self.price.return_value = None
        active.refresh(self.now)
        self.assertEqual(active.cost("claude", self.today), 3.0)
        self.price.return_value = 0.5
        active.refresh(self.now)
        self.assertEqual(active.cost("claude", self.today), 0.5)

    def test_no_implicit_restore_and_bad_cache_is_ignored(self):
        self.seed()
        self.log("single", 100)
        raw = self.ledger()
        raw.refresh(self.now)
        self.assertEqual(raw.totals, {"claude": {self.today: 100}})
        self.cache.write_text("{", encoding="utf-8")
        active = self.ledger()
        self.assertFalse(active.restore_saved(self.cache, self.now))
        active.refresh(self.now)
        self.assertEqual(active.totals, raw.totals)
        self.seed(self.now + 10)
        self.assertFalse(self.ledger().restore_saved(self.cache, self.now))
