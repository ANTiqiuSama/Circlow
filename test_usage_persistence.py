"""Damaged records must not hide the rest of a saved usage chart."""
import gzip
import json
import tempfile
import time
import unittest
from dataclasses import astuple, replace
from pathlib import Path
from unittest.mock import patch

from forecast import Sample
from tps_sources import Observation, TpsMonitor
from usage_store import VERSION, UsageStore, WeeklyLedger, local_day


class UsagePersistenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "usage.json.gz"
        self.now = time.time()
        self.day = local_day(self.now)
        self.hour = int(self.now // 3600) * 3600
        self.event = Observation("a", "Codex", "session", "codex", "model", self.now, 100)

    def write(self, **fields):
        payload = {"version": VERSION, **fields}
        self.path.write_bytes(gzip.compress(json.dumps(payload).encode("utf-8")))
        return UsageStore(self.path)

    def test_bad_replies_do_not_hide_older_rows_or_break_monitor_restart(self):
        bad = [None, {}, "wrong", [], [1, 2, 3]]
        for change in ({"identity": []}, {"provider": {}}, {"source": []}, {"model": "\ud800"},
                       {"ended_at": None}, {"ended_at": "yesterday"}, {"ended_at": float("inf")},
                       {"output_tokens": -1}, {"output_tokens": True}, {"output_tokens": None},
                       {"input_tokens": {}}, {"input_tokens": 1.5}, {"cached_tokens": float("nan")},
                       {"native_tps": "fast"}, {"cached_tokens": 10**400},
                       {"count_in_rate": "false"}, {"stream": []}):
            bad.append(astuple(replace(self.event, **change)))
        older = replace(self.event, identity="b", ended_at=self.now - 30)
        store = self.write(raw=[astuple(self.event), *bad, astuple(older)[:7]],
                           hours={"codex": {self.hour: [200, 2]}})
        self.assertEqual(store.restore(self.now), [older, self.event])
        monitor = TpsMonitor(home=self.path.parent, store=store)
        monitor.add(self.event, self.now)
        self.assertEqual(monitor.added_total, 0)
        self.assertEqual(store.hours["codex"][self.hour], [200, 2])
        store.note(replace(self.event, identity="c"))
        self.assertTrue(store.save(self.now, force=True))
        again = UsageStore(self.path)
        self.assertEqual(again.hours["codex"][self.hour], [300, 3])
        self.assertEqual(len(again.restore(self.now)), 3)

    def test_bad_providers_and_individual_totals_do_not_discard_good_slots(self):
        h, d = self.hour, self.day
        store = self.write(
            raw=None,
            hours={"bad": [1], "codex": {h: [100, 1], h-3600: [20], "bad": [7, 1],
                                         h-7200: ["20", "2"], h-10800: [3, -1], h-14400: "12",
                                         h-18000: [1.2, 3], h-21600: [True, 0], h-25200: [None, 1]},
                   "claude": {h: [31, 1]}, "\ud800": {h: [1, 1]}},
            other_days={"broken": None, "gemini": {d: "250", "oops": 2, d-86400: -1},
                        "mimo": {d: 22}},
            other_costs={"broken": [], "gemini": {d: "0.125", d-86400: float("nan")},
                         "mimo": {d: 0.01, d-86400: "inf", d-172800: -0.1}},
            other_since="not a timestamp")
        self.assertEqual(store.hours, {"codex": {h: [100, 1], h-7200: [20, 2]}, "claude": {h: [31, 1]}})
        self.assertEqual(store.days, {"gemini": {d: 250}, "mimo": {d: 22}})
        self.assertEqual(store.costs, {"gemini": {d: 0.125}, "mimo": {d: 0.01}})
        self.assertEqual(store.days_since, d)
        self.assertEqual(store.daily(["gemini", "mimo"], self.now, 1)[0][1], {"gemini": 250, "mimo": 22})

    def test_damaged_sections_are_independent_and_daily_recovery_does_not_double_count(self):
        event = replace(self.event, source="Antigravity CLI", provider="gemini", input_tokens=12, cached_tokens=5)
        raw = [astuple(event), astuple(self.event)]
        broken = self.write(raw=raw, hours="bad", other_days=[], other_costs={"gemini": {self.day: 0.05}})
        self.assertEqual(broken.days, {"gemini": {self.day: 117}})
        self.assertEqual(broken.costs, {"gemini": {self.day: 0.05}})
        intact = self.write(raw=raw, hours=None, other_days={"gemini": {self.day: 500}}, other_costs=False)
        self.assertEqual(intact.days, {"gemini": {self.day: 500}})
        self.assertEqual(intact.restore(self.now), [event, self.event])

    def test_unknown_version_survives_normal_and_exit_saves(self):
        for version in (VERSION + 1, "unknown", True):
            with self.subTest(version=version):
                store = self.write(version=version, custom_field="new data")
                original = self.path.read_bytes()
                store.note(self.event)
                self.assertFalse(store.save(self.now))
                self.assertFalse(store.save(self.now, force=True))
                self.assertEqual(self.path.read_bytes(), original)

    def test_bad_gzip_and_json_are_not_startup_errors(self):
        compressed = gzip.compress(b"short")
        for data in (compressed[:-4], compressed[:10] + b"\x07" + compressed[11:],
                     gzip.compress(b"not json"), gzip.compress(b"[]")):
            self.path.write_bytes(data)
            store = UsageStore(self.path)
            self.assertEqual((store.restore(self.now), store.hours, store.days, store.costs), ([], {}, {}, {}))
            self.assertTrue(store.read_only)
            store.note(self.event)
            self.assertFalse(store.save(self.now, force=True))
            self.assertEqual(self.path.read_bytes(), data)

    def test_missing_file_allows_creation_but_a_read_error_never_replaces_it(self):
        fresh = UsageStore(self.path)
        self.assertFalse(fresh.read_only)
        fresh.note(self.event)
        self.assertTrue(fresh.save(self.now, force=True))
        with patch("gzip.open", side_effect=PermissionError("busy")):
            failed = UsageStore(self.path)
        self.assertTrue(failed.read_only)
        failed.note(replace(self.event, identity="b"))
        self.assertFalse(failed.save(self.now, force=True))
        self.assertEqual(UsageStore(self.path).restore(self.now), [self.event])

    def test_weekly_keeps_intact_weeks_and_providers_after_load_and_merge(self):
        path = self.path.with_name("weekly.json")
        first = {"reset_at": 100000, "used": 41, "tokens": 300}
        last = {"reset_at": 700000, "used": 72, "tokens": 500}
        bad = [None, {}, {"used": 15}, {**first, "used": float("nan")},
               {**first, "reset_at": float("inf")}, {**first, "tokens": "broken"}]
        path.write_text(json.dumps({"windows": {"codex": [first, *bad, last], "oops": "bad",
                                                 "claude": [{"reset_at": 100000, "used": 32}]}}),
                        encoding="utf-8")
        ledger = WeeklyLedger(path)
        self.assertEqual(ledger.recent("codex"), [last, first])
        self.assertEqual(ledger.recent("claude"), [{"reset_at": 100000, "used": 32, "tokens": 0}])
        self.assertTrue(ledger.merge({"claude": [*bad, last]}))
        restored = WeeklyLedger(path)
        self.assertEqual(restored.recent("claude")[0], last)
        self.assertEqual(restored.recent("codex"), [last, first])

    def test_weekly_unreadable_file_is_protected_from_both_local_and_sync_saves(self):
        path = self.path.with_name("weekly.json")
        samples = [Sample(99900, 70, 100000), Sample(100100, 1, 704800)]
        for data in (b"{", b'{"windows":null}', b"[]"):
            path.write_bytes(data)
            ledger = WeeklyLedger(path)
            self.assertTrue(ledger.read_only)
            self.assertTrue(ledger.note("codex", "codex", samples, None))
            self.assertTrue(ledger.merge({"claude": [{"reset_at": 100000, "used": 60}]}))
            self.assertEqual(path.read_bytes(), data)
        path.write_text('{"windows":{}}', encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError("busy")):
            ledger = WeeklyLedger(path)
        self.assertTrue(ledger.read_only)
        self.assertTrue(ledger.note("codex", "codex", samples, None))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"windows":{}}')
