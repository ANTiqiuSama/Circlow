import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import claude_status
import quota_sources
import tps_sources


class ClaudeStatusTests(unittest.TestCase):
    def setUp(self):
        quota_sources._CLAUDE_PROBE.clear()
        self.addCleanup(quota_sources._CLAUDE_PROBE.clear)
        usage = patch("accounts.claude_usage", return_value=None)
        usage.start()
        self.addCleanup(usage.stop)
        card = patch("accounts.claude_card", return_value=None)      # not this computer's own
        card.start()
        self.addCleanup(card.stop)

    def test_desktop_usage_requires_a_real_increase_and_same_account_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'plan-usage-history.json'
            rows = [{'t':1000_000,'org':'private-scope','u':{'fh':13,'sd':1}},
                    {'t':1100_000,'org':'private-scope','u':{'fh':15,'sd':2}}]
            path.write_text(json.dumps({'samples':rows}))
            self.assertEqual(claude_status.recent_desktop_usage(1200, roots=[root]), 1100)
            self.assertEqual(claude_status.recent_desktop_usage(3001, roots=[root]), 0)
            rows[-1]['org'] = 'another-scope'
            path.write_text(json.dumps({'samples':rows}))
            self.assertEqual(claude_status.recent_desktop_usage(1200, roots=[root]), 0)
            rows[-1]['org'] = 'private-scope'
            rows[-1]['u'] = {'fh':0,'sd':0}
            path.write_text(json.dumps({'samples':rows}))
            self.assertEqual(claude_status.recent_desktop_usage(1200, roots=[root]), 0)

    def test_expired_window_rolls_over_to_an_unused_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.json').write_text(json.dumps({'updated_at': 1000, 'rate_limits': {
                'five_hour': {'used_percentage': 20, 'resets_at': 2000},
                'seven_day': {'used_percentage': 40, 'resets_at': 9000}}}))
            (root / 'bad.json').write_text('{broken')
            result = claude_status.latest(2100, root)['rate_limits']
            self.assertEqual(result['five_hour'], {'used_percentage': 0.0, 'resets_at': None, 'idle': True})
            self.assertEqual(result['seven_day'], {'used_percentage': 40, 'resets_at': 9000, 'changed_at': 0.0})
            self.assertIsNone(claude_status.latest(1000 + 8 * 86400, root))

    def test_window_left_out_by_claude_code_is_idle_not_unknown(self):
        # Claude Code drops five_hour from its status line once that reading passes its reset.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.json').write_text(json.dumps({'updated_at': 1000, 'rate_limits': {
                'seven_day': {'used_percentage': 10, 'resets_at': 9000}}}))
            (root / 'empty.json').write_text(json.dumps({'updated_at': 1500, 'rate_limits': {}}))
            result = claude_status.latest(1600, root)
            self.assertEqual(result['updated_at'], 1000)  # a report without readings says nothing
            self.assertEqual(result['rate_limits']['five_hour']['used_percentage'], 0.0)
            self.assertTrue(result['rate_limits']['five_hour']['idle'])

    def test_each_window_takes_its_newest_reading_from_any_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'old.json').write_text(json.dumps({'updated_at': 1000, 'rate_limits': {
                'five_hour': {'used_percentage': 30, 'resets_at': 5000},
                'seven_day': {'used_percentage': 5, 'resets_at': 9000}}}))
            (root / 'new.json').write_text(json.dumps({'updated_at': 1200, 'rate_limits': {
                'seven_day': {'used_percentage': 7, 'resets_at': 9000},
                # carried over by the receiver: its own observation time wins over the file's
                'five_hour': {'used_percentage': 12, 'resets_at': 5000, 'observed_at': 900}}}))
            result = claude_status.latest(1300, root)
            self.assertEqual(result['updated_at'], 1200)
            self.assertEqual(result['rate_limits']['five_hour'], {'used_percentage': 30, 'resets_at': 5000, 'changed_at': 0.0})
            self.assertEqual(result['rate_limits']['seven_day']['used_percentage'], 7)

    def test_rolled_over_window_reads_as_full_quota(self):
        now = time.time()
        report = {'updated_at': now, 'rate_limits': {
            'five_hour': {'used_percentage': 0.0, 'resets_at': None, 'idle': True},
            'seven_day': {'used_percentage': 10, 'resets_at': int(now + 10000)}}}
        with patch.object(claude_status, 'latest', return_value=report):
            value = quota_sources.get_claude_quota()
        self.assertEqual((value.remaining_percent, value.resets_at, value.secondary_remaining_percent), (100.0, None, 90))

    def test_an_ended_window_in_the_last_usage_check_does_not_outvote_the_fresh_one(self):
        # 16:05, five minutes after a 16:00 reset: the status line has rolled
        # over, but the /usage check from 15:55 still holds the ended
        # window's 29 % used. That is not "further along": the fresh window
        # shows at once, not the old 71 % until the next /usage check.
        now = time.time()
        report = {'updated_at': now, 'observed_at': now - 5, 'rate_limits': {
            'five_hour': {'used_percentage': 0.0, 'resets_at': None, 'idle': True},
            'seven_day': {'used_percentage': 48, 'resets_at': int(now + 86400)}}}
        ended = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 29, 71, int(now - 300), now - 600, False, None,
                                            10080, 48, 52, int(now + 86400))
        quota_sources._CLAUDE_PROBE.update(snapshot=ended, at=now - 600)
        with patch.object(claude_status, 'latest', return_value=report), \
                patch.object(quota_sources.cli_quota, 'read_usage') as cli:
            value = quota_sources.get_claude_quota()
        cli.assert_not_called()
        self.assertEqual((value.remaining_percent, value.resets_at, value.secondary_remaining_percent), (100.0, None, 52))
        self.assertEqual((ended.remaining_percent, ended.resets_at), (71, int(now - 300)))   # the cached check is untouched

    def test_a_status_line_record_of_an_ended_window_is_taken_as_the_fresh_one(self):
        import forecast
        import tray_app
        now = time.time()
        record = {'updated_at': now - 400, 'rate_limits': {
            'five_hour': {'used_percentage': 29, 'resets_at': int(now - 300)},
            'seven_day': {'used_percentage': 48, 'resets_at': int(now + 86400)}}}
        shown = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 29, 71, int(now - 300), now - 400, False, None,
                                            10080, 48, 52, int(now + 86400))
        native = quota_sources.native_claude_quota(record)
        self.assertEqual((native.remaining_percent, native.resets_at, native.secondary_resets_at),
                         (100.0, None, int(now + 86400)))
        self.assertIsNot(quota_sources.claude_newer(native, shown), shown)      # taken, not dismissed as older
        fresh = quota_sources.keep_last_good(native, shown)
        self.assertFalse(fresh.held)
        self.assertEqual(len(tray_app.reset_changes(shown, fresh, now)), 1)     # the reset is announced now
        with tempfile.TemporaryDirectory() as tmp:
            history = forecast.QuotaHistory(Path(tmp) / 'history.json')
            self.assertTrue(history.record(fresh))                              # the chart steps up at the reset
            self.assertEqual(history.series['claude'][-1].used, 0.0)
        failed = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, None, None, None, now, False, 'exited')
        carried = quota_sources.keep_last_good(failed, shown)                   # a failed read carries figures over...
        self.assertTrue(carried.stale)
        self.assertEqual((carried.remaining_percent, carried.resets_at), (100.0, None))   # ...of the window that is on now

    def test_native_quota_avoids_cli_and_uses_real_update_time(self):
        now = time.time()
        report = {'updated_at': now, 'rate_limits': {
            'five_hour': {'used_percentage': 23, 'resets_at': int(now + 1000)},
            'seven_day': {'used_percentage': 8, 'resets_at': int(now + 10000)}}}
        with patch.object(claude_status, 'latest', return_value=report), \
                patch.object(quota_sources.cli_quota, 'read_usage') as cli:
            value = quota_sources.get_claude_quota()
        cli.assert_not_called()
        self.assertEqual((value.remaining_percent, value.secondary_remaining_percent), (77, 92))
        self.assertEqual(value.updated_at, now)

    def stale_report(self, now):
        # Desktop sessions run no status line: the last CLI reading ages out.
        seen = now - quota_sources.CLAUDE_NATIVE_FRESH_SECONDS - 60
        return {'updated_at': now, 'observed_at': seen, 'rate_limits': {
            'five_hour': {'used_percentage': 45, 'resets_at': int(now + 1000)},
            'seven_day': {'used_percentage': 39, 'resets_at': int(now + 10000)}}}

    def test_stale_native_quota_falls_back_to_usage_once_per_gap(self):
        now = time.time()
        usage = {'window_minutes': 300, 'used_percent': 4, 'remaining_percent': 96, 'resets_at': int(now + 900),
                 'secondary_window_minutes': 10080, 'secondary_used_percent': 42,
                 'secondary_remaining_percent': 58, 'secondary_resets_at': int(now + 9000)}
        with patch.object(claude_status, 'latest', return_value=self.stale_report(now)),                 patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')),                 patch.object(quota_sources.cli_quota, 'read_usage', return_value=usage) as cli:
            first = quota_sources.get_claude_quota()
            second = quota_sources.get_claude_quota()
        self.assertEqual(cli.call_count, 1)
        self.assertEqual((first.remaining_percent, first.secondary_remaining_percent, first.stale), (96, 58, False))
        self.assertIs(second, first)

    def usage(self, now, used, week, **more):
        return {'window_minutes': 300, 'used_percent': used, 'remaining_percent': 100 - used, 'resets_at': int(now + 7000),
                'secondary_window_minutes': 10080, 'secondary_used_percent': week,
                'secondary_remaining_percent': 100 - week, 'secondary_resets_at': int(now + 90000), **more}

    def test_a_page_with_older_figures_does_not_pull_the_reading_back(self):
        # 2026-12-22: 61 % left jumped to 72 % and back; /usage had shown its figures of 40 minutes before.
        now = time.time()
        saved = self.usage(now, 28, 13, age_seconds=2400.0, age_note='Claude 用量页暂时限流，4:32pm 后恢复')
        report = {'updated_at': now, 'observed_at': now - 60, 'rate_limits': {
            'five_hour': {'used_percentage': 39, 'resets_at': int(now + 7000), 'changed_at': now - 900},
            'seven_day': {'used_percentage': 14, 'resets_at': int(now + 90000), 'changed_at': now - 900}}}
        with patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')), \
                patch.object(quota_sources, 'WATCHED', frozenset({'claude'})), \
                patch.object(quota_sources.cli_quota, 'read_usage', return_value=saved) as cli:
            with patch.object(claude_status, 'latest', return_value=report):          # a newer status line
                value = quota_sources.get_claude_quota()
                self.assertEqual((value.used_percent, value.secondary_used_percent, value.stale), (39, 14, False))
                quota_sources._CLAUDE_PROBE['at'] -= quota_sources.CLAUDE_HOVER_PROBE_GAP_SECONDS + 1
                quota_sources.get_claude_quota()
                self.assertEqual(cli.call_count, 1)                                   # limited: not asked again so soon
            quota_sources._CLAUDE_PROBE.clear()
            with patch.object(claude_status, 'latest', return_value=None):
                cli.return_value = self.usage(now, 39, 14)                            # a newer page
                quota_sources.get_claude_quota()
                quota_sources._CLAUDE_PROBE['at'] = 0
                cli.return_value = saved
                value = quota_sources.get_claude_quota()
                self.assertEqual((value.used_percent, value.stale), (39, True))
                self.assertIn('限流', value.error)
                self.assertFalse(quota_sources._usage_shows_drop(39, int(now + 7000), False))
                cli.return_value = self.usage(now, 41, 14)                            # it loads again
                quota_sources._CLAUDE_PROBE['at'] = 0
                value = quota_sources.get_claude_quota()
                self.assertEqual((value.used_percent, value.stale, value.error), (41, False, None))

    def test_older_figures_alone_are_shown_with_their_age(self):
        now = time.time()
        saved = self.usage(now, 28, 13, age_seconds=2400.0, age_note='Claude 用量页暂时限流')
        with patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')), \
                patch.object(claude_status, 'latest', return_value=None), \
                patch.object(quota_sources.cli_quota, 'read_usage', return_value=saved):
            value = quota_sources.get_claude_quota()
            self.assertEqual((value.used_percent, value.stale), (28, True))
            self.assertAlmostEqual(value.updated_at, now - 2400, delta=5)
            # Figures restored after a restart and newer than the page stay.
            old = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 39, 61, int(now + 7000), now - 300, True, None)
            kept = quota_sources.keep_last_good(quota_sources.get_claude_quota(cached_at=now - 300), old)
            self.assertEqual((kept.used_percent, kept.stale), (39, True))

    def test_hovering_checks_an_older_status_line_against_usage(self):
        now = time.time()
        report = {'updated_at': now, 'observed_at': now - 120, 'rate_limits': {   # 2 min old: "fresh" unhovered
            'five_hour': {'used_percentage': 20, 'resets_at': int(now + 1000)},
            'seven_day': {'used_percentage': 30, 'resets_at': int(now + 10000)}}}
        usage = {'window_minutes': 300, 'used_percent': 26, 'remaining_percent': 74, 'resets_at': int(now + 1000),
                 'secondary_window_minutes': 10080, 'secondary_used_percent': 31,
                 'secondary_remaining_percent': 69, 'secondary_resets_at': int(now + 10000)}
        quota_sources._CLAUDE_PROBE.clear()
        with patch.object(claude_status, 'latest', return_value=report), \
                patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')), \
                patch.object(quota_sources.cli_quota, 'read_usage', return_value=usage) as cli:
            self.assertEqual(quota_sources.get_claude_quota().remaining_percent, 80)     # not looked at: status line
            cli.assert_not_called()
            with patch.object(quota_sources, 'WATCHED', frozenset({'claude'})):
                looked = quota_sources.get_claude_quota()
                again = quota_sources.get_claude_quota()
                quota_sources._CLAUDE_PROBE['at'] -= quota_sources.CLAUDE_HOVER_PROBE_GAP_SECONDS
                quota_sources.get_claude_quota()
                quota_sources._CLAUDE_PROBE['at'] -= 5                      # checked 5 s ago, inside the gap...
                with patch.dict(quota_sources.HOVER_STARTED, {'claude': time.time() - 1}):
                    quota_sources.get_claude_quota()                        # ...but a new hover checks at once
                    quota_sources.get_claude_quota()                        # its later reads reuse that
        self.assertEqual((looked.remaining_percent, looked.secondary_remaining_percent), (74, 69))   # Desktop use shows
        self.assertIs(again, looked)                                        # one /usage session per hover gap
        self.assertEqual(cli.call_count, 3)
        quota_sources._CLAUDE_PROBE.clear()

    def test_sessions_holding_older_figures_do_not_win(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            reset = int(now + 3600)
            rows = {'live': (now - 30, 26.0, reset), 'idle': (now - 2, 16.0, reset),     # redrew last, older figure
                    'old-window': (now - 1, 90.0, reset - 5 * 3600)}                     # a previous window
            for name, (seen, used, at) in rows.items():
                (Path(tmp) / f'{name}.json').write_text(json.dumps({'updated_at': seen, 'rate_limits': {
                    'five_hour': {'used_percentage': used, 'resets_at': at, 'observed_at': seen}}}), encoding='utf-8')
            report = claude_status.latest(now, Path(tmp))
        self.assertEqual(report['rate_limits']['five_hour'], {'used_percentage': 26.0, 'resets_at': reset, 'changed_at': 0.0})
        self.assertAlmostEqual(report['observed_at'], now - 30)

    def test_claude_is_checked_against_usage_while_in_use_and_after_a_doubtful_reading(self):
        now = time.time()
        report = {'updated_at': now, 'observed_at': now - 5, 'rate_limits': {
            'five_hour': {'used_percentage': 16, 'resets_at': int(now + 1000)},
            'seven_day': {'used_percentage': 8, 'resets_at': int(now + 10000)}}}
        usage = {'window_minutes': 300, 'used_percent': 25, 'remaining_percent': 75, 'resets_at': int(now + 1000),
                 'secondary_window_minutes': 10080, 'secondary_used_percent': 9,
                 'secondary_remaining_percent': 91, 'secondary_resets_at': int(now + 10000)}
        quota_sources._CLAUDE_PROBE.clear()
        with patch.object(claude_status, 'latest', return_value=report), \
                patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')), \
                patch.object(quota_sources.cli_quota, 'read_usage', return_value=usage) as cli:
            self.assertEqual(quota_sources.get_claude_quota().remaining_percent, 84)    # idle: the status line
            with patch.object(quota_sources, 'ACTIVE', frozenset({'claude'})):
                self.assertEqual(quota_sources.get_claude_quota().remaining_percent, 75)  # in use: /usage, further along
                self.assertEqual(quota_sources.get_claude_quota().remaining_percent, 75)  # checked moments ago: kept
                self.assertEqual(cli.call_count, 1)
            old = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 25, 75, int(now + 1000), now, False, None,
                                              10080, 9, 91, int(now + 10000))
            quota_sources._CLAUDE_PROBE.clear()                                       # no recent /usage result...
            held = quota_sources.keep_last_good(quota_sources.get_claude_quota(), old)   # ...so 16 after 25: set aside
            self.assertTrue(held.held)
            self.assertEqual(held.remaining_percent, 75)
            self.assertEqual(quota_sources.get_claude_quota().remaining_percent, 75)      # verified at once
            self.assertEqual(cli.call_count, 2)
        quota_sources._CLAUDE_PROBE.clear()
        from refresh_scheduler import HELD_RECHECK, RefreshScheduler
        scheduler = RefreshScheduler(('claude',), 0)
        for moment in range(1, 6):                                      # never the 12 h "no quota" pause
            scheduler.take_due(moment * 100)
            scheduler.completed('claude', held, moment * 100)
            self.assertFalse(scheduler.dormant['claude'])
            self.assertEqual(scheduler.due['claude'], moment * 100 + HELD_RECHECK)

    def test_failed_usage_read_keeps_last_native_numbers_marked_stale(self):
        now = time.time()
        with patch.object(claude_status, 'latest', return_value=self.stale_report(now)),                 patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')),                 patch.object(quota_sources.cli_quota, 'read_usage', side_effect=RuntimeError('exited')):
            value = quota_sources.get_claude_quota()
        self.assertEqual((value.remaining_percent, value.secondary_remaining_percent), (55, 61))
        self.assertTrue(value.stale)
        self.assertLess(value.updated_at, now - quota_sources.CLAUDE_NATIVE_FRESH_SECONDS)

    def test_failed_usage_read_keeps_the_last_usage_result_over_an_ended_window(self):
        # 2026-12-15: the status line had stopped in a window since ended
        # (it reads as full); /usage said 82 % once, then was rate limited.
        now = time.time()
        report = self.stale_report(now)
        for window in report['rate_limits'].values():
            window['resets_at'] = now - 60
        good = {'window_minutes': 300, 'used_percent': 18.0, 'remaining_percent': 82.0, 'resets_at': int(now + 3600),
                'secondary_window_minutes': 10080, 'secondary_used_percent': 20.0, 'secondary_remaining_percent': 80.0,
                'secondary_resets_at': int(now + 86400)}
        with patch.object(claude_status, 'latest', return_value=report), \
                patch.object(quota_sources.providers, 'find_claude', return_value=Path('claude.exe')), \
                patch.object(quota_sources.cli_quota, 'read_usage', side_effect=[good, RuntimeError('限流')]):
            first = quota_sources.get_claude_quota()
            self.assertEqual((first.remaining_percent, first.stale), (82.0, False))
            quota_sources._CLAUDE_PROBE['at'] = 0.0
            kept = quota_sources.keep_last_good(quota_sources.get_claude_quota(), first)
        self.assertEqual((kept.remaining_percent, kept.resets_at, kept.secondary_remaining_percent), (82.0, good['resets_at'], 80.0))
        self.assertTrue(kept.stale)
        self.assertIn('限流', kept.error)

    def test_reset_card_beats_idle_sessions_holding_the_old_week(self):
        # A reset card drops the weekly figure and keeps its reset time. Idle
        # sessions re-report the figure of their last request (96%, change
        # time unknown) on every redraw; sessions that ran since report 3%.
        now = time.time()
        week, hour = int(now + 2 * 86400), int(now + 3 * 3600)

        def session(used, changed, five=None):
            limits = {'seven_day': {'used_percentage': used, 'resets_at': week, 'observed_at': now, 'changed_at': changed}}
            if five is not None:
                limits['five_hour'] = {'used_percentage': five, 'resets_at': hour, 'observed_at': now, 'changed_at': changed}
            return {'updated_at': now, 'rate_limits': limits}

        with tempfile.TemporaryDirectory() as tmp:
            rolling = Path(tmp) / 'claude-status.json'
            sessions = {'idle-a': session(96, None), 'idle-b': session(88, None),
                        'ran': session(3, now - 600, 4), 'runs': session(3, now - 60, 5)}
            rolling.write_text(json.dumps({'sessions': sessions}), encoding='utf-8')
            weekly = claude_status.latest(now, rolling=rolling)['rate_limits']['seven_day']
            self.assertEqual((weekly['used_percentage'], weekly['changed_at']), (3, now - 60))
            sessions['runs'] = session(4, now - 30, 6)                 # use grows again after the reset
            sessions['late'] = session(3.5, now - 20)                   # rounding: not another reset
            rolling.write_text(json.dumps({'sessions': sessions}), encoding='utf-8')
            self.assertEqual(claude_status.latest(now, rolling=rolling)['rate_limits']['seven_day']['used_percentage'], 4)
            only_old = {'idle-a': session(96, None), 'idle-b': session(88, None)}
            rolling.write_text(json.dumps({'sessions': only_old}), encoding='utf-8')
            self.assertEqual(claude_status.latest(now, rolling=rolling)['rate_limits']['seven_day']['used_percentage'], 96)
            normal = {'early': session(40, now - 900), 'later': session(41, now - 60), 'idle': session(30, None)}
            rolling.write_text(json.dumps({'sessions': normal}), encoding='utf-8')
            self.assertEqual(claude_status.latest(now, rolling=rolling)['rate_limits']['seven_day']['used_percentage'], 41)

    def test_usage_check_after_a_reset_card_wins_until_a_session_runs(self):
        now = time.time()
        week, hour = int(now + 2 * 86400), int(now + 3 * 3600)
        native = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 12, 88, hour, now, False, None,
                                             10080, 96, 4, week, changed_at=now - 120, secondary_changed_at=0.0)
        usage = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 11, 89, hour - 60, now - 30, False, None,
                                            10080, 2, 98, week - 60, changed_at=now - 30, secondary_changed_at=now - 30)
        merged = quota_sources.claude_newer(usage, native)
        self.assertEqual((merged.used_percent, merged.secondary_used_percent), (12, 2))   # each window from its newer source
        self.assertEqual(merged.updated_at, now)
        self.assertIs(quota_sources.claude_newer(native, native), native)
        # A /usage check older than the status line's change does not pull it back.
        older = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 1, 99, hour, now - 900, False, None,
                                            10080, 70, 30, week, changed_at=now - 900, secondary_changed_at=now - 900)
        grown = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 12, 88, hour, now, False, None,
                                            10080, 85, 15, week, changed_at=now - 60, secondary_changed_at=now - 60)
        self.assertIs(quota_sources.claude_newer(grown, older), grown)
        # A small lag either way is not a reset: more used wins.
        behind = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 10, 90, hour, now, False, None,
                                             10080, 80, 20, week, changed_at=now, secondary_changed_at=now)
        self.assertIs(quota_sources.claude_newer(behind, grown), grown)

    def test_drop_shown_by_usage_is_taken_not_held(self):
        now = time.time()
        week = int(now + 2 * 86400)
        old = quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 10, 90, None, now - 60, False, None,
                                          10080, 96, 4, week)
        fresh = lambda: quota_sources.QuotaSnapshot('claude', 'Claude Code', 300, 10, 90, None, now, False, None,
                                                    10080, 20, 80, week)
        held = quota_sources.keep_last_good(fresh(), old)
        self.assertTrue(held.held)                                                         # nothing confirms it yet
        self.assertTrue(quota_sources._CLAUDE_PROBE.pop('verify'))
        quota_sources._CLAUDE_PROBE.update(snapshot=fresh(), at=time.time())                 # /usage shows it too
        taken = quota_sources.keep_last_good(fresh(), old)
        self.assertFalse(taken.held)
        self.assertEqual(taken.secondary_used_percent, 20)

    def test_receiver_merge_keeps_when_a_figure_last_changed(self):
        with patch.dict(sys.modules, {'fcntl': SimpleNamespace()}):
            sys.modules.pop('claude_status_receiver', None)
            import claude_status_receiver as receiver
        self.addCleanup(sys.modules.pop, 'claude_status_receiver', None)
        week = {'used_percentage': 96, 'resets_at': 1900000000}
        record, _ = receiver.merge(None, 's', {'rate_limits': {'seven_day': week}}, 100.0)
        self.assertEqual(record['sessions']['s']['rate_limits']['seven_day']['changed_at'], 100.0)
        record, _ = receiver.merge(record, 's', {'rate_limits': {'seven_day': week}}, 200.0)   # a redraw repeats it
        saved = record['sessions']['s']['rate_limits']['seven_day']
        self.assertEqual((saved['observed_at'], saved['changed_at']), (200.0, 100.0))
        record, _ = receiver.merge(record, 's', {'rate_limits': {'seven_day': {**week, 'used_percentage': 2}}}, 300.0)
        self.assertEqual(record['sessions']['s']['rate_limits']['seven_day']['changed_at'], 300.0)
        record, _ = receiver.merge(record, 's', {'rate_limits': {}}, 400.0)                    # left out: kept as it was
        self.assertEqual(record['sessions']['s']['rate_limits']['seven_day']['changed_at'], 300.0)
        before = {'sessions': {'s': {'updated_at': 50.0, 'rate_limits': {'seven_day': {**week, 'observed_at': 50.0}}}}}
        record, _ = receiver.merge(before, 's', {'rate_limits': {'seven_day': week}}, 500.0)    # held from an older receiver
        self.assertIsNone(record['sessions']['s']['rate_limits']['seven_day']['changed_at'])

    def test_held_readings_age_by_observation_not_by_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            (Path(tmp) / 'a.json').write_text(json.dumps({'updated_at': now, 'rate_limits': {
                'seven_day': {'used_percentage': 39, 'resets_at': int(now + 9000), 'observed_at': now - 7 * 3600}}}),
                encoding='utf-8')
            report = claude_status.latest(now, Path(tmp))
        self.assertEqual(report['updated_at'], now)
        self.assertEqual(report['observed_at'], now - 7 * 3600)

    @unittest.skipUnless(os.name == 'nt', 'Windows status-line receiver')
    def test_receiver_saves_only_numeric_quota_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            receiver = Path(tmp) / 'receiver.ps1'
            receiver.write_bytes(Path(claude_status.__file__).with_name('claude_status.ps1').read_bytes())
            payload = {'session_id': 'test-session', 'secret': 'NEVER-SAVE',
                       'rate_limits': {'five_hour': {'used_percentage': 15, 'resets_at': 1900000000}}}
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(receiver)],
                                    input=json.dumps(payload), capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            rolling = Path(tmp) / 'claude-status.json'
            output = rolling.read_text(encoding='utf-8-sig')
            self.assertNotIn('NEVER-SAVE', output)
            self.assertFalse((Path(tmp) / 'claude-status').exists())          # one rolling file, no per-session files
            saved = json.loads(output)['sessions']['test-session']
            self.assertEqual(saved['rate_limits']['five_hour']['used_percentage'], 15)
            self.assertIn('5h left 85%', result.stdout)
            # Another session's reading goes into the same file.
            other = {'session_id': 'other', 'rate_limits': {'five_hour': {'used_percentage': 30, 'resets_at': 1900000000}}}
            subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(receiver)],
                           input=json.dumps(other), capture_output=True, text=True, timeout=10)
            # A later status line without five_hour keeps the last reading for the tray, not for display.
            payload['rate_limits'] = {'seven_day': {'used_percentage': 4, 'resets_at': 1900000000}}
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(receiver)],
                                    input=json.dumps(payload), capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('5h', result.stdout)
            sessions = json.loads(rolling.read_text(encoding='utf-8-sig'))['sessions']
            self.assertEqual(set(sessions), {'test-session', 'other'})
            saved = sessions['test-session']
            self.assertEqual(saved['rate_limits']['five_hour']['used_percentage'], 15)
            self.assertLess(saved['rate_limits']['five_hour']['observed_at'], saved['rate_limits']['seven_day']['observed_at'] + 0.001)
            self.assertEqual(saved['rate_limits']['seven_day']['used_percentage'], 4)
            changed = saved['rate_limits']['seven_day']['changed_at']
            self.assertIsNotNone(changed)
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(receiver)],
                                    input=json.dumps(payload), capture_output=True, text=True, timeout=10)
            saved = json.loads(rolling.read_text(encoding='utf-8-sig'))['sessions']['test-session']['rate_limits']
            self.assertEqual(saved['seven_day']['changed_at'], changed)                        # a repeat keeps it
            self.assertGreater(saved['seven_day']['observed_at'], changed)
            # The tray reads the rolling file: the furthest reading per window across sessions.
            report = claude_status.latest(time.time(), rolling=rolling)
            self.assertEqual(report['rate_limits']['five_hour']['used_percentage'], 30)
            self.assertEqual(report['rate_limits']['seven_day']['used_percentage'], 4)

    @unittest.skipIf(os.name == 'nt', 'macOS status-line receiver (POSIX file locks)')
    def test_mac_receiver_saves_only_numeric_quota_and_session(self):
        python = claude_status.MAC_PYTHON if Path(claude_status.MAC_PYTHON).exists() else sys.executable

        def run(payload):
            return subprocess.run([python, '-I', '-S', str(receiver)], input=json.dumps(payload),
                                  capture_output=True, text=True, timeout=10)

        with tempfile.TemporaryDirectory() as tmp:
            receiver = Path(tmp) / 'circlow-statusline.py'
            receiver.write_bytes(Path(claude_status.__file__).with_name('claude_status_receiver.py').read_bytes())
            payload = {'session_id': 'test-session', 'secret': 'NEVER-SAVE',
                       'rate_limits': {'five_hour': {'used_percentage': 15, 'resets_at': 1900000000}}}
            result = run(payload)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            rolling = Path(tmp) / 'claude-status.json'
            output = rolling.read_text(encoding='utf-8')
            self.assertNotIn('NEVER-SAVE', output)
            saved = json.loads(output)['sessions']['test-session']
            self.assertEqual(saved['rate_limits']['five_hour']['used_percentage'], 15)
            self.assertEqual(result.stdout.strip(), 'Claude Code | 5h left 85%')
            run({'session_id': 'other', 'rate_limits': {'five_hour': {'used_percentage': 30, 'resets_at': 1900000000}}})
            # A later status line without five_hour keeps the last reading for the tray, not for display.
            payload['rate_limits'] = {'seven_day': {'used_percentage': 4, 'resets_at': 1900000000}}
            result = run(payload)
            self.assertNotIn('5h', result.stdout)
            sessions = json.loads(rolling.read_text(encoding='utf-8'))['sessions']
            self.assertEqual(set(sessions), {'test-session', 'other'})
            saved = sessions['test-session']['rate_limits']
            self.assertEqual(saved['five_hour']['used_percentage'], 15)
            self.assertLessEqual(saved['five_hour']['observed_at'], saved['seven_day']['observed_at'])
            changed = saved['seven_day']['changed_at']
            self.assertIsNotNone(changed)
            run(payload)                                                                         # a redraw repeats it
            again = json.loads(rolling.read_text(encoding='utf-8'))['sessions']['test-session']['rate_limits']
            self.assertEqual(again['seven_day']['changed_at'], changed)
            report = claude_status.latest(time.time(), rolling=rolling)
            self.assertEqual(report['rate_limits']['five_hour']['used_percentage'], 30)
            self.assertEqual(report['rate_limits']['seven_day']['used_percentage'], 4)
            # Bad input writes nothing and prints nothing, not even an error.
            before = rolling.read_bytes()
            for bad in ('not json', json.dumps({'session_id': '../escape'})):
                result = subprocess.run([python, '-I', '-S', str(receiver)], input=bad,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
            self.assertEqual(rolling.read_bytes(), before)
            self.assertEqual(sorted(path.name for path in Path(tmp).iterdir()),
                             ['circlow-statusline.py', 'claude-status.json', 'claude-status.lock'])

    def test_mac_install_points_claude_code_at_the_system_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, data = Path(tmp) / 'claude', Path(tmp) / 'data'
            home.mkdir()
            (home / 'settings.json').write_text(json.dumps({'model': 'opus'}), encoding='utf-8')
            with patch.object(claude_status, 'MAC', True), \
                    patch.object(claude_status, 'RECEIVER', 'circlow-statusline.py'), \
                    patch.object(claude_status, '_mac_python_ready', return_value=True), \
                    patch.object(claude_status.providers, 'claude_home', return_value=home), \
                    patch.object(claude_status, 'data_dir', return_value=data):
                claude_status.install()
                settings = json.loads((home / 'settings.json').read_text(encoding='utf-8'))
                self.assertEqual(settings['model'], 'opus')                     # other settings kept
                receiver = data / 'circlow-statusline.py'
                self.assertEqual(settings['statusLine'],
                                 {'type': 'command', 'command': f'/usr/bin/python3 -I -S "{receiver.as_posix()}"'})
                self.assertEqual(receiver.read_bytes(),
                                 Path(claude_status.__file__).with_name('claude_status_receiver.py').read_bytes())
                self.assertTrue(claude_status.bridge_installed())
                self.assertFalse(claude_status.refresh_receiver())              # already current
                # Without the Command Line Tools, /usr/bin/python3 would offer to install them.
                with patch.object(claude_status, '_mac_python_ready', return_value=False):
                    with self.assertRaises(OSError):
                        claude_status.install()
                # Someone else's status line stays.
                settings['statusLine'] = {'type': 'command', 'command': 'my-own-line'}
                (home / 'settings.json').write_text(json.dumps(settings), encoding='utf-8')
                with self.assertRaises(ValueError):
                    claude_status.install()

    def test_rolling_file_and_leftover_session_files_are_read_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            reset = int(now + 3600)
            rolling = Path(tmp) / 'claude-status.json'
            rolling.write_text(json.dumps({'schema': 3, 'updated_at': now, 'sessions': {
                'a': {'updated_at': now - 10, 'rate_limits': {'five_hour': {'used_percentage': 40, 'resets_at': reset, 'observed_at': now - 10}}},
                'bad': {'updated_at': 'x'},
                'b': {'updated_at': now - 5, 'rate_limits': {'seven_day': {'used_percentage': 12, 'resets_at': reset + 86400, 'observed_at': now - 5}}}}}),
                encoding='utf-8')
            legacy = Path(tmp) / 'claude-status'
            legacy.mkdir()
            (legacy / 'old.json').write_text(json.dumps({'updated_at': now - 60, 'rate_limits': {
                'five_hour': {'used_percentage': 44, 'resets_at': reset, 'observed_at': now - 60}}}), encoding='utf-8')
            report = claude_status.latest(now, folder=legacy, rolling=rolling)
            self.assertEqual(report['rate_limits']['five_hour']['used_percentage'], 44)      # the furthest, from the old file
            self.assertEqual(report['rate_limits']['seven_day']['used_percentage'], 12)
            self.assertEqual(claude_status.latest(now, rolling=rolling)['rate_limits']['five_hour']['used_percentage'], 40)
            self.assertEqual(claude_status.rolling_records(rolling), claude_status.rolling_records(rolling))   # cached
            rolling.write_text('{not json', encoding='utf-8')
            self.assertIsNone(claude_status.latest(now, rolling=rolling))

    def test_processes_distinguish_desktop_from_code(self):
        rows = [SimpleNamespace(info={'name':'claude.exe', 'exe': path}) for path in (
            r'C:\node_modules\@anthropic-ai\claude-code\bin\claude.exe',
            r'D:\WindowsApps\Claude_1\app\claude.exe', r'D:\WindowsApps\Claude_1\app\claude.exe')]
        with patch.object(tps_sources.psutil, 'process_iter', return_value=rows):
            result = {r['name']:r['processes'] for r in tps_sources.running_software()}
        self.assertEqual(result, {'Claude Code':1, 'Claude 桌面':2})


if __name__ == '__main__':
    unittest.main()
