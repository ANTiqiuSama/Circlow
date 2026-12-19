"""macOS settings window bridge: commands between the processes, launching,
the login item and the actions a settings window sends to the menu bar."""
import os
import plistlib
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

import settings_mac


class TempData(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.dict(os.environ, {"LOCALAPPDATA": self.folder.name})
        patcher.start()
        self.addCleanup(patcher.stop)


class CommandChannelTest(TempData):
    def test_settings_feed_preserves_real_errors_and_expires(self):
        from quota_sources import placeholder
        from refresh_scheduler import RefreshScheduler
        path = settings_mac.data_dir() / "mac-live.json"
        path.parent.mkdir()
        feed = settings_mac.MenuView(path)
        scheduler = RefreshScheduler(["codex"], 5.0)
        scheduler.take_due(5.0)
        tray = SimpleNamespace(snapshots={"codex": placeholder("codex", "读取超时")}, scheduler=scheduler)
        feed.publish(tray, 5.0)
        snapshots, plans = feed.read(7.0)
        self.assertEqual(snapshots["codex"].error, "读取超时")
        self.assertFalse(snapshots["codex"].stale)
        self.assertEqual(plans.plan("codex", 7.0), (0.0, "正在刷新"))
        self.assertEqual(feed.read(5.0 + feed.MAX_AGE)[0], {})

    def test_commands_arrive_once_in_order_and_partial_files_are_ignored(self):
        # Separate clock ticks, including a repeated command with a different payload.
        with patch.object(settings_mac.time, "time", side_effect=[1001.0, 1002.0]):
            settings_mac.send_command(settings_mac.MENU, "refresh")
            settings_mac.send_command(settings_mac.MENU, "refresh", providers=["mimo"])
        (settings_mac.commands_dir(settings_mac.MENU) / "9999-partial.tmp").write_text("{", encoding="utf-8")
        taken = settings_mac.take_commands(settings_mac.MENU)
        self.assertEqual(taken, [{"name": "refresh"}, {"name": "refresh", "providers": ["mimo"]}])
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [])
        self.assertEqual(settings_mac.take_commands(settings_mac.SETTINGS), [])

    def test_commands_sent_in_one_clock_tick_keep_send_order(self):
        # Coarse Windows clocks can repeat. Reverse the UUIDs to expose any
        # accidental reliance on random filename suffixes for ordering.
        suffixes = [SimpleNamespace(hex=char * 32) for char in "f80"]
        with patch.object(settings_mac.time, "time", return_value=1001.0), \
                patch.object(settings_mac.time, "monotonic_ns", return_value=12345), \
                patch.object(settings_mac.uuid, "uuid4", side_effect=suffixes):
            settings_mac.send_command(settings_mac.MENU, "reload")
            settings_mac.send_command(settings_mac.MENU, "refresh", providers=["codex"])
            settings_mac.send_command(settings_mac.MENU, "quit")
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [
            {"name": "reload"}, {"name": "refresh", "providers": ["codex"]}, {"name": "quit"}])
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [])

    def test_open_settings_raises_a_running_window_or_starts_one(self):
        popen = Mock()
        self.assertEqual(settings_mac.open_settings("iq", popen=popen, running=lambda: True), "raised")
        popen.assert_not_called()
        self.assertEqual(settings_mac.take_commands(settings_mac.SETTINGS), [{"name": "show", "page": "iq"}])
        self.assertEqual(settings_mac.open_settings("iq", popen=popen, running=lambda: False), "started")
        self.assertEqual(popen.call_args.args[0][-2:], ["--settings", "iq"])
        settings_mac.open_settings(None, popen=popen, running=lambda: False)
        self.assertEqual(popen.call_args.args[0][-1], "--settings")

    @unittest.skipUnless(sys.platform == "darwin", "flock is not on Windows")
    def test_settings_running_follows_the_window_lock(self):
        import fcntl
        self.assertFalse(settings_mac.settings_running())
        path = settings_mac.data_dir() / "mac-settings.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen = []
            # flock is per open file description: check from another thread's own handle.
            thread = threading.Thread(target=lambda: seen.append(settings_mac.settings_running()))
            thread.start()
            thread.join()
            self.assertEqual(seen, [True])
        self.assertFalse(settings_mac.settings_running())


class LaunchTest(TempData):
    def test_login_item_is_a_launch_agent_that_opens_the_bundle(self):
        agent = Path(self.folder.name) / "LaunchAgents" / "x.plist"
        bundle = Path("/Applications/Circlow.app")
        with patch.object(settings_mac, "launch_agent_path", return_value=agent), \
                patch.object(settings_mac, "app_bundle", return_value=bundle):
            self.assertFalse(settings_mac.login_item_enabled())
            settings_mac.set_login_item(True)
            self.assertTrue(settings_mac.login_item_enabled())
            with agent.open("rb") as handle:
                plist = plistlib.load(handle)
            self.assertEqual(plist["ProgramArguments"], ["/usr/bin/open", "-a", str(bundle)])
            self.assertTrue(plist["RunAtLoad"])
            settings_mac.set_login_item(False)
            self.assertFalse(agent.exists())

    def test_relaunch_reopens_the_bundle_after_a_pause(self):
        with patch.object(settings_mac, "app_bundle", return_value=PurePosixPath("/Applications/Circlow Beta.app")):
            command = settings_mac.relaunch_command()
        self.assertEqual(command[:2], ["/bin/sh", "-c"])
        self.assertIn('sleep 1; /usr/bin/open -n "/Applications/Circlow Beta.app"', command[2])

    def test_shell_open_uses_open_and_skips_windows_targets(self):
        with patch.object(settings_mac.subprocess, "Popen") as popen:
            settings_mac.shell_open("ms-settings:taskbar")
            popen.assert_not_called()
            settings_mac.shell_open(PurePosixPath("/tmp/x"))
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/open", "/tmp/x"])


class MenuCommandTest(unittest.TestCase):
    def tray(self):
        tray = Mock()
        tray.iq_lock = threading.Lock()
        tray.aa_lock = threading.Lock()
        return tray

    def test_refresh_and_end_commands(self):
        tray = self.tray()
        self.assertIsNone(settings_mac.handle_menu_command(tray, {"name": "refresh", "providers": ["mimo"]}, 5.0))
        tray.scheduler.request.assert_called_once_with(["mimo"], 5.0, "设置页刷新")
        tray.wake.set.assert_called_once()
        self.assertEqual(settings_mac.handle_menu_command(tray, {"name": "restart"}), "restart")
        self.assertEqual(settings_mac.handle_menu_command(tray, {"name": "quit"}), "quit")
        with self.assertLogs("Circlow", "WARNING"):
            self.assertIsNone(settings_mac.handle_menu_command(tray, {"name": "bogus"}))

    def test_reload_rereads_preferences_summaries_and_iq(self):
        import tray_app
        tray = self.tray()
        with patch.object(tray_app, "load_preferences", return_value={"herdr": False}), \
                patch("model_iq.load_config", return_value="cfg"), patch("model_iq.load_state", return_value="st"), \
                patch("grok_iq.load_state", return_value="grok"), patch("aa_iq.load_state", return_value="aa"):
            settings_mac.handle_menu_command(tray, {"name": "reload"})
        tray.apply_preferences.assert_called_once_with({"herdr": False})
        self.assertEqual((tray.iq_config, tray.iq_state, tray.grok_iq), ("cfg", "st", "grok"))
        tray.iq_wake.set.assert_called_once()
        self.assertEqual(tray.aa_state, "aa")
        tray.aa_wake.set.assert_called_once()


class SettingsTrayTest(TempData):
    def settings_tray(self):
        import tray_app
        with patch.object(tray_app.QuotaTray, "__init__", lambda self, icons=None: None):
            tray = settings_mac.make_settings_tray()
        tray.stop_event = threading.Event()
        return tray

    def test_actions_for_the_menu_bar_become_commands(self):
        import tray_app
        tray = self.settings_tray()
        tray.request_refresh()
        tray.exit_app()
        self.assertTrue(tray.stop_event.is_set())
        self.assertEqual([c["name"] for c in settings_mac.take_commands(settings_mac.MENU)], ["refresh", "quit"])
        tray.stop_event.clear()
        saved = ["codex", "grok"]                                 # the switches as saved right now
        with patch.object(tray_app.provider_registry, "enabled_keys", side_effect=lambda: list(saved)), \
                patch.object(tray_app.provider_registry, "set_provider_choices") as choose:
            tray.set_providers({"codex": True})                   # no change: nothing happens
            choose.assert_not_called()
            tray.set_providers({"codex": False})
            choose.assert_called_with({"codex": False})
            saved.remove("codex")
            tray.set_providers({"codex": True})                   # back on in the same sitting: a change too
            choose.assert_called_with({"codex": True})
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [{"name": "restart"}, {"name": "restart"}])
        self.assertFalse(tray.stop_event.is_set())                # the window stays open while the menu bar restarts

    def test_refresh_from_details_targets_only_the_open_provider(self):
        tray = self.settings_tray()
        tray.snapshots = {"codex": object(), "grok": object()}
        with patch.object(settings_mac, "process_running", return_value=True):
            self.assertTrue(tray.request_source_refresh("codex"))
            self.assertFalse(tray.request_source_refresh("gemini"))
        with patch.object(settings_mac, "process_running", return_value=False):
            self.assertFalse(tray.request_source_refresh("grok"))
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [{"name": "refresh", "providers": ["codex"]}])

    def test_the_window_takes_the_ledger_the_menu_bar_saves(self):
        # Another process than the menu bar: rather than reading every log
        # again, it takes the day totals the menu bar saves each minute.
        import usage_ledger
        from usage_store import local_day
        now = time.time()
        today = int(local_day(now))
        ledger = usage_ledger.UsageLedger([], [], None)
        ledger.totals, ledger.costs, ledger.refreshed_at = {"claude": {today: 63_200_000}}, {"claude": {today: 24.5}}, now
        ledger.save()
        tray = self.settings_tray()
        tray.tps_monitor = SimpleNamespace(ledger=None)
        tray.ledger_loop = Mock(side_effect=AssertionError("the logs are not read here"))
        tray.take_ledger(now)
        self.assertEqual((tray.usage_ledger.day("claude", today), tray.usage_ledger.cost("claude", today)), (63_200_000, 24.5))
        self.assertIs(tray.tps_monitor.ledger, tray.usage_ledger)
        self.assertTrue(tray.usage_ledger.covers(today, now))
        ledger.totals = {"claude": {today: 64_000_000}}
        ledger.refreshed_at = now + 60
        ledger.save()
        os.utime(usage_ledger.saved_path(), ns=(time.time_ns(), time.time_ns() + 1_000_000_000))
        tray.take_ledger(now + 60)                                # rewritten: taken again
        self.assertEqual(tray.usage_ledger.day("claude", today), 64_000_000)

    def test_without_a_fresh_saved_ledger_the_window_reads_the_logs(self):
        import usage_ledger
        now = time.time()
        ledger = usage_ledger.UsageLedger([], [], None)
        ledger.refreshed_at = now - usage_ledger.SAVED_STALE - 60    # the menu bar stopped long ago
        ledger.save()
        tray = self.settings_tray()
        tray.tps_monitor = SimpleNamespace(ledger=None)
        started, calls = threading.Event(), []
        tray.ledger_loop = lambda save=True: (calls.append(save), started.set())
        tray.take_ledger(now)
        self.assertTrue(started.wait(2))
        self.assertTrue(tray.own_ledger)
        tray.take_ledger(now + 2)                                 # once only
        self.assertEqual(calls, [False])                          # and it does not save what it read

    def test_the_menu_bar_choice_is_a_preference_applied_without_a_restart(self):
        import tray_app
        tray = self.settings_tray()
        with patch.object(tray_app, "load_preferences", return_value={}):
            self.assertIsNone(tray.menu_bar_choice())             # nothing saved: every source has its icon
        with patch.object(tray_app, "load_preferences", return_value={"menu_bar": ["claude"]}):
            self.assertEqual(tray.menu_bar_choice(), ["claude"])
        with patch.object(tray_app.QuotaTray, "save_preferences") as save:
            tray.save_preferences({"menu_bar": ["claude"]})
        save.assert_called_once_with({"menu_bar": ["claude"]})
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [{"name": "reload"}])

    def test_startup_switch_uses_the_login_item(self):
        tray = self.settings_tray()
        with patch.object(settings_mac, "login_item_enabled", return_value=False), \
                patch.object(settings_mac, "set_login_item") as set_item:
            self.assertFalse(tray.startup_enabled())
            tray.toggle_startup()
        set_item.assert_called_once_with(True)

    def test_mimo_login_runs_the_console_login_and_refreshes_the_menu_bar(self):
        import mimo_usage
        import threading as threads
        tray = self.settings_tray()
        finished = threads.Event()

        def fake_login(interactive=True):            # never opens a real browser in tests
            finished.set()
            return Mock()
        with patch.object(mimo_usage, "edge_path", return_value="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"), \
                patch.object(mimo_usage, "login", side_effect=fake_login) as login:
            tray.mimo_login()
            self.assertTrue(finished.wait(5))
            for _ in range(50):
                if not getattr(tray, "mimo_login_running", False):
                    break
                time.sleep(0.02)
        login.assert_called_once_with(interactive=True)
        self.assertTrue(tray.mimo_login_result.startswith("登录成功"))
        self.assertEqual(settings_mac.take_commands(settings_mac.MENU), [{"name": "refresh", "providers": ["mimo"]}])

    def test_mimo_login_without_a_browser_explains_instead(self):
        import mimo_usage
        tray = self.settings_tray()
        with patch.object(mimo_usage, "edge_path", return_value=None), \
                patch.object(mimo_usage, "login") as login, patch.object(settings_mac, "show_text") as show:
            tray.mimo_login()
        login.assert_not_called()
        show.assert_called_once()
        self.assertIn("未找到 Chrome", tray.mimo_login_result)


class RetinaPictureTest(unittest.TestCase):
    """Settings pictures drawn at the screen's scale, Tk given 1x copies."""

    def test_intersect_and_flip_to_the_content_view(self):
        self.assertEqual(settings_mac.intersect((0, 0, 10, 10), (5, 5, 10, 10)), (5, 5, 5, 5))
        self.assertIsNone(settings_mac.intersect((0, 0, 10, 10), (10, 0, 5, 5)))
        self.assertIsNone(settings_mac.intersect(None, (0, 0, 1, 1)))
        overlay = settings_mac.NativeOverlay.__new__(settings_mac.NativeOverlay)
        overlay.content = Mock(isFlipped=Mock(return_value=False))
        self.assertEqual(overlay.to_content((10, 20, 30, 40), 760), ((10, 700), (30, 40)))
        overlay.content.isFlipped.return_value = True
        self.assertEqual(overlay.to_content((10, 20, 30, 40), 760), ((10, 20), (30, 40)))

    def test_picture_factor_follows_the_override(self):
        import settings_window
        with patch.dict(os.environ, {"CODEX_QUOTA_PICTURE_SCALE": "2"}):
            self.assertEqual(settings_window.picture_factor(), 2)
        with patch.dict(os.environ, {"CODEX_QUOTA_PICTURE_SCALE": "1"}):
            self.assertEqual(settings_window.picture_factor(), 1)

    def test_photo_gives_tk_a_one_x_copy_and_keeps_the_original(self):
        from PIL import Image
        import settings_window

        class Photo:
            count = 0

            def __init__(self, image):
                Photo.count += 1
                self.name, self.size, self.pasted = f"photo{Photo.count}", image.size, []

            def width(self):
                return self.size[0]

            def height(self):
                return self.size[1]

            def paste(self, image):
                self.pasted.append(image.size)

            def __str__(self):
                return self.name

        window = settings_window.SettingsWindow.__new__(settings_window.SettingsWindow)
        window.f, window.hires, window.ImageTk = 2, {}, Mock(PhotoImage=Photo)
        sharp = Image.new("RGB", (480, 338), "#202020")
        photo = window.photo(sharp)
        self.assertEqual(photo.size, (240, 169))                 # Tk lays it out at its own size
        self.assertIs(window.hires["photo1"], sharp)             # the overlay shows this one
        again = window.photo(Image.new("RGB", (480, 338), "#303030"), photo)
        self.assertIs(again, photo)                              # same size: pasted, no new photo
        self.assertEqual(photo.pasted, [(240, 169)])
        window.f, window.hires = 1, {}
        plain = window.photo(Image.new("RGB", (10, 10)))
        self.assertEqual(plain.size, (10, 10))
        self.assertEqual(window.hires, {})                       # Windows: nothing kept


class NativeSwitchTest(unittest.TestCase):
    """Settings switches as NSSwitch over a blank Tk canvas."""

    def overlay(self):
        overlay = settings_mac.NativeOverlay.__new__(settings_mac.NativeOverlay)
        overlay.switches, overlay.by_tag = {}, {}
        return overlay

    def test_flipping_the_native_switch_sets_the_variable_and_runs_the_command(self):
        overlay = self.overlay()
        variable, command = Mock(), Mock()
        variable.get.return_value = False
        overlay.add_switch("canvas.a", variable, command)
        overlay.add_switch("canvas.b", Mock(), None)
        self.assertEqual(overlay.by_tag, {1: "canvas.a", 2: "canvas.b"})
        overlay.switch_toggled(1, True)
        variable.set.assert_called_once_with(True)
        command.assert_called_once()
        variable.get.return_value = True
        overlay.switch_toggled(1, True)                  # already on: no second write
        variable.set.assert_called_once()
        overlay.switch_toggled(99, True)                 # unknown tag: ignored

    def test_switches_made_while_the_window_builds_are_queued(self):
        import settings_window
        with patch.object(settings_window.SettingsWindow, "__init__", lambda self, *a, **k: None), \
                patch.object(settings_mac, "NativeOverlay") as overlay_class:
            window = settings_mac.make_window(None, None)
        overlay_class.assert_called_once_with(window)
        overlay_class.return_value.start.assert_called_once()
        window.tk = Mock()
        variable = Mock()
        with patch.object(settings_mac, "native_switch_size", return_value=(54, 24)):
            canvas = window.switch({"bg": "#202020"}, variable)
        self.assertEqual(window.tk.Canvas.call_args.kwargs["width"], 54)
        overlay_class.return_value.add_switch.assert_called_with(canvas, variable, None)


if __name__ == "__main__":
    unittest.main()
