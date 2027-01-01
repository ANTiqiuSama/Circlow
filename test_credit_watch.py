import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import mac_engine
import settings_view
import tray_app
from credit_watch import CreditWatch, due_stages, parse_dates
from forecast import Forecast
from quota_sources import QuotaSnapshot


def at(day, hour=10):
    return datetime(2030, 1, day, hour).timestamp()


def reading(now, balance=500, account="a", left=40, **kw):
    s = QuotaSnapshot("codex", "Codex", 10080, 100-left, left, int(now+86400), now,
                      False, None, credits_balance=balance, account=account)
    for field, value in kw.items():
        setattr(s, field, value)
    return s


class CreditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "credits.json"
        self.watch = CreditWatch(self.path)
        self.notice = Mock(return_value=True)

    def tick(self, now, **kw):
        snapshot = reading(now, **kw)
        self.watch.tick(snapshot, now, self.notice)
        return self.watch.view(snapshot, now)

    def test_meter_uses_account_peak_even_beyond_the_rate_window(self):
        self.tick(at(1), balance=800)
        self.watch = CreditWatch(self.path)
        self.assertEqual(self.tick(at(10), balance=200).fraction, .25)
        self.assertEqual(self.tick(at(11), balance=200, account="b").fraction, 1)
        self.assertEqual(self.tick(at(12), balance=0).fraction, 0)
        self.assertIsNone(self.tick(at(13), balance=None).fraction)
        self.assertIsNone(self.tick(at(14), stale=True).fraction)
        self.assertEqual(self.tick(at(15), balance=900).peak, 900)

    def test_credit_meter_beside_week_and_tps_does_not_replace_zero_plan(self):
        import agent_panel
        now = at(18)
        self.watch.configure("a", "2030-01-20", at(1))
        self.tick(at(1), balance=1000)
        tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.credit_watch = self.watch
        tray.agents = []
        tray.performance = {"providers": {"codex": {"display_tps": 123}}}
        tray.agent_groups = SimpleNamespace(compose=lambda agents: [])
        tray.tps_monitor = SimpleNamespace(events=[])
        tray.history = None
        with patch("time.time", return_value=now):
            for left in (81, 0):
                tray.snapshots = {"codex": reading(now, left=left)}
                model = tray.panel("codex")
                self.assertEqual(len(model.columns()), 3)
                self.assertEqual(model.quota[0][1], left)
                self.assertIsNone(model.figure_of(0))
                self.assertEqual(model.credit_meter.fraction, .5)
                self.assertEqual(model.credit_meter.note, "01/20 到期")
                self.assertEqual(model.tps, 123)
                panel = mac_engine.panel_view(model, now)
                self.assertEqual(len(panel["columns"]), 1)
                self.assertEqual(panel["extra"]["tone"], "credits")
                self.assertEqual(panel["extra"]["fraction"], .5)
                self.assertEqual(panel["tps"]["value"], "123.0")
                scene = agent_panel.Scene()
                scene.set_model(model, 0)
                for scale in (1, 1.25, 2):
                    self.assertIsNotNone(scene.render(scale))

    def test_dates_and_clearing(self):
        self.watch.configure("a", "2030-01-21，2030-01-20, 2030-01-20", at(2))
        self.assertEqual(self.tick(at(3)).dates, ("2030-01-20", "2030-01-21"))
        for invalid in ("2030-02-29", "2030-01-01", "20300105", "bad,date"):
            with self.assertRaises(ValueError):
                self.watch.configure("a", invalid, at(3))
        self.assertEqual(self.tick(at(5)).days, 15)
        self.watch.configure("a", "", at(6))
        self.assertIsNone(self.tick(at(18)).days)
        self.notice.assert_not_called()
        self.assertEqual(parse_dates("2032-02-29"), ["2032-02-29"])

    def test_stages_persist_even_after_restart_and_edit(self):
        self.watch.configure("a", "2030-01-20", at(1))
        self.tick(at(13, 8))
        self.notice.assert_not_called()
        for count, day in enumerate((13, 17, 19, 20), 1):
            v = self.tick(at(day))
            self.assertTrue(v.urgent)
            self.assertIn("01/20", self.notice.call_args.args[0])
            self.assertEqual(self.notice.call_count, count)
            self.watch = CreditWatch(self.path)
            self.watch.configure("a", "2030-01-20", at(day))
            self.tick(at(day, 16))
            self.assertEqual(self.notice.call_count, count)
        self.assertFalse(self.tick(at(21)).urgent)
        self.assertEqual(self.notice.call_count, 4)

    def test_offline_catchup_multi_grant_and_failed_delivery(self):
        self.watch.configure("a", "2030-01-20,2030-01-21", at(2))
        self.notice.return_value = False
        self.tick(at(18, 6))
        self.assertEqual(self.notice.call_count, 1)
        self.notice.return_value = True
        self.tick(at(18))
        self.assertEqual(self.notice.call_count, 2)
        self.assertIn("01/20、01/21", self.notice.call_args.args[0])
        self.assertNotIn("需日均", self.tick(at(18, 17)).projection)
        self.assertEqual(self.notice.call_count, 2)
        self.assertEqual(due_stages(["2030-01-19"], {}, at(20)), {})

    def test_top_up_prompts_once_and_no_accounts_mix(self):
        self.tick(at(1))
        self.tick(at(2))
        self.assertEqual(self.notice.call_count, 1)
        self.watch.configure("a", "2030-01-20", at(2))
        self.tick(at(3), balance=600)
        self.assertEqual(self.notice.call_count, 2)
        self.assertIsNone(self.tick(at(18), account="b", balance=0).days)
        for balance in (0, float("inf")):
            self.tick(at(19), balance=balance)
        self.assertEqual(self.notice.call_count, 2)
        with patch("accounts.key", return_value="b"):
            fake = SimpleNamespace(snapshots={"codex": reading(at(18))}, record_root=self.path.parent,
                                   credit_watch=self.watch, notify=self.notice)
            tray_app.QuotaTray.check_credits(fake, at(18))
            with self.assertRaises(ValueError):
                tray_app.QuotaTray.save_credit_dates(fake, "a", "")
        self.assertEqual(self.notice.call_count, 2)

    def test_missing_sample_never_invents_a_balance(self):
        self.watch.configure("a", "2030-01-20", at(1))
        for kw in (dict(stale=True), dict(error="offline"), dict(held=True), dict(balance=None),
                   dict(updated_at=at(1)), dict(balance=float("nan"))):
            view = self.tick(at(18), **kw)
            self.assertIsNone(view.balance)
            self.assertIsNone(view.pace)
        self.assertIn("待读取", self.notice.call_args.args[1])
        self.notice.assert_called_once()
        self.assertFalse(self.watch.accounts["a"]["samples"])

    def test_steady_and_active_credit_rates(self):
        self.watch.configure("a", "2030-01-25", at(1))
        self.assertIsNone(self.tick(at(1)).pace)
        self.assertEqual(self.tick(at(2)).pace, 0)
        self.assertIn("需日均", self.tick(at(2)).projection)
        for hour in range(1, 25):
            current = self.tick(at(2) + hour * 3600, balance=500-hour, left=0)
        self.assertEqual(current.pace, 12)
        self.assertIn("预计总余额", current.projection)
        self.watch = CreditWatch(self.path)
        self.assertEqual(self.tick(at(3), balance=476).pace, 12)
        self.assertIsNone(self.tick(at(3, 11), balance=900).pace)

    def test_expiry_drop_and_unexplained_steps_do_not_become_usage(self):
        self.watch.configure("a", "2030-01-20, 2030-02-10", at(1))
        self.tick(at(19))
        self.tick(at(21, 7))
        view = self.tick(at(21, 8), balance=100, left=0)
        self.assertIsNone(view.pace)
        self.assertEqual(view.days, 20)
        self.tick(at(22, 8), balance=100)
        self.assertIsNone(self.tick(at(22, 9), balance=50, left=75).pace)
        self.assertIsNone(self.tick(at(23), balance=30, left=0).pace)

    def test_transient_file_lock_does_not_drop_an_alert(self):
        import os
        replace = os.replace
        def once(src, dst):
            if locked.call_count == 1:
                raise PermissionError()
            replace(src, dst)
        self.watch.configure("a", "2030-01-20", at(1))
        with patch("local_files.os.replace", side_effect=once) as locked, patch("local_files.os.name", "nt"):
            self.tick(at(18))
        self.watch = CreditWatch(self.path)
        self.tick(at(18, 15))
        self.notice.assert_called_once()

    def test_invalid_file_is_preserved(self):
        self.path.write_text("broken", encoding="utf-8")
        self.watch = CreditWatch(self.path)
        self.tick(at(1))
        with self.assertRaises(OSError):
            self.watch.configure("a", "", at(2))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "broken")

    def test_plan_and_balance_remain_separate_on_both_desktops(self):
        self.watch.configure("a", "2030-01-20", at(1))
        snapshot = reading(at(18))
        plan = Forecast("ok", "够用", 0.5)
        tray = SimpleNamespace(credit_watch=self.watch, snapshots={"codex": snapshot},
                               scheduler=Mock(plan=Mock(return_value=(20, ""))), performance={},
                               reset_outlook=None, detail_sections=lambda p: [],
                               headline_forecast=lambda p: ("重置前够用", "ok"),
                               window_outlooks=lambda p, now: [("每周", plan, 40, snapshot.resets_at, 10080)])
        text, tone = settings_view.detail_outlook(tray, snapshot, at(18))
        self.assertIn("12%", text)
        self.assertEqual(tone, "ok")
        mac = mac_engine.detail_view(tray, "codex", at(18))
        self.assertEqual(mac["forecast"], text)
        self.assertEqual(mac["credits"]["dates"], "2030-01-20")
        self.assertEqual(mac["credits"]["value"], "500")
        self.assertTrue(mac["credits"]["urgent"])
        snapshot.stale = True
        self.assertEqual(settings_view.detail_outlook(tray, snapshot, at(18))[0], "")
