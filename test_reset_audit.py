"""Offline tests with synthetic public tracker observations."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from reset_audit import DAY, record, report
from reset_watch import ResetOutlook

MIDNIGHT = 20_000 * DAY
POST = MIDNIGHT - 600
OLD = MIDNIGHT - DAY


def site(name, p24, p48=None, reset=OLD, signal=False):
    return dict(source=name, raw_24=p24, raw_48=p48, prob_24=93 if signal else p24,
                signal=signal, last_reset_at=reset)


class AuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "nested" / "audit.jsonl"

    def add(self, elapsed, *sites, post=None, due=None, reset=OLD):
        outlook = ResetOutlook("combined", "private", 93, 95, last_reset_at=reset, promise="private",
                               fetched_at=MIDNIGHT + elapsed, readings=list(sites), signal_at=post, deadline=due)
        self.assertTrue(record(self.path, outlook))

    def score(self, sample="announcement", hours=24, sources=("a", "b")):
        return next(row for row in report(self.path)["comparisons"] if
                    (row["sample"], row["hours"], row["sources"]) == (sample, hours, list(sources)))

    def test_first_common_forecast_uses_raw_not_floor_or_rounded_mean(self):
        for elapsed in (0, 0, 600, 1200):
            self.add(elapsed, site("a", 10 if not elapsed else 80, 19, signal=True),
                     site("b", 89, 99), post=POST, due=MIDNIGHT+3600)
        # A second reference to the same deadline is one forecast case.
        self.add(1800, site("a", 90, signal=True), site("b", 95), post=POST+500, due=MIDNIGHT+3600)
        event = MIDNIGHT + 3600
        self.add(4500, site("a", 6, reset=event), site("b", 5, reset=event+500), reset=event+500)
        self.assertEqual(self.score()["pending"], 1)  # wait for the whole window even after a hit
        self.add(2*DAY + 7200, site("b", 6, reset=event+500), reset=event+500)
        audit = report(self.path)
        self.assertEqual((audit["observations"], len(audit["announcements"])), (6, 1))
        self.assertEqual(audit["reset_events"], [OLD, event])
        self.assertEqual(audit["announcements"][0]["forecasts"][0], {
            "at": MIDNIGHT, "hours": 24, "percent": {"a": 10, "b": 89, "mean": 49.5}, "outcome": "hit"})
        self.assertNotIn("private", self.path.read_text(encoding="utf-8"))
        self.assertEqual(self.score()["brier"], {"a": .81, "b": .0121, "mean": .255025})
        self.assertEqual(self.score(hours=48)["brier"]["mean"], .1681)
        self.assertEqual(self.score("daily_utc")["scored"], 1)
        self.assertEqual(self.score()["hits"], 1)

    def test_only_first_common_observation_counts_even_if_polls_are_frequent(self):
        self.add(20, site("a", 50, signal=True), post=POST)
        self.add(60, site("a", 10, signal=True), site("b", 30), post=POST)
        self.add(600, site("a", 90, signal=True), site("b", 90), site("c", 60), post=POST)
        self.add(DAY+4000, site("a", 0), site("b", 0), site("c", 0))
        self.assertEqual(self.score()["brier"], {"a": .01, "b": .09, "mean": .04})
        self.assertEqual(self.score(sources=("a", "b", "c"))["brier"]["mean"], .64)
        self.assertEqual(self.score(hours=48)["matched"], 0)
        self.assertEqual(self.score("daily_utc")["matched"], 1)

    def test_timeout_cannot_be_counted_as_a_miss(self):
        self.add(0, site("a", 50, 70, signal=True), site("b", 30, 50), post=POST)
        self.add(DAY+60, site("a", 10), dict(source="b", prob_24=None, signal=True))
        self.assertEqual(self.score()["unknown"], 1)
        self.assertIsNone(self.score()["brier"]["mean"])
        self.add(DAY+6000, site("b", 21))
        self.assertEqual(self.score()["scored"], 1)
        self.assertEqual(self.score()["hits"], 0)
        self.assertEqual(self.score(hours=48)["pending"], 1)
        self.add(3*DAY, site("a", 10, reset=MIDNIGHT+3*DAY), site("b", 10), reset=MIDNIGHT+3*DAY)
        self.assertEqual(self.score(hours=48)["unknown"], 1)

    def test_reset_in_second_day_only(self):
        self.add(0, site("a", 10, 20, signal=True), site("b", 30, 80), post=POST)
        self.add(DAY, site("a", 10), site("b", 15))
        event = MIDNIGHT + 2*DAY
        self.add(2*DAY, site("a", 10, reset=event), reset=event)
        self.assertEqual(self.score()["hits"], 0)
        self.assertEqual(self.score(hours=48)["hits"], 1)
        self.assertEqual(self.score(hours=48)["brier"]["mean"], .25)

    def test_legacy_data_partial_lines_and_cached_readings(self):
        self.assertEqual(report(self.path)["observations"], 0)
        self.path.parent.mkdir()
        self.path.write_bytes(b'null\n{"partial"\n\xfe')
        self.add(0, dict(source="a", prob_24=50), dict(source="b", prob_24=45),
                 dict(source="c", prob_24=93, signal=True), dict(source="d", raw_24=None, prob_24=92),
                 dict(source="e", raw_24=200), dict(source="not@public", raw_24=2))
        self.assertEqual(self.score("daily_utc")["matched"], 1)
        result = report(self.path)
        self.assertEqual(result["observations"], 1)
        self.assertEqual(len(result["comparisons"]), 4)
        json.dumps(result, allow_nan=False)
        self.assertFalse(record(self.path, None))

    def test_expired_announcement_cannot_be_scored_retroactively(self):
        self.add(60, site("a", 5, signal=True), site("b", 10), post=POST, due=MIDNIGHT)
        self.assertEqual(self.score()["matched"], 0)
        self.assertEqual(self.score("daily_utc")["matched"], 1)

    def test_next_round_ignores_delayed_report_about_previous_reset(self):
        due = MIDNIGHT + DAY
        earlier = MIDNIGHT + 110
        for at, latest in ((MIDNIGHT + 60, OLD), (MIDNIGHT + 120, earlier)):
            outlook = ResetOutlook("s", "p", 10, 20, fetched_at=at, last_reset_at=latest,
                                   signal_at=MIDNIGHT, deadline=due, readings=[
                                       site("a", 50, 60, latest, signal=True), site("b", 20, 40, latest)])
            outlook.next_round = True
            self.assertTrue(record(self.path, outlook))
        self.add(DAY+300, site("a", 10, reset=earlier), site("b", 20, reset=earlier), reset=earlier)
        self.assertEqual(self.score()["scored"], 1)
        self.assertEqual(self.score()["hits"], 0)
        self.assertEqual(report(self.path)["announcements"][0]["observed_at"], MIDNIGHT + 60)
