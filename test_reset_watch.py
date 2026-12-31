import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import reset_watch
from reset_watch import ResetOutlook, fetch_outlook, panel_line, parse_codex_reset, parse_willcodexreset, parse_willreset

WILLRESET = {"answer": "promised", "fetched_at": "2026-10-19T04:18:22.032775575Z", "last_reset_at": "2026-10-17T21:12:21Z",
             "last_reset_id": "2111566005684289735", "last_reset_text": "Direct usage reset", "prob_24": 71, "prob_48": 81,
             "promise_active": True, "promise_quote": "Done", "status": "none"}
CODEX_RESET = {"probabilities": {"rounded_24h": 45, "rounded_48h": 70}, "last_reset_at": "2026-10-17T20:41:01.000Z",
               "tease_signal": {"post": {"quote": "We'll see"}}}
RADAR = {"code": 0, "data": {"probability24h": 12, "probability48h": 30, "events": [
    {"id": "a", "kind": "reset", "occurredAt": "2026-10-15T06:14:00.000Z", "title": "Direct usage reset"},
    {"id": "b", "kind": "reset", "occurredAt": "2026-10-17T21:12:00.000Z", "title": "Banked reset"},
    {"id": "c", "kind": "tibo", "occurredAt": "2026-10-19T04:13:18.000Z", "title": "@thsottiaux"}]}}


POSTED = "2026-12-19T05:41:43.000Z"
DUE = "2026-12-20T00:00:00.000Z"
SCHEDULE = {"mode": "announced", "probabilities": {"rounded_24h": 10, "rounded_48h": 19, "signal_percent": 93},
            "official_signal": {"at": POSTED, "score": {"band": "dated_commitment"}, "window": {"end_at": DUE}}}
SCHEDULE_RADAR = {"data": {"probability24h": 89, "probability48h": 99, "tiboRelevantPosts": [
    {"kind": "tibo", "occurredAt": POSTED,
     "forecastSignal": {"stage": "scheduled", "scheduledFor": DUE, "confidence": 0.98}}]}}


class LiveRadarTests(unittest.TestCase):
    def setUp(self):
        self.post = {"kind": "tibo", "occurredAt": "2026-12-31T04:13:28Z",
                     "signalExpiresAt": "2027-01-01T08:00:00Z",
                     "forecastSignal": {"stage": "scheduled", "window": "tomorrow",
                                        "confidence": 0.99, "horizon": "within_48h"}}
        self.now = reset_watch._when(self.post["occurredAt"]) + 300
        self.radar = dict(SCHEDULE_RADAR["data"], hasAnnouncedReset=True, events=[self.post])

    def test_live_radar_replaces_mixed_cache_without_importing_another_deadline(self):
        old = reset_watch.combine([parse_codex_reset(SCHEDULE), parse_willcodexreset(RADAR)],
                                  reset_watch._when(POSTED) + 60)
        old = replace(old, fetched_at=self.now-10, signal_at=self.now-300, deadline=self.now+7200)
        get = Mock(return_value={"data": self.radar})
        result, errors = fetch_outlook(get, self.now, previous=old)
        get.assert_called_once_with("https://willcodexreset.com/api/reset-radar")
        self.assertFalse(errors)
        self.assertEqual(result.source, "willcodexreset.com")
        self.assertEqual((result.prob_24, result.prob_48), (89, 99))
        self.assertEqual(result.signal_at, self.now-300)
        self.assertEqual(reset_watch.badge(result, self.now), "官方重置")
        self.assertIn("时间待定", panel_line(result, self.now))
        self.assertIsNone(result.deadline)
        self.assertIsNone(reset_watch.planning_deadline(SimpleNamespace(reset_outlook=result), "codex", self.now))
        self.assertTrue(reset_watch.pending(result, None, self.now+86400))
        self.assertFalse(reset_watch.pending(result, None, reset_watch._when(self.post["signalExpiresAt"])))
        self.assertFalse(reset_watch.pending(result, self.now, self.now))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "reset.json"
            reset_watch.save(path, old)
            self.assertIsNone(reset_watch.load(path))
            reset_watch.save(path, result)
            self.assertEqual(reset_watch.load(path), result)

    def test_expired_reply_cannot_hide_a_live_announcement(self):
        now = reset_watch._when("2026-12-31T17:35:00Z")
        reply = dict(self.post, occurredAt="2026-12-31T05:36:44Z", resetType="banked")
        for expiry in (self.post["occurredAt"], "2026-12-31T15:00:00Z"):
            reply["signalExpiresAt"] = expiry
            for posts in ([reply, self.post], [self.post, reply]):
                data = dict(self.radar, tiboRelevantPosts=posts, events=[reply])
                result, errors = fetch_outlook(lambda _: {"data": data}, now)
                self.assertFalse(errors)
                self.assertEqual(result.signal_at, reset_watch._when(self.post["occurredAt"]))
                self.assertEqual(reset_watch.badge(result, now), "官方重置")
                self.assertIsNone(result.deadline)
                self.assertFalse(result.banked)
                self.assertFalse(reset_watch.pending(result, None, reset_watch._when(self.post["signalExpiresAt"])))

    def test_latest_valid_update_wins_and_confirmed_reset_clears_all(self):
        now = reset_watch._when("2026-12-31T17:35:00Z")
        due = "2026-12-31T23:00:00Z"
        update = dict(self.post, occurredAt="2026-12-31T05:36:44Z",
                      forecastSignal={"stage": "scheduled", "scheduledFor": due})
        data = dict(self.radar, tiboRelevantPosts=[self.post], events=[update])
        result, _ = fetch_outlook(lambda _: {"data": data}, now)
        self.assertEqual(result.deadline, reset_watch._when(due))
        data["events"].append({"kind": "reset", "occurredAt": "2026-12-31T17:30:00Z"})
        done, _ = fetch_outlook(lambda _: {"data": data}, now, previous=result)
        self.assertFalse(reset_watch.announced(done, now))
        self.assertIsNone(done.deadline)

    def test_no_other_provider_on_outage_or_false_announcement(self):
        get = Mock(side_effect=OSError("offline"))
        result, errors = fetch_outlook(get, self.now)
        self.assertIsNone(result)
        self.assertEqual(len(errors), 1)
        get.assert_called_once_with("https://willcodexreset.com/api/reset-radar")
        for change in ({"hasAnnouncedReset": False},
                       {"events": [dict(self.post, forecastSignal={"stage": "watch"})]},
                       {"events": [dict(self.post, signalExpiresAt=self.post["occurredAt"])]}):
            result, _ = fetch_outlook(lambda _: {"data": dict(self.radar, **change)}, self.now)
            self.assertFalse(reset_watch.announced(result, self.now))

    def test_precise_schedule_and_manual_grant(self):
        due = "2026-12-31T23:00:00Z"
        event = dict(self.post, forecastSignal={"stage": "scheduled", "scheduledFor": due})
        for kind in ("usage", "banked"):
            data = dict(self.radar, events=[dict(event, resetType=kind)])
            result, _ = fetch_outlook(lambda _: {"data": data}, self.now)
            self.assertEqual(result.deadline, reset_watch._when(due))
            tray = SimpleNamespace(reset_outlook=result)
            self.assertEqual(reset_watch.planning_deadline(tray, "codex", self.now),
                             None if kind == "banked" else result.deadline)


class ResetWatchTests(unittest.TestCase):
    def test_dated_announcement_wins_over_baseline_with_either_feed(self):
        due = reset_watch._when(DUE)
        now = due - 36000
        first, second = parse_codex_reset(SCHEDULE), parse_willcodexreset(SCHEDULE_RADAR)
        for sources in ([first], [second], [first, second], [replace(first, prob_24=None, signal_percent=None)]):
            result = reset_watch.combine(sources, now)
            self.assertTrue(reset_watch.announced(result, now))
            self.assertEqual(result.deadline, due)
            self.assertEqual(reset_watch.badge(result, now), "官方预告")
            self.assertEqual(panel_line(result, now), f"Codex {datetime.fromtimestamp(due):%m/%d %H:%M} 前重置")
            self.assertNotIn("%", panel_line(result, now))
        self.assertIsNone(second.signal_percent)
        both = reset_watch.combine([first, second], now)
        self.assertEqual(both.prob_24, 93)
        self.assertEqual([r["raw_24"] for r in both.readings], [10, 89])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "reset.json"
            reset_watch.save(path, both)
            self.assertIsNone(reset_watch.load(path))  # mixed forecasts stay out of the live tray

    def test_same_post_can_confirm_last_reset_and_announce_tomorrows(self):
        post = dict(SCHEDULE["official_signal"], summary="All done. Tomorrow, we reset again.")
        notice = parse_codex_reset(dict(SCHEDULE, official_signal=post))
        receipt = ResetOutlook("s", "p", 2, 4, last_reset_at=notice.signal_at+110)
        now = notice.signal_at+500
        merged = reset_watch.combine([notice, receipt], now)
        self.assertTrue(reset_watch.announced(merged, now))
        self.assertEqual(reset_watch.planning_deadline(SimpleNamespace(reset_outlook=merged), "codex", now),
                         notice.deadline)
        self.assertFalse(reset_watch.pending(merged, notice.deadline-20, notice.deadline))
        banked = dict(post, summary="Banked reset tomorrow.")
        card = reset_watch.combine([parse_codex_reset(dict(SCHEDULE, official_signal=banked))], now)
        self.assertIsNone(reset_watch.planning_deadline(SimpleNamespace(reset_outlook=card), "codex", now))
        self.assertIn("重置卡", reset_watch.panel_line(card, now))


    def test_deadline_is_not_confirmation_and_stale_signals_do_not_return(self):
        first = parse_codex_reset(SCHEDULE)
        due = first.deadline
        self.assertFalse(reset_watch.pending(first, None, first.signal_at-1))
        self.assertIsNone(parse_codex_reset(dict(SCHEDULE, mode="cancelled")).signal_at)
        self.assertIsNone(parse_willcodexreset(RADAR).signal_at)
        active = reset_watch.combine([first], due-60)
        self.assertIn("等待确认", panel_line(active, due))
        self.assertEqual(reset_watch.badge(active, due), "待核实")
        self.assertFalse(reset_watch.announced(active, due+3601))
        self.assertNotIn("93%", panel_line(active, due+3601))
        self.assertEqual(reset_watch.combine([first], due+3601).prob_24, 10)
        self.assertFalse(reset_watch.announced(replace(active, fetched_at=due-20000), due-1))
        other = ResetOutlook("other", "p", 21, 32)
        outage = reset_watch.combine([other], due-50, active)
        self.assertTrue(reset_watch.announced(outage, due-50))
        withdrawn = reset_watch.combine([parse_codex_reset(CODEX_RESET)], due-40, outage)
        self.assertFalse(reset_watch.announced(withdrawn, due-40))
        done = reset_watch.combine([first, replace(other, last_reset_at=due-30)], due, outage)
        self.assertFalse(reset_watch.announced(done, due))
        self.assertEqual(reset_watch.badge(done, due), "社区报告")
        self.assertNotIn("预告", panel_line(done, due))
        lagging = reset_watch.combine([first], due+1, done)
        self.assertEqual(lagging.prob_24, 10)
        self.assertFalse(reset_watch.announced(lagging, due+1))

    def test_nested_signal_and_no_probability_response(self):
        data = {"reset_outlook": {"mode": "announced", "display_signal": SCHEDULE["official_signal"]}}
        now = reset_watch._when(POSTED) + 5
        result, errors = fetch_outlook(lambda url: data if "codex-reset" in url else {}, now,
                                       sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual(len(errors), 2)
        self.assertIsNone(result.prob_24)
        self.assertTrue(reset_watch.announced(result, now))
        self.assertEqual(result.level(now), "high")
    def test_panel_probability_is_visible_even_below_alert_threshold(self):
        now = time.time()
        outlook = ResetOutlook("s", "p", 22, 39, fetched_at=now)
        self.assertEqual(reset_watch.panel_line(outlook, now), "Codex 重置 22%")
        self.assertIn("读取中", reset_watch.panel_line(None, now))
        self.assertEqual(reset_watch.panel_line(outlook, now + reset_watch.STALE_SECONDS + 1), "Codex 重置 —")

    def test_parsers(self):
        a = parse_willreset(WILLRESET)
        self.assertEqual((a.prob_24, a.prob_48, a.promise, a.last_reset_text), (71, 81, "Done", "Direct usage reset"))
        self.assertAlmostEqual(a.last_reset_at, 1792271541.0)
        b = parse_codex_reset(CODEX_RESET)
        self.assertEqual((b.prob_24, b.prob_48, b.promise), (45, 70, "We'll see"))
        c = parse_willcodexreset(RADAR)
        self.assertEqual((c.prob_24, c.last_reset_id, c.last_reset_text), (12, "b", "Banked reset"))

    def test_willreset_outage_and_recovery_share_one_vote(self):
        now = reset_watch._when(WILLRESET["fetched_at"])
        feed = reset_watch.WillResetFeed()
        calls = []
        def get(url):
            calls.append(url)
            if url == reset_watch.WILLRESET:
                if calls.count(url) == 1:
                    raise OSError("502 Bad Gateway")
                return WILLRESET
            if url == reset_watch.BACKUP_OUTLOOK:
                return {"forecasts": [{"product": "claude"}, {"product": "codex", "intervals": 6,
                        "generatedAt": WILLRESET["fetched_at"], "p24": 60.4, "p48": 81.6}]}
            return CODEX_RESET if "codex-reset" in url else RADAR

        for elapsed in (0, reset_watch.RECHECK_SECONDS - 1):
            result, errors = fetch_outlook(get, now + elapsed, willreset=feed, sources=reset_watch.COMPARISON_SOURCES)
            self.assertEqual(errors, [])
            self.assertEqual([r["source"] for r in result.readings],
                             ["quotaresetwatch.com", "codex-reset.com", "willcodexreset.com"])
            self.assertEqual((result.prob_24, result.prob_48), (39, 61))
        self.assertEqual(calls.count(reset_watch.WILLRESET), 1)
        result, errors = fetch_outlook(get, now + reset_watch.RECHECK_SECONDS, willreset=feed,
                                       sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual(errors, [])
        self.assertEqual(result.readings[0]["source"], "willreset.com")
        self.assertEqual(len(result.readings), 3)
        self.assertEqual(calls.count(reset_watch.BACKUP_OUTLOOK), 2)
        self.assertFalse(feed.failure)

    def test_backup_cannot_set_deadlines_or_report_resets_and_rejects_bad_data(self):
        now = reset_watch._when(POSTED) + 60
        adjustment = {"kind": "official-announcement", "target": "completed-public-reset",
                      "announcement": {"status": "announced"}, "startsAt": POSTED, "endsAt": DUE}
        row = {"product": "codex", "intervals": 0, "generatedAt": POSTED, "p24": 89.9, "p48": 89.9,
               "adjustment": adjustment, "lastReset": POSTED}
        def read(**changes):
            return reset_watch.parse_backup_outlook({"forecasts": [dict(row, **changes)]}, now)
        self.assertEqual(read(), ResetOutlook("quotaresetwatch.com", "https://quotaresetwatch.com/", 90, 90))
        for changes in ({"product": "claude"}, {"generatedAt": WILLRESET["fetched_at"]}, {"generatedAt": DUE},
                        {"p24": True}, {"p24": -1}, {"p24": 95}, {"p48": 110}, {"intervals": -2},
                        {"adjustment": {}}, {"adjustment": dict(adjustment, endsAt=POSTED)},
                        {"adjustment": dict(adjustment, startsAt=DUE)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read(**changes)

    def test_stale_primary_and_offline_backup_leave_other_feeds_available(self):
        def get(url):
            if url == reset_watch.WILLRESET:
                return WILLRESET
            if url == reset_watch.BACKUP_OUTLOOK:
                raise OSError("offline")
            return SCHEDULE if "codex-reset" in url else SCHEDULE_RADAR
        result, errors = fetch_outlook(get, reset_watch._when(POSTED) + 60, sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual(len(errors), 1)
        self.assertIn("outdated WillReset", errors[0])
        self.assertIn("offline", errors[0])
        self.assertEqual(result.source, "2 个来源")
        self.assertEqual(result.deadline, reset_watch._when(DUE))

    def test_every_source_counts_and_failures_are_reported(self):
        def get(url):
            if "willreset.com" in url:
                raise OSError("offline")
            return CODEX_RESET if "codex-reset" in url else RADAR
        outlook, errors = fetch_outlook(get, now=100.0, sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual(outlook.source, "2 个来源")
        self.assertEqual((outlook.prob_24, outlook.prob_48), (round((45 + 12) / 2), 50))
        self.assertEqual([r["source"] for r in outlook.readings], ["codex-reset.com", "willcodexreset.com"])
        self.assertEqual(outlook.fetched_at, 100.0)
        self.assertEqual(len(errors), 1)
        self.assertEqual(panel_line(outlook, 100.0), "Codex 重置 28%")
        self.assertFalse(reset_watch.announced(outlook, 100.0))
        single, _ = fetch_outlook(lambda url: CODEX_RESET if "codex-reset" in url else {}, now=100.0,
                                  sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual((single.source, single.prob_24), ("codex-reset.com", 45))
        none, errors = fetch_outlook(lambda url: {}, now=100.0, sources=reset_watch.COMPARISON_SOURCES)
        self.assertIsNone(none)
        self.assertEqual(len(errors), 3)

    def test_official_promise_raises_the_forecast_until_a_reset_follows(self):
        promised = dict(CODEX_RESET, last_reset_at="2026-10-20T06:33:48.000Z",
                        probabilities={"rounded_24h": 22, "rounded_48h": 39, "signal_percent": 93},
                        official_signal={"at": "2026-10-22T06:55:22.000Z", "summary": "it's reset day today\nmore",
                                         "score": {"band": "promise"}})
        parsed = parse_codex_reset(promised)
        self.assertEqual((parsed.prob_24, parsed.signal_percent), (22, 93))
        self.assertIn("reset day", parsed.promise)
        soon = parsed.signal_at + 3600
        outlook, _ = fetch_outlook(lambda url: promised if "codex-reset" in url else {}, now=soon,
                                   sources=reset_watch.COMPARISON_SOURCES)
        self.assertEqual((outlook.prob_24, outlook.prob_48), (93, 93))
        self.assertEqual(panel_line(outlook, soon), "Codex 已预告，时间待定")
        self.assertTrue(reset_watch.announced(outlook, soon))
        self.assertEqual(reset_watch.effective(parsed, None, parsed.signal_at + 2 * 86400)[:2], (22, 39))   # a day later
        self.assertEqual(reset_watch.effective(parsed, parsed.signal_at + 60, soon)[:2], (22, 39))         # reset happened

    def test_levels_and_staleness(self):
        now = time.time()
        make = lambda p24, p48, at=now: ResetOutlook("s", "p", p24, p48, fetched_at=at)
        self.assertEqual(make(71, 81).level(now), "high")
        self.assertEqual(make(40, 70).level(now), "watch")
        self.assertEqual(make(10, 20).level(now), "low")
        self.assertEqual(make(90, 95, now - 4 * 3600).level(now), "unknown")

    def test_panel_line_shows_probabilities_or_state(self):
        now = time.time()
        high = ResetOutlook("willreset.com", "p", 71, 81, now - 3600, "x", "Direct usage reset", "Done", now)
        self.assertEqual(panel_line(high, now), "Codex 重置 71%")
        self.assertEqual(panel_line(ResetOutlook("s", "p", 20, None, fetched_at=now), now), "Codex 重置 20%")
        self.assertIn("读取中", panel_line(None, now))
        self.assertEqual(panel_line(ResetOutlook("s", "p", 20, 30, fetched_at=now - 5 * 3600), now), "Codex 重置 —")


class TrayResetTests(unittest.TestCase):
    @patch.object(reset_watch, "save")
    def test_deadline_notifies_once_then_refreshes_only_after_confirmation(self, _save):
        tray = self.make_tray()
        now = reset_watch._when(POSTED) + 60
        first = parse_codex_reset(SCHEDULE)
        for sources in ([first], [parse_willcodexreset(SCHEDULE_RADAR)], [first]):
            tray.apply_reset_outlook(reset_watch.combine(sources, now), now)
        tray.notify.assert_called_once()
        self.assertEqual(tray.notify.call_args[0][1], "Codex 官方预告")
        self.assertNotIn("%", tray.notify.call_args[0][2])
        tray.scheduler.request.assert_not_called()
        with patch("time.time", return_value=now):
            self.assertIn("官方预告", tray.menu_reset_outlook())
        now = first.deadline
        tray.apply_reset_outlook(reset_watch.combine([first], now), now)
        tray.scheduler.request.assert_not_called()
        for offset in (0, 60):
            tray.apply_reset_outlook(reset_watch.combine([replace(first, last_reset_at=now)], now+offset), now+offset)
        tray.scheduler.request.assert_called_once_with(["codex"], now, "全局重置")
        tray.notify.assert_called_once()

    def test_windows_cached_high_forecast_is_only_shown_in_details(self):
        import tray_app
        now = time.time()
        high = ResetOutlook("s", "p", 71, 81, now - 86400, "r1", fetched_at=now)
        performance = {"providers": {key: {} for key in tray_app.PROVIDERS}}
        with patch.object(reset_watch, "load", return_value=high), \
                patch.object(reset_watch, "save"), patch.object(reset_watch, "ALERT_PERCENT", 1), \
                patch.object(reset_watch, "ENABLED", True), \
                patch.object(tray_app, "load_cached_snapshots", return_value={}), \
                patch.object(tray_app, "QuotaHistory"), patch.object(tray_app, "TpsMonitor") as monitor, \
                patch.object(tray_app, "HoverIcon"), patch.object(tray_app, "make_display_icon"), \
                patch.object(tray_app.QuotaTray, "migrate_startup"), \
                patch.object(tray_app.QuotaTray, "tooltip", return_value=""), \
                patch.object(tray_app.QuotaTray, "build_menu", return_value=None):
            monitor.return_value.snapshot.return_value = performance
            tray = tray_app.QuotaTray()
            tray.compact_resets = True
            tray.notify, tray.update_ui = Mock(), Mock()
            tray.apply_reset_outlook(high, now)
            tray.apply_reset_outlook(high, now + 1)
            tray.notify.assert_not_called()
            self.assertIn("24 小时内 71% · 48 小时内 81%", tray.reset_detail(now))
            self.assertEqual(tray.reset_detail(now + reset_watch.STALE_SECONDS + 1), "")
            self.assertNotEqual(tray.reset_level(now), "high")

    def make_tray(self):
        import tray_app
        tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.snapshots = {"codex": SimpleNamespace(display_remaining=10.0)}
        tray.scheduler = Mock()
        tray.wake = Mock()
        tray.update_ui = Mock()
        tray.notify = Mock()
        tray.reset_outlook = None
        tray.reset_alerted = "unknown"
        return tray

    @patch.object(reset_watch, "save")
    def test_mac_rising_edge_notifies_once_and_new_reset_refreshes(self, _save):
        tray = self.make_tray()
        tray.compact_resets = False
        now = time.time()
        high = ResetOutlook("s", "p", 75, 85, now - 86400, "r1", fetched_at=now)
        tray.apply_reset_outlook(high, now)
        tray.apply_reset_outlook(high, now + 600)
        self.assertEqual(tray.notify.call_count, 1)
        self.assertIn("10%", tray.notify.call_args[0][2])
        tray.scheduler.request.assert_not_called()
        done = ResetOutlook("s", "p", 5, 10, now - 60, "r2", "Direct usage reset", fetched_at=now)
        tray.apply_reset_outlook(done, now + 1200)
        tray.scheduler.request.assert_called_once_with(["codex"], now + 1200, "全局重置")
        self.assertEqual(tray.notify.call_count, 1)   # the refresh itself announces the reset

    def test_icon_badge_changes_pixels(self):
        from icon_art import quota_icon
        self.assertNotEqual(quota_icon(40, "C").tobytes(), quota_icon(40, "C", reset_hint=True).tobytes())

    def test_gold_single_and_split_codex_rings_keep_normal_cache_separate(self):
        import icon_art
        for values in ((80,), (90, 70)):
            regular = icon_art.ring_icon(values, "C")
            notice = icon_art.ring_icon(values, "C", reset_hint=True)
            self.assertIn(icon_art.RESET_GOLD, [color for _, color in notice.getcolors(4096)])
            self.assertNotIn(icon_art.RESET_GOLD, [color for _, color in regular.getcolors(4096)])
            # Check the arc itself, outside the top-left badge.
            self.assertNotEqual(regular.getpixel((60, 32)), notice.getpixel((60, 32)))
            self.assertIs(regular, icon_art.ring_icon(values, "C"))

    def test_reset_badge_is_preserved_while_showing_tps(self):
        from icon_art import RESET_GOLD
        from tray_app import make_display_icon
        performance = {"active_sessions": 1, "display_tps": 50.0}
        normal = make_display_icon(SimpleNamespace(), "C", performance)
        alert = make_display_icon(SimpleNamespace(), "C", performance, reset_hint=True)
        self.assertFalse(normal.tobytes() == alert.tobytes(), "TPS state lost the reset badge")
        self.assertEqual(alert.getpixel((10, 10))[:3], RESET_GOLD[:3])


class QuotaResetNoticeTests(unittest.TestCase):
    @staticmethod
    def snap(remaining, reset, second=None, second_reset=None, error=None, provider="grok"):
        from quota_sources import QuotaSnapshot
        return QuotaSnapshot(provider, provider, 10080 if provider == "grok" else 300, None if remaining is None else 100 - remaining,
                             remaining, reset, 1.0, False, error, 10080 if second is not None else None,
                             None if second is None else 100 - second, second, second_reset)

    def test_reset_lines(self):
        from tray_app import reset_changes
        self.assertEqual(reset_changes(self.snap(0, 1000), self.snap(100, 605800), 1010), ["每周窗口：0% → 100%"])
        self.assertEqual(reset_changes(self.snap(3, 5000), self.snap(100, 23000), 1000), ["每周窗口：3% → 100%（提前重置）"])
        self.assertEqual(reset_changes(self.snap(40, 1000), self.snap(45, 1000), 900), [])       # small gain
        self.assertEqual(reset_changes(self.snap(0, 1000), self.snap(None, None, error="x"), 1010), [])
        codex = reset_changes(self.snap(5, 1000, 60, 9000, provider="codex"), self.snap(100, 19000, 62, 9000, provider="codex"), 1010)
        self.assertEqual(codex, ["5 小时窗口：5% → 100%"])

    def test_announce_only_for_selected_providers(self):
        import tray_app
        tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.notify = Mock()
        tray.reset_outlook = None
        tray.announce_resets("grok", self.snap(0, 1000), self.snap(100, 605800), 1010)
        tray.notify.assert_called_once()
        self.assertEqual(tray.notify.call_args[0][1], "Grok 额度已重置")
        tray.notify.reset_mock()
        tray.announce_resets("gemini", self.snap(0, 1000), self.snap(100, 605800), 1010)
        tray.notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
