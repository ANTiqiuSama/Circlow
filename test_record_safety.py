import gzip
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import forecast
import record_safety
import settings_view
import settings_window


class RecordSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "history.json"
        self.samples = {"series": {"codex": [[5, 2, 100], [7, 3, 100]]}}
        self.path.write_text(json.dumps(self.samples), encoding="utf-8")
        self.backups = self.root / "record-backups"

    def test_restore_after_update_only_known_files_and_no_rollback_of_later_data(self):
        usage = self.root / "usage.json.gz"
        usage.write_bytes(gzip.compress(b'{"version":1,"hours":{"codex":{"0":[5,1]}}}'))
        for name in ("settings.json", "state.json", "sync.json"):
            (self.root / name).write_text("{}", encoding="utf-8")
        record_safety.checkpoint(self.root, startup_build="old")
        self.assertEqual({i.name for i in (self.backups/"latest").iterdir()}, {"history.json", "usage.json.gz"})
        old = self.path.read_bytes()
        saved = usage.read_bytes()
        self.path.unlink()
        usage.write_bytes(b"truncated")
        record_safety.checkpoint(self.root, startup_build="new")
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(usage.read_bytes(), saved)
        self.assertEqual(next((self.backups/"damaged").iterdir()).read_bytes(), b"truncated")
        h = forecast.QuotaHistory(self.path)
        h.add("codex", 8, 4, 100)
        self.assertTrue(h.save(force=True))
        record_safety.checkpoint(self.root, startup_build="new")
        self.assertEqual((self.backups/"before-upgrade"/"history.json").read_bytes(), old)
        self.assertEqual([s.used for s in forecast.QuotaHistory(self.path).samples("codex")], [2, 3, 4])
        future = gzip.compress(b'{"version":77,"hours":{"future":{}}}')
        usage.write_bytes(future)
        record_safety.checkpoint(self.root, startup_build="third")
        self.assertEqual(usage.read_bytes(), future)

    def test_partial_history_does_not_become_the_pre_upgrade_backup(self):
        original = self.path.read_bytes()
        record_safety.checkpoint(self.root, startup_build="first")
        self.samples["series"]["bad"] = [None]
        self.path.write_text(json.dumps(self.samples))
        record_safety.checkpoint(self.root, startup_build="next")
        for folder in ("latest", "before-upgrade"):
            self.assertEqual((self.backups / folder / "history.json").read_bytes(), original)
        self.assertIn("bad", json.loads(self.path.read_text())["series"])

    def test_corrupt_row_is_local_and_unreadable_files_are_preserved(self):
        self.samples["series"]["other"] = [[1, 3, None], [2], None, [4, "nan", 7], [5, 8, None]]
        self.path.write_text(json.dumps(self.samples))
        h = forecast.QuotaHistory(self.path)
        self.assertEqual([s.used for s in h.samples("other")], [3, 8])
        self.assertEqual(len(h.samples("codex")), 2)
        self.path.write_bytes(b'{"series":')
        h = forecast.QuotaHistory(self.path)
        h.add("codex", 20, 5, 100)
        self.assertFalse(h.save(force=True))
        self.assertEqual(self.path.read_bytes(), b'{"series":')

    def test_dense_sampling_preserves_both_ends_of_history_and_reset_boundaries(self):
        rows = [forecast.Sample(n * 100, n % 100, 700000 if n < 501 else 800000) for n in range(14000)]
        kept = forecast._retained(rows)
        self.assertLessEqual(len(kept), forecast.KEEP_SAMPLES)
        self.assertEqual((kept[0], kept[-1]), (rows[0], rows[-1]))
        self.assertIn(rows[500], kept)
        self.assertIn(rows[501], kept)
        self.assertEqual(kept[-500:], rows[-500:])
        rows.append(forecast.Sample(32*86400, 5, None))
        self.assertGreaterEqual(forecast._retained(rows)[0].at, 86400)

    def test_saved_long_range_is_not_overridden_by_a_pre_restart_burst(self):
        for minutes in (1440, 10080):
            window = SimpleNamespace(chart_minutes=minutes, zoom_dismissed=None)
            with patch("settings_view.burst", return_value=settings_view.Burst(900, 100)) as run:
                span = settings_window.SettingsWindow._chart_span(window, {}, [], 1000, ["codex"])
            run.assert_not_called()
            self.assertEqual(span, minutes)

    def test_loading_the_daily_board_does_not_replace_saved_counts_with_partial_live_data(self):
        store = SimpleNamespace(daily=lambda *args: [(1, {"claude": 900}, True)],
                                daily_costs=lambda *args: [{"claude": 3.5}])
        app = SimpleNamespace(usage=store, usage_ledger=object(), tps_monitor=SimpleNamespace(ledger=None),
                              performance={"providers": {"claude": {"today_tokens": 20, "today_cost": 0.1}}})
        rows, costs = settings_view.daily_usage(app, ["claude"], 1)
        self.assertEqual((rows[0][1]["claude"], costs[0]["claude"]), (900, 3.5))
