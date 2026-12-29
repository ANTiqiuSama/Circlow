"""Mac production entry points must own recovery only while holding the lock."""
import plistlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import mac_engine
import mac_menu
import settings_mac


class MacRecordSafetyTests(unittest.TestCase):
    def test_engine_recovers_before_reading_and_uses_installed_bundle_revision(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bundle = root / "Circlow.app"
        (bundle / "Contents").mkdir(parents=True)
        info = bundle / "Contents" / "Info.plist"
        info.write_bytes(plistlib.dumps({"CFBundleVersion": "73", "CirclowCommit": "abcdef0"}))
        data = root / "Application Support" / "Circlow"
        with patch.object(mac_menu, "DATA_DIR", data), patch.object(settings_mac, "app_bundle", return_value=bundle), \
                patch("record_safety.checkpoint") as checkpoint, \
                patch("tray_app.load_cached_snapshots", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                mac_engine.make_tray({}, **mac_menu.record_options())
            checkpoint.assert_called_once_with(data, startup_build="macOS 73 abcdef0")
            checkpoint.reset_mock()
            with self.assertRaises(StopIteration):
                mac_engine.make_tray({})
            checkpoint.assert_not_called()
            info.write_bytes(b"not a plist")
            self.assertEqual(mac_menu.record_options()["record_build"], "macOS bundle")
        self.assertFalse(data.exists())

    def test_second_instance_and_smoke_never_open_record_stores(self):
        with patch.object(mac_menu, "_lock_instance", return_value=None), \
                patch.object(mac_menu, "record_options") as recovery, \
                patch.object(mac_menu, "smoke_menu", return_value=0), \
                patch.object(sys, "argv", ["circlow-engine", "--smoke-menu"]):
            self.assertEqual(mac_engine.run_engine(), mac_engine.EXIT_RUNNING)
            self.assertEqual(mac_menu.main(), 0)
            recovery.assert_not_called()

    def test_multiple_shutdown_notifications_flush_once(self):
        stopped = threading.Event()
        tray = SimpleNamespace(stop_event=stopped, exit_app=Mock(side_effect=stopped.set))
        mac_menu._finish_tray(tray)
        mac_menu._finish_tray(tray)
        tray.exit_app.assert_called_once_with()
