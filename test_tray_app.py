import threading
from types import SimpleNamespace
import time
import unittest

import agent_panel
from unittest.mock import ANY, Mock, call, patch

import sys
if sys.platform != "win32":
    # The Windows tray: pystray icons and Win32 hover windows. The Mac
    # menu bar is covered by test_mac_menu and test_mac_panel.
    raise unittest.SkipTest("Windows tray (pystray, Win32 hover windows)")

import pystray
from test_tray_logic import PanelFixture
from PIL import Image

import tray_app
from tray_app import PROVIDERS, QuotaTray, reset_countdown, startup_command
from hover_details import HoverDetails, HoverIcon, TrackingTooltip, is_window_covered, tooltip_position, wintypes
from refresh_scheduler import RefreshScheduler
from quota_sources import QuotaSnapshot


class TrayMenuTests(unittest.TestCase):
    def test_packaged_restart_owns_new_python_runtime(self):
        with patch.object(tray_app.sys, 'frozen', True, create=True), \
                patch.dict(tray_app.os.environ, {'EXISTING_SETTING':'keep'}):
            result = tray_app.restart_environment()
        self.assertEqual(result['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        self.assertEqual(result['EXISTING_SETTING'], 'keep')

    def setUp(self):
        # Exercise the real pystray menu validation without quota requests.
        self.tray = QuotaTray.__new__(QuotaTray)
        self.tray.open_provider = Mock()
        self.tray.open_details = Mock()
        self.tray.request_refresh = Mock()
        self.tray.request_source_refresh = Mock()
        self.tray.open_settings_page = Mock()
        self.tray.exit_app = Mock()
        self.tray.snapshots = {key: tray_app.placeholder(key) for key in PROVIDERS}

    def test_all_provider_menus_construct_and_default_clicks_stay_bound(self):
        menus = {provider: self.tray.build_menu(provider) for provider in PROVIDERS}
        icon = Mock(spec=pystray.Icon)
        # Invoke after ALL menus are built to catch accidental late binding.
        for provider, menu in menus.items():
            with self.subTest(provider=provider):
                defaults = [item for item in menu.items if item.default]
                self.assertEqual(len(defaults), 1)
                self.assertEqual(defaults[0].text, "打开来源")
                menu(icon)
        self.assertEqual(self.tray.open_provider.call_args_list,
                         [call(provider) for provider in PROVIDERS])
        self.tray.request_refresh.assert_not_called()

    def test_compact_menu_actions_stay_bound_to_the_current_source(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                menu = self.tray.build_menu(provider)
                rows = [item for item in menu if item is not pystray.Menu.SEPARATOR]
                self.assertEqual([item.text for item in rows[1:]],
                                 ["额度详情…", "立即刷新", "打开来源", "设置…", "退出环流"])
                self.assertFalse(rows[0].enabled)
                self.assertIn(self.tray.snapshots[provider].label, rows[0].text)
                for item in rows[1:]:
                    item(None)
                self.tray.open_details.assert_called_with(provider)
                self.tray.request_source_refresh.assert_called_with(provider)
                self.tray.open_provider.assert_called_with(provider)
                self.tray.open_settings_page.assert_called_with("overview")
                self.assertTrue(self.tray.exit_app.called)
        self.tray.request_refresh.assert_not_called()

    def test_claude_choice_persists_and_requests_clean_restart(self):
        for enabled in (False, True):
            active = {"codex": "C", **({"claude": "A"} if enabled else {})}
            with self.subTest(enabled=enabled), patch.object(tray_app, "PROVIDERS", active), \
                    patch.object(tray_app.provider_registry, "set_provider_choices") as save:
                self.tray.toggle_claude()
                save.assert_called_once_with({"claude": not enabled})
                self.assertTrue(self.tray.restart_requested)
        self.assertEqual(self.tray.exit_app.call_count, 2)


class HoverTests(unittest.TestCase):
    def test_dwell_live_updates_switch_and_leave(self):
        popup = Mock()
        text = Mock(return_value="first sample")
        hover = HoverDetails({}, text, threading.Event())
        rect = (1600, 1030, 1624, 1054)
        hover.update(popup, "codex", rect, 10)
        hover.update(popup, "codex", rect, 10.3)
        popup.show.assert_not_called()
        hover.update(popup, "codex", rect, 10.5)
        popup.show.assert_called_once_with("first sample", rect)
        text.return_value = "second sample"
        popup.hide.reset_mock()
        hover.update(popup, "codex", rect, 11.5)
        popup.show.assert_called_with("second sample", rect)
        popup.hide.assert_not_called()
        hover.update(popup, "grok", rect, 12)
        popup.hide.assert_called_once()
        popup.show.reset_mock()
        hover.update(popup, None, None, 12.5)
        hover.update(popup, "grok", rect, 13)
        popup.show.assert_not_called()

    def test_position_supports_both_taskbar_edges_and_negative_monitors(self):
        cases = [
            ((1600, 1030, 1624, 1054), (520, 240), (0, 0, 1920, 1024)),
            ((20, 0, 44, 24), (520, 240), (0, 56, 1920, 1080)),
            ((-200, -100, -176, -76), (520, 240), (-3840, -2160, 0, 0)),
            ((-3830, -2100, -3806, -2076), (520, 240), (-3840, -2160, 0, 0)),
        ]
        for anchor, size, work in cases:
            with self.subTest(anchor=anchor):
                x, y = tooltip_position(anchor, size, work)
                self.assertGreaterEqual(x, work[0])
                self.assertGreaterEqual(y, work[1])
                self.assertLessEqual(x + size[0], work[2])
                self.assertLessEqual(y + size[1], work[3])

    def test_v4_mouse_and_keyboard_activation_dispatch_once(self):
        opened = Mock()
        icon = HoverIcon("hover-test", Image.new("RGBA", (16, 16)),
            menu=pystray.Menu(pystray.MenuItem("Open", opened, default=True)))
        icon._version4 = True
        with patch.object(icon, "update_menu"):
            for event in (0x0202, 0x0400, 0x0202, 0x0401):
                icon._on_notify(0, (37 << 16) | event)
        self.assertEqual(opened.call_count, 2)

    def test_v4_context_menu_maps_to_existing_pystray_handler(self):
        icon = HoverIcon("hover-menu-test", Image.new("RGBA", (16, 16)))
        icon._version4 = True
        with patch.object(pystray.Icon, "_on_notify") as legacy:
            icon._on_notify(0, (37 << 16) | 0x007B)
            legacy.assert_called_once_with(0, 0x0205)

    def test_native_context_menu_stays_alive_during_refresh_and_reopens(self):
        from pystray._util import win32
        for version, event in ((True, (37 << 16) | 0x007B), (False, 0x0205)):
            chosen = Mock()
            icon = HoverIcon("compact-test", Image.new("RGBA", (16, 16)),
                             menu=pystray.Menu(pystray.MenuItem("Settings", chosen)))
            icon._version4 = version
            icon._hwnd = 123
            icon.dismiss_hover = threading.Event()

            def track(handle, *_):
                self.assertTrue(icon.menu_open)
                self.assertTrue(icon.dismiss_hover.is_set())
                icon.update_menu()
                self.assertEqual(icon._menu_handle[0], handle)
                icon._on_notify(0, event)  # do not enter a nested menu
                return 1

            with patch.object(win32, "SetForegroundWindow"), patch.object(win32, "PostMessage") as post, \
                    patch.object(win32, "TrackPopupMenuEx", side_effect=track) as popup:
                try:
                    for _ in range(2):
                        icon._on_notify(0, event)
                        if version:
                            icon._on_notify(0, (37 << 16) | 0x0205)
                        self.assertFalse(icon.menu_open)
                        self.assertTrue(icon.suppress_hover)
                        self.assertFalse(icon.hover_open)
                    self.assertEqual(popup.call_count, 2)
                    self.assertEqual(chosen.call_count, 2)
                    self.assertEqual(post.call_args_list, [call(123, 0, 0, 0)] * 2)
                finally:
                    if icon._menu_handle:
                        win32.DestroyMenu(icon._menu_handle[0])
                        icon._menu_handle = None

    def test_menu_dismisses_hover_and_clears_cached_target(self):
        icon = SimpleNamespace(menu_open=True, details_visible=True)
        agents = SimpleNamespace(dismiss_hover=threading.Event(), panel=Mock())
        hover = HoverDetails({"codex": icon}, lambda _: "", threading.Event(), agents)
        hover.candidate = "codex"
        hover._pointer_held = object()
        panel = Mock(active=True)
        self.assertTrue(hover.dismiss_for_menu(panel, None))
        panel.hide.assert_called_once()
        self.assertIsNone(hover.candidate)
        self.assertIsNone(hover._pointer_held)
        self.assertFalse(icon.details_visible)
        icon.menu_open = False
        self.assertFalse(hover.dismiss_for_menu(None, None))

    def test_shell_hover_events_disambiguate_shared_overflow_rectangles(self):
        icon = HoverIcon("hover-events-test", Image.new("RGBA", (16, 16)))
        icon._version4 = True
        icon._on_notify(0, (37 << 16) | 0x0406)
        self.assertTrue(icon.hover_open)
        popup = Mock()
        hover = HoverDetails({}, lambda _: "Grok details", threading.Event())
        hover.update(popup, "grok", (10, 10, 34, 34), 10, dwell=0)
        popup.show.assert_called_once_with("Grok details", (10, 10, 34, 34))
        icon._on_notify(0, (37 << 16) | 0x0407)
        self.assertFalse(icon.hover_open)

    def test_correct_native_id_is_sent_when_registering_and_querying(self):
        icon = HoverIcon("hover-id-test", Image.new("RGBA", (16, 16)))
        icon._hwnd = 123
        with patch("hover_details.win32.Shell_NotifyIcon", return_value=True) as send:
            self.assertTrue(icon._message(4, 0, uVersion=4))
        args = send.call_args.args
        self.assertEqual(args[1].uID, icon.icon_id)
        self.assertEqual(args[1].uVersion, 4)
        icon._hwnd = None

    def test_icon_the_shell_dropped_is_added_again(self):
        icon = HoverIcon("hover-reregister-test", Image.new("RGBA", (16, 16)))
        icon._hwnd = 123
        with patch.object(HoverIcon, "visible", True), patch.object(icon, "_show") as show, \
                patch.object(icon, "_message", return_value=True):
            self.assertFalse(icon.ensure_registered())   # NIM_MODIFY succeeds: still in the tray
            show.assert_not_called()
        with patch.object(HoverIcon, "visible", True), patch.object(icon, "_show") as show, \
                patch.object(icon, "_message", return_value=False):
            self.assertTrue(icon.ensure_registered())
            show.assert_called_once()
        icon._hwnd = None
        tray = QuotaTray.__new__(QuotaTray)
        tray.slots = [Mock(ensure_registered=Mock(return_value=False)), Mock(ensure_registered=Mock(return_value=True))]
        with self.assertLogs(tray_app.log, "WARNING"):
            tray.ensure_icons_registered()
        for slot in tray.slots:
            slot.ensure_registered.assert_called_once()

    def test_only_newer_readings_replace_the_one_shown(self):
        now = time.time()
        tray = QuotaTray.__new__(QuotaTray)
        shown = QuotaSnapshot("claude", "Claude Code", 300, 30, 70, int(now + 3600), now, False, None)
        tray.snapshots = {"claude": shown}
        older = QuotaSnapshot("claude", "Claude Code", 300, 20, 80, int(now + 3600), now - 60, False, None)
        self.assertFalse(tray.accept_snapshot("claude", older, "status line"))      # an idle session's old figure
        self.assertIs(tray.snapshots["claude"], shown)
        newer = QuotaSnapshot("claude", "Claude Code", 300, 35, 65, int(now + 3600), now + 5, False, None)
        self.assertTrue(tray.accept_snapshot("claude", newer, "refresh"))
        same_time = QuotaSnapshot("claude", "Claude Code", 300, 35, 65, int(now + 3600), now + 5, True, "读取超时")
        self.assertTrue(tray.accept_snapshot("claude", same_time, "refresh"))       # a stale carry-forward of it
        failed = QuotaSnapshot("gemini", "Gemini", None, None, None, None, None, False, "读取 /usage 失败")
        tray.snapshots["gemini"] = QuotaSnapshot("gemini", "Gemini", 300, 10, 90, int(now + 3600), now, False, None)
        self.assertFalse(tray.accept_snapshot("gemini", failed, "refresh"))         # a failed read keeps the figures...
        after = tray.snapshots["gemini"]
        self.assertEqual((after.remaining_percent, after.stale, after.error), (90, True, "读取 /usage 失败"))   # ...and its error shows
        self.assertTrue(tray.accept_snapshot("grok", older, "refresh"))             # nothing shown yet
        with patch("tray_app.collect", return_value={"claude": older}):
            tray.scheduler = Mock(running={"claude"}, completed=Mock())
            tray.scheduler.providers = ["claude"]
            tray.history, tray.icons, tray.scheduler.duration = None, {}, {}
            tray.announce_resets = Mock()
            tray.update_ui = Mock()
            tray.refresh_providers(["claude"])
        self.assertIs(tray.snapshots["claude"], same_time)                        # the refresh thread cannot go back either

    def test_build_stamp_reads_the_builds_json_with_its_bom_or_says_source(self):
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        self.assertEqual(tray_app.build_stamp(root), "源码运行")
        (root / "build_info.json").write_bytes("﻿".encode("utf-8") + b'{"date":"2026-11-07 14:12","commit":"8f73038"}')
        self.assertEqual(tray_app.build_stamp(root), "2026-11-07 14:12 · 8f73038")

    def test_leftover_unpack_folders_are_removed_except_ones_in_use_or_new(self):
        import os
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        old, mine, young, other = (root / name for name in ("_MEI111", "_MEI222", "_MEI333", "work"))
        for folder in (old, mine, young, other):
            folder.mkdir()
            (folder / "python312.dll").write_bytes(b"x" * 10)
        stale = time.time() - 2 * tray_app.LEFTOVER_MIN_AGE
        for folder in (old, mine, other):
            os.utime(folder, (stale, stale))
        with (mine / "python312.dll").open("rb"):                            # a running copy holds its files open
            removed = tray_app.clean_runtime_leftovers(root, keep=young, now=time.time())
        self.assertEqual(removed, 1)
        self.assertEqual(sorted(path.name for path in root.iterdir()), ["_MEI222", "_MEI333", "work"])
        self.assertEqual(tray_app.clean_runtime_leftovers(root, keep=None, now=time.time()), 1)   # mine, once released
        self.assertTrue(young.exists())

    def test_orphaned_receiver_temporaries_are_removed_once_old(self):
        import os
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        names = ("claude-status.json.123.tmp", "claude-status.json.456.tmp", "claude-status.json",
                 "state.json.quota-tray.tmp", "notes.json.abc.tmp")
        for name in names:
            (root / name).write_text("{}", encoding="utf-8")
        old = time.time() - 2 * tray_app.TEMPORARY_MIN_AGE
        for name in names[1:]:
            os.utime(root / name, (old, old))
        self.assertEqual(tray_app.clean_stale_temporaries(root, now=time.time()), 1)
        # A fresh one may still be in the middle of its rename; other files are never touched.
        self.assertEqual(sorted(path.name for path in root.iterdir()),
                         ["claude-status.json", "claude-status.json.123.tmp", "notes.json.abc.tmp", "state.json.quota-tray.tmp"])

    def test_a_picture_the_shell_refused_is_sent_again(self):
        icon = HoverIcon("hover-resend-test", Image.new("RGBA", (16, 16)))
        icon._hwnd = 123
        with patch.object(icon, "_message", return_value=False), patch.object(icon, "_assert_icon_handle"), \
                self.assertLogs("hover_details", "INFO"):
            icon._update_icon()                        # Explorer busy: NIM_MODIFY fails
        self.assertTrue(icon.icon_failed)
        with patch.object(HoverIcon, "visible", True), patch.object(icon, "_message", return_value=True) as send, \
                patch.object(icon, "_assert_icon_handle"):
            self.assertTrue(icon.resend_icon())
        self.assertFalse(icon.icon_failed)
        import hover_details
        self.assertEqual(send.call_args.args[0], hover_details.win32.NIM_MODIFY)
        icon._hwnd = None
        # The tray assigns the same picture again while the last one was refused...
        tray = QuotaTray.__new__(QuotaTray)
        tray.ui_lock = threading.RLock()
        same = Image.new("RGBA", (16, 16))
        tray.snapshots, tray.performance = {"codex": None}, {"providers": {"codex": {}}}
        tray.tooltip = lambda provider: "Codex"
        tray.reset_level = lambda: "low"
        assigned = []
        slot_type = type("Slot", (), {"icon": property(lambda s: same, lambda s, value: assigned.append(value))})
        live = slot_type()
        live.icon_failed, live.title, live.details_visible = True, "", False
        tray.icons = {"codex": live}
        with patch("tray_slots.make_display_icon", return_value=same):
            tray.update_icon("codex", "C")
            live.icon_failed = False
            tray.update_icon("codex", "C")             # ...but not when the Shell took it
        self.assertEqual(assigned, [same])
        # ...and every slot's picture is sent again on the 30 s check, except one under the pointer.
        tray.slots = [Mock(ensure_registered=Mock(return_value=False), details_visible=False),
                      Mock(ensure_registered=Mock(return_value=False), details_visible=True)]
        tray.ensure_icons_registered()
        tray.slots[0].resend_icon.assert_called_once()
        tray.slots[1].resend_icon.assert_not_called()

    def test_unchanged_pixels_do_not_rebuild_native_icons(self):
        tray = QuotaTray.__new__(QuotaTray)
        image = Image.new("RGBA", (64, 64), "green")
        icon = Mock()
        icon.details_visible = icon.icon_failed = False
        icon.icon = image
        tray.icons = {"codex": icon}
        tray.snapshots = {"codex": None}
        tray.performance = {"providers": {"codex": {}}}
        tray.tooltip = Mock(return_value="details")
        with patch("tray_slots.make_display_icon", return_value=image.copy()):
            tray.update_icon("codex", "C")
        self.assertIs(icon.icon, image)
        with patch("tray_slots.make_display_icon", return_value=Image.new("RGBA", (64, 64), "red")):
            tray.update_icon("codex", "C")
        self.assertNotEqual(icon.icon, image)

    def test_panel_stays_after_switching_to_another_icon(self):
        icons = {"codex": SimpleNamespace(_version4=True, hover_open=False), "grok": SimpleNamespace(_version4=True, hover_open=True)}
        agents = Mock()
        hover = HoverDetails(icons, lambda _: "", threading.Event(), agents)
        hover.candidate = "codex"
        panel = Mock(provider="codex", closing_at=None)
        panel.scene = SimpleNamespace(dragging=False, press=False)
        panel.contains.return_value = False
        panel.frame.return_value = []
        rect = (10, 10, 34, 66)
        hover.drive_panel(panel, wintypes.POINT(20, 30), "grok", rect, False, False, 1.0)
        icons["grok"].hover_open = False      # Shell POPUPCLOSE a few seconds later
        with patch("hover_details.icon_rect", side_effect=lambda icon: rect if icon is icons["grok"] else None):
            self.assertEqual(("grok", rect), hover.target_at(wintypes.POINT(20, 30)))

    def test_sliding_to_another_icon_while_the_panel_is_open_needs_no_shell_popup(self):
        icons = {"codex": SimpleNamespace(_version4=True, hover_open=True, icon_id=0),
                 "grok": SimpleNamespace(_version4=True, hover_open=False, icon_id=1)}
        hover = HoverDetails(icons, lambda _: "", threading.Event())
        hover.candidate = "codex"
        rects = {0: (10, 10, 34, 66), 1: (34, 10, 58, 66)}
        with patch("hover_details.icon_rect", side_effect=lambda icon: rects[icon.icon_id]), \
                patch("hover_details.tray_visibility", return_value={}):
            self.assertEqual(hover.target_at(wintypes.POINT(40, 30)), (None, None))    # nothing open: wait for the Shell
            hover.engaged = True
            self.assertEqual(hover.target_at(wintypes.POINT(40, 30)), ("grok", rects[1]))
        hover._taskbar = (float("-inf"), {})
        with patch("hover_details.icon_rect", side_effect=lambda icon: rects[icon.icon_id]), \
                patch("hover_details.tray_visibility", return_value={0: True, 1: False}):
            # In the overflow an icon's rectangle can be the ^ button's: never by rectangle alone.
            self.assertEqual(hover.target_at(wintypes.POINT(40, 30)), (None, None))

    def test_icon_on_the_taskbar_opens_after_a_short_dwell_without_the_shell_delay(self):
        icon = SimpleNamespace(_version4=True, hover_open=False, icon_id=0)
        hover = HoverDetails({"codex": icon}, lambda _: "", threading.Event())
        rect = (10, 10, 34, 66)
        with patch("hover_details.icon_rect", return_value=rect), \
                patch("hover_details.tray_visibility", return_value={0: True}):
            self.assertEqual(hover.target_at(wintypes.POINT(20, 30)), ("codex", rect))
        self.assertEqual(hover.dwell("codex"), hover.FAST_DWELL)
        icon.hover_open = True
        self.assertEqual(hover.dwell("codex"), 0.0)

    def test_still_pointer_sees_the_shell_popup_at_once(self):
        icon = SimpleNamespace(_version4=True, hover_open=False, icon_id=0)
        hover = HoverDetails({"codex": icon}, lambda _: "", threading.Event())
        rect = (10, 10, 34, 66)

        def cursor(point):
            point._obj.x, point._obj.y = 20, 30
            return True
        with patch("hover_details.user.GetCursorPos", side_effect=cursor), \
                patch("hover_details.user.GetAsyncKeyState", return_value=0), \
                patch("hover_details.notification_area_at", return_value=True), \
                patch("hover_details.icon_rect", return_value=rect), \
                patch("hover_details.tray_visibility", return_value={}):
            self.assertIsNone(hover.pointer()[1])
            icon.hover_open = True                       # POPUPOPEN, the pointer has not moved
            self.assertEqual(hover.pointer()[1], "codex")
        self.assertTrue(hover.on_tray)

    def test_shell_popup_close_during_refresh_does_not_close_our_hover(self):
        icon = SimpleNamespace(_version4=True, hover_open=False)
        hover = HoverDetails({"codex": icon}, lambda _: "live", threading.Event())
        rect = (10, 10, 34, 66)
        with patch("hover_details.icon_rect", return_value=rect):
            self.assertEqual(hover.target_at(wintypes.POINT(20, 30)), (None, None))
            hover.candidate = "codex"
            self.assertEqual(hover.target_at(wintypes.POINT(20, 30)), ("codex", rect))
            self.assertEqual(hover.target_at(wintypes.POINT(40, 30)), (None, None))

    def test_an_icon_keeps_updating_while_its_panel_is_open(self):
        tray = QuotaTray.__new__(QuotaTray)
        ring = Image.new("RGBA", (64, 64), "green")
        icon = SimpleNamespace(icon=ring, title="最近TPS 暂无完整计数", details_visible=True, icon_failed=False)
        tray.icons, tray.snapshots = {"codex": icon}, {"codex": None}
        tray.performance = {"providers": {"codex": {"active_sessions": 1, "display_tps": 200.0}}}
        tray.tooltip = Mock(return_value="最近TPS 200.0")
        tps = Image.new("RGBA", (64, 64), "red")
        with patch("tray_slots.make_display_icon", return_value=tps):
            tray.update_icon("codex", "C")                 # generation started while the panel was open
        self.assertIs(icon.icon, tps)
        self.assertEqual(icon.title, "最近TPS 200.0")

    def test_steady_popup_does_not_repeat_showwindow_or_change_tracking_position(self):
        popup = TrackingTooltip.__new__(TrackingTooltip)
        popup.hwnd, popup.visible, popup.text = 123, True, "same text"
        popup.send = Mock()
        def window_rect(_hwnd, pointer):
            pointer._obj.left, pointer._obj.top = 20, 50
            pointer._obj.right, pointer._obj.bottom = 220, 150
            return True
        def monitor_info(_monitor, pointer):
            pointer._obj.rcWork = wintypes.RECT(0, 0, 1000, 1000)
            return True
        with patch("hover_details.user.GetWindowRect", side_effect=window_rect), \
             patch("hover_details.user.GetMonitorInfoW", side_effect=monitor_info), \
             patch("hover_details.user.MonitorFromRect", return_value=1), \
             patch("hover_details.is_window_covered", return_value=False), \
             patch("hover_details.user.IsWindowVisible", return_value=True), \
             patch("hover_details.user.SetWindowPos") as move:
            for _ in range(20):
                popup.show("same text", (200, 158, 220, 182))
        popup.send.assert_not_called()
        move.assert_not_called()

    def test_coverage_uses_zorder_even_for_static_windows_ignored_by_hit_testing(self):
        def fullscreen_rect(_hwnd, pointer):
            pointer._obj.left, pointer._obj.top = 0, 0
            pointer._obj.right, pointer._obj.bottom = 1920, 1080
            return True
        with patch("hover_details.user.GetWindow", side_effect=[456, 0]), \
             patch("hover_details.user.IsWindowVisible", return_value=True), \
             patch("hover_details.user.GetWindowLongW", return_value=0), \
             patch("hover_details.user.GetWindowRect", side_effect=fullscreen_rect):
            self.assertTrue(is_window_covered(123, wintypes.RECT(1120, 800, 1640, 1024)))
        with patch("hover_details.user.GetWindow", side_effect=[456, 0]), \
             patch("hover_details.user.IsWindowVisible", return_value=True), \
             patch("hover_details.user.GetWindowLongW", return_value=0x20):
            self.assertFalse(is_window_covered(123, wintypes.RECT(1120, 800, 1640, 1024)))
        # A neighbouring tray card (LumaCenter's) stays visible while it fades
        # out; once it is see-through it must not keep this panel on top.
        with patch("hover_details.user.GetWindow", side_effect=[456, 0]), \
             patch("hover_details.user.IsWindowVisible", return_value=True), \
             patch("hover_details.user.GetWindowLongW", return_value=0x80000), \
             patch("hover_details.user.GetLayeredWindowAttributes", return_value=True) as layered, \
             patch("hover_details.dwm") as compositor:
            def faded(_window, _color, alpha, flags):
                alpha._obj.value, flags._obj.value = 8, 2
                return True
            layered.side_effect = faded
            compositor.DwmGetWindowAttribute.return_value = 0
            self.assertFalse(is_window_covered(123, wintypes.RECT(1120, 800, 1640, 1024)))

    def test_hover_details_include_data_beyond_shell_127_character_limit(self):
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"codex": QuotaSnapshot("codex", "Codex", 10080,
            13, 87, 1800000000, 1792132045, False, None)}
        tray.performance = {"providers": {"codex": {"label": "GPT / Codex",
            "active_sessions": 2, "generation_tps": 58.5, "output_tps_60": 12.0,
            "output_tokens_60": 720, "last_sample_at": 1792132045,
            "basis": ["客户端流式统计：真实输出计数，包含思考和工具输出"]}}}
        text = tray.hover_text("codex")
        for expected in ("58.5 tok/s", "720 输出tokens", "活动会话：2", "剩余 87%",
                         "来源：", "重置时间：", "距离重置：", "更新时间："):
            self.assertIn(expected, text)
        self.assertGreater(len(text), 127)
        self.assertNotIn("首字延迟", text)
        tray.performance["providers"]["codex"]["first_output_seconds"] = 1.12
        self.assertIn("首字延迟：1.1 秒", tray.hover_text("codex"))


class FeatureIntegrationTests(unittest.TestCase):
    def tray(self):
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"codex": QuotaSnapshot("codex", "Codex", 300, 13, 87, 1800000000, 1792132045,
            False, None, 10080, 71, 29, 1800400000)}
        tray.performance = {"providers": {"codex": {"label": "GPT / Codex", "active_sessions": 1,
            "generation_tps": 58.5, "display_tps": 58.5, "output_tps_60": 12.0, "output_tokens_60": 720,
            "last_sample_at": 1792132045, "basis": ["客户端流式统计"]}}}
        return tray

    def test_weekly_countdown_uses_days(self):
        with patch("tray_app.time.time", return_value=0):
            self.assertEqual(reset_countdown(5 * 86400 + 3 * 3600 + 60), "5 天 3 小时")
            self.assertEqual(reset_countdown(2 * 3600 + 300), "2 小时 5 分")

    def test_startup_command_never_relies_on_file_association(self):
        with patch.object(tray_app.sys, "frozen", False, create=True):
            self.assertIn("-X utf8", startup_command())

    def test_finished_generation_wakes_refresh_worker(self):
        tray = self.tray()
        tray.scheduler = RefreshScheduler(["codex"], 0)
        tray.scheduler.take_due(0)
        tray.scheduler.completed("codex", tray.snapshots["codex"], 400)
        tray.wake = threading.Event()
        tray.last_samples = {"codex": 100.0}
        data = tray.performance["providers"]["codex"]
        data["last_sample_at"] = 200.0
        tray.feed_scheduler(tray.performance, 500)
        self.assertTrue(tray.wake.is_set())
        self.assertLessEqual(tray.scheduler.due["codex"], 510)

class IconArtTests(unittest.TestCase):
    def test_every_state_renders_a_64px_rgba_icon(self):
        from icon_art import live_icon, quota_icon
        images = [quota_icon(value, letter, stale) for letter in "CGM"
                  for value in (None, 0, 12, 42, 87, 100) for stale in (False, True)]
        images += [live_icon(value, letter) for letter in "CGM" for value in (0, 7, 58, 143, 2500, 99999)]
        for image in images:
            self.assertEqual((image.mode, image.size), ("RGBA", (64, 64)))
            self.assertIsNotNone(image.getbbox())

    def test_ring_length_and_colour_follow_remaining_quota(self):
        from icon_art import AMBER, CLAY, accent, quota_icon, ring_color
        self.assertEqual(ring_color(87, "C"), accent("C"))
        self.assertEqual(ring_color(42, "C"), AMBER)
        self.assertEqual(ring_color(12, "C"), CLAY)
        self.assertNotEqual(quota_icon(87, "C").tobytes(), quota_icon(42, "C").tobytes())
        # Stale data adds a badge without changing the quota reading.
        self.assertNotEqual(quota_icon(87, "C").tobytes(), quota_icon(87, "C", stale=True).tobytes())

    def test_large_tps_values_stay_short(self):
        from icon_art import tps_text
        self.assertEqual([tps_text(v) for v in (7.4, 143, 2500, 99999)], ["7", "143", "2k", "9k+"])


class SteadyStateCostTests(unittest.TestCase):
    def test_unchanged_icons_are_not_redrawn_every_second(self):
        snapshot = QuotaSnapshot(provider="codex", label="Codex", window_minutes=300, used_percent=40, remaining_percent=60,
                                 resets_at=None, updated_at=time.time(), stale=False, error=None)
        idle = {"active_sessions": 0, "display_tps": None}
        first = tray_app.make_display_icon(snapshot, "C", idle)
        self.assertIs(first, tray_app.make_display_icon(snapshot, "C", idle))
        live = {"active_sessions": 1, "display_tps": 85.04}
        self.assertIs(tray_app.make_display_icon(snapshot, "C", live), tray_app.make_display_icon(snapshot, "C", dict(live, display_tps=85.01)))

    def test_mimo_ledger_only_sees_new_observations(self):
        from collections import deque
        events = deque(SimpleNamespace(identity=str(i), provider="other") for i in range(5))
        monitor = SimpleNamespace(events=events, added_total=5)
        seen = []
        ledger = SimpleNamespace(ingest=lambda items: seen.append([e.identity for e in items]) or 0, save=lambda: None)
        tracker = SimpleNamespace(ledger=ledger, view=lambda now=None: None)
        app = SimpleNamespace(tps_monitor=monitor, mimo_ingested=0, mimo_view_at=time.time(),
                              snapshots={"mimo": SimpleNamespace(remaining_percent=None)})
        with patch("local_sync.mimo_tracker", return_value=tracker):
            QuotaTray.update_mimo_locally(app, time.time())
            events.append(SimpleNamespace(identity="5", provider="mimo"))
            monitor.added_total = 6
            QuotaTray.update_mimo_locally(app, time.time())
            QuotaTray.update_mimo_locally(app, time.time())
        self.assertEqual([[str(i) for i in range(5)], ["5"]], seen)


if __name__ == "__main__":
    unittest.main()


class TrayOrderTests(unittest.TestCase):
    @staticmethod
    def snap(provider, remaining, reset, second=None, second_reset=None):
        from quota_sources import QuotaSnapshot
        return QuotaSnapshot(provider, provider, 300, None if remaining is None else 100 - remaining, remaining, reset,
                             1.0, False, None, 10080 if second is not None else None,
                             None if second is None else 100 - second, second, second_reset)

    def test_fixed_order_ignores_quota_and_exhaustion(self):
        import providers
        self.assertEqual(providers.tray_positions(["codex", "grok", "gemini", "claude", "mimo"]),
                         ["claude", "codex", "gemini", "grok", "mimo"])
        self.assertEqual(providers.tray_positions(["mimo", "gemini", "codex"]), ["codex", "gemini", "mimo"])
        tray = QuotaTray.__new__(QuotaTray)
        snapshots = {
            "codex": self.snap("codex", 80, 5000, second=40, second_reset=9000),
            "grok": self.snap("grok", 0, 1000),                                     # used up
            "gemini": self.snap("gemini", 50, 3000),
            "claude": self.snap("claude", 0, 100),                                  # used up
            "mimo": self.snap("mimo", 60, 99999, second=5, second_reset=2000),
        }
        tray.snapshots = snapshots
        with patch.object(tray_app, "PROVIDERS", {key: key[0].upper() for key in snapshots}):
            self.assertEqual(tray.wanted_order(), ["claude", "codex", "gemini", "grok", "mimo"])
            tray.snapshots = {**snapshots, "claude": self.snap("claude", 90, 50), "grok": self.snap("grok", 90, 10)}
            self.assertEqual(tray.wanted_order(), ["claude", "codex", "gemini", "grok", "mimo"])

    def test_icons_hidden_in_the_overflow_take_the_last_providers(self):
        tray = QuotaTray.__new__(QuotaTray)

        class FakeIcon:
            details_visible = hover_open = False
            def __init__(self, uid, left, top=1024):
                self.icon_id, self.left, self.top, self.menu = uid, left, top, None
        # As measured: slot 0 sits in the overflow (its rectangle is the ^ button,
        # left of the others); slot 4 is on the taskbar but past three other
        # programs' icons. Windows' record says which one is hidden.
        slots = [FakeIcon(0, 1593), FakeIcon(1, 1617), FakeIcon(2, 1641), FakeIcon(3, 1665), FakeIcon(4, 1761)]
        tray.slots = slots
        tray.icons = dict(zip(["claude", "codex", "gemini", "grok", "mimo"], slots))
        tray.order_checked_at = 0.0
        tray.build_menu = lambda provider: provider
        tray.update_icon = Mock()
        rect = lambda icon: (icon.left, icon.top, icon.left + 24, icon.top + 56)
        visibility = {0: False, 1: True, 2: True, 3: True, 4: True}
        with patch.object(tray_app, "PROVIDERS", dict.fromkeys(tray.icons, "?")), \
                patch.object(tray_app.hover_details, "icon_rect", rect), \
                patch.object(tray_app.hover_details, "tray_visibility", return_value=visibility):
            self.assertEqual([s.icon_id for s in tray.slots_by_position()], [1, 2, 3, 4, 0])
            self.assertTrue(tray.maybe_reorder(1000.0))
            # Claude, Codex, Gemini and X stay on the taskbar in order; MiMo takes the hidden icon.
            self.assertEqual({p: i.icon_id for p, i in tray.icons.items()},
                             {"claude": 1, "codex": 2, "gemini": 3, "grok": 4, "mimo": 0})
            self.assertEqual(tray.hidden_slots, 1)
        # Without Windows' record: two of ours on the same spot are both in the overflow,
        # and an overflow rectangle above the taskbar does not turn the row vertical.
        slots[0].left, slots[0].top = 1621, 908
        slots[2].left, slots[2].top = 1621, 908
        with patch.object(tray_app.hover_details, "icon_rect", rect), \
                patch.object(tray_app.hover_details, "tray_visibility", return_value={}):
            self.assertEqual([s.icon_id for s in tray.slots_by_position()], [1, 3, 4, 0, 2])

    def test_each_tray_slot_registers_under_its_own_id(self):
        icon = HoverIcon("own-id-test", Image.new("RGBA", (16, 16)))
        icon._hwnd, icon.icon_id = 123, 3
        with patch("hover_details.win32.Shell_NotifyIcon", return_value=True) as send:
            icon._message(4, 0, uVersion=4)
        self.assertEqual(send.call_args.args[1].uID, 3)
        self.assertEqual(HoverIcon.icon_id, 0)                     # the class default is untouched
        icon._hwnd = None
        self.assertEqual(tray_app.hover_details.tray_visibility(), {})   # a source run reads no record

    def test_reorder_assigns_providers_to_icons_by_screen_position(self):
        tray = QuotaTray.__new__(QuotaTray)

        class FakeIcon:
            details_visible = hover_open = False
            def __init__(self, name, left):
                self.name, self.left, self.menu = name, left, None
        # Explorer shows the second-created icon on the left.
        slots = [FakeIcon("slot0", 200), FakeIcon("slot1", 100), FakeIcon("slot2", None)]
        tray.slots = slots
        tray.icons = {"codex": slots[0], "grok": slots[1], "gemini": slots[2]}
        tray.order_checked_at = 0.0
        tray.build_menu = lambda provider: f"menu-{provider}"
        tray.update_icon = Mock()
        tray.snapshots = {"codex": self.snap("codex", 50, 900), "grok": self.snap("grok", 0, 100),
                          "gemini": self.snap("gemini", 50, 300)}
        rect = lambda icon: None if icon.left is None else (icon.left, 0, icon.left + 24, 24)
        with patch.object(tray_app, "PROVIDERS", {"codex": "C", "grok": "G", "gemini": "M"}), \
                patch.object(tray_app.hover_details, "icon_rect", side_effect=rect) as lookup:
            self.assertTrue(tray.maybe_reorder(1000.0))
            # Left to right on screen: slot1, slot0, then the unplaced slot2.
            self.assertEqual({p: i.name for p, i in tray.icons.items()}, {"codex": "slot1", "gemini": "slot0", "grok": "slot2"})
            self.assertEqual(slots[1].menu, "menu-codex")
            self.assertEqual(tray.update_icon.call_count, 3)
            self.assertFalse(tray.maybe_reorder(2000.0))          # already right: nothing changes
            tray.snapshots["codex"] = self.snap("codex", 0, 50)   # used up: position stays
            self.assertFalse(tray.maybe_reorder(3000.0))
            self.assertEqual(tray.icons["codex"].name, "slot1")
            slots[0].left, slots[1].left = 100, 200               # user dragged the icons
            calls = lookup.call_count
            self.assertFalse(tray.maybe_reorder(3001.0))          # even a no-op check sets the interval
            self.assertEqual(lookup.call_count, calls)
            self.assertLessEqual(tray_app.REORDER_MIN_SECONDS, 5)   # a drag is undone within seconds
            slots[0].hover_open = True
            self.assertFalse(tray.maybe_reorder(4000.0))          # pointer is on an icon
            slots[0].hover_open = False
            slots[0].menu_open = True
            self.assertFalse(tray.maybe_reorder(4000.0))
            slots[0].menu_open = False
            self.assertTrue(tray.maybe_reorder(4000.0))
            self.assertEqual(tray.icons["codex"].name, "slot0")
            self.assertEqual(tray.update_icon.call_count, 5)      # the overflow slot didn't move


class WindowsPanelTests(PanelFixture, unittest.TestCase):
    def test_settings_event_hides_panel_before_opening_window(self):
        native = Mock(provider="codex", closing_at=None)
        native.scene.dragging = native.scene.press = None
        native.contains.return_value = True
        native.frame.return_value = [("settings",)]
        agents = Mock()
        hover = HoverDetails({}, Mock(), threading.Event(), agents=agents)
        hover.drive_panel(native, wintypes.POINT(5, 5), None, None, False, False, 10)
        native.hide.assert_called_once()
        agents.open_settings.assert_called_once()

    def test_claude_without_subscription_keeps_the_tooltip(self):
        free = tray_app.placeholder("claude")
        free.error, free.remaining_percent = "未找到订阅额度（当前 Claude 账号无订阅）", None
        self.assertFalse(tray_app.has_panel("claude", free))
        self.assertTrue(tray_app.has_panel("grok", free))
        self.assertTrue(tray_app.has_panel("claude", tray_app.placeholder("claude")))
        self.tray.snapshots["claude"] = free
        self.assertIsNone(self.tray.panel("claude"))

    def test_merge_and_split_through_clusters(self):
        model = self.tray.panel("codex")
        solo = next(b.key for b in model.bubbles if b.key == "c3")
        merged = self.tray.merge(solo, "g1")
        self.assertTrue(merged.startswith("group:"))
        self.assertIsNone(self.tray.merge("missing", "g1"))
        model = self.tray.panel("codex")
        self.assertIn(merged, [b.key for b in model.bubbles])
        self.assertEqual(sorted(self.tray.split(merged)), ["c3", "g1"])
        self.assertIsNone(self.tray.split("c3"))

    def test_open_panel_hands_drops_to_the_tray_and_closes_after_grace(self):
        panel = Mock()
        panel.provider = "codex"
        panel.closing_at = None
        panel.scene.dragging = None
        panel.contains.return_value = True
        panel.frame.return_value = [("merge", "a", "b")]
        agents = Mock()
        agents.merge.return_value = "group:ab"
        hover = HoverDetails({}, Mock(), threading.Event(), agents=agents)
        point = wintypes.POINT(5, 5)
        hover.drive_panel(panel, point, None, None, False, False, 10.0)
        agents.merge.assert_called_once_with("a", "b")
        panel.scene.absorb.assert_called_once_with("a", "b", "group:ab", 10.0)
        panel.frame.return_value = []
        panel.contains.return_value = False
        hover.drive_panel(panel, point, None, None, False, False, 10.2)
        panel.close.assert_not_called()
        hover.drive_panel(panel, point, None, None, False, False, 10.0 + hover.PANEL_GRACE + 0.1)
        panel.close.assert_called_once()

    def _open_panel(self):
        panel = Mock(provider="codex", closing_at=None)
        panel.scene.dragging = None
        panel.scene.press = None
        panel.contains.return_value = False
        panel.frame.return_value = []
        hover = HoverDetails({}, Mock(), threading.Event(), agents=Mock())
        hover.panel_seen = hover.panel_built = 10.0
        return panel, hover

    def test_another_tray_icon_hands_over_after_the_short_tray_grace(self):
        # Pointer on LumaCenter's icon: our card must make way quickly instead
        # of staying for the travel grace and stacking on LumaCenter's card.
        panel, hover = self._open_panel()
        point = wintypes.POINT(1725, 1052)
        with patch("hover_details.notification_area_at", return_value=True):
            hover.drive_panel(panel, point, None, None, False, False, 10.0 + hover.TRAY_GRACE - 0.05)
            panel.close.assert_not_called()
            hover.drive_panel(panel, point, None, None, False, False, 10.0 + hover.TRAY_GRACE + 0.02)
        panel.close.assert_called_once()

    def test_travelling_off_the_tray_keeps_the_panel_grace(self):
        panel, hover = self._open_panel()
        point = wintypes.POINT(1500, 1000)
        with patch("hover_details.notification_area_at", return_value=False):
            hover.drive_panel(panel, point, None, None, False, False, 10.0 + hover.TRAY_GRACE + 0.1)
            panel.close.assert_not_called()
            hover.drive_panel(panel, point, None, None, False, False, 10.0 + hover.PANEL_GRACE + 0.05)
        panel.close.assert_called_once()

    def test_overflow_window_rect_shared_by_every_icon_is_not_a_hit(self):
        # Measured: with the overflow window open the Shell returned
        # (1481, 852, 1681, 1040) for every icon, taskbar ones included.
        icons = {key: Mock(suppress_hover=False, _version4=False) for key in ("codex", "grok")}
        hover = HoverDetails(icons, Mock(), threading.Event())
        overflow = (1481, 852, 1681, 1040)
        with patch("hover_details.icon_rect", return_value=overflow):
            self.assertEqual(hover.target_at(wintypes.POINT(1546, 871)), (None, None))
        slots = {id(icons["codex"]): (1617, 1024, 1641, 1080), id(icons["grok"]): (1665, 1024, 1689, 1080)}
        with patch("hover_details.icon_rect", side_effect=lambda icon: slots[id(icon)]):
            self.assertEqual(hover.target_at(wintypes.POINT(1629, 1052)), ("codex", (1617, 1024, 1641, 1080)))

    def test_only_a_single_slot_counts_as_an_icon_rect(self):
        import hover_details
        with patch("hover_details.monitor_scale", return_value=1.0):
            self.assertTrue(hover_details.plausible_icon_rect((1617, 1024, 1641, 1080)))   # taskbar slot
            self.assertTrue(hover_details.plausible_icon_rect((0, 500, 40, 524)))          # vertical taskbar
            self.assertFalse(hover_details.plausible_icon_rect((1481, 852, 1681, 1040)))  # overflow window

    def test_waits_for_a_neighbours_card_before_opening(self):
        import hover_details
        luma = 0x5150
        def enum(callback, _):
            callback(luma, 0)
            return True
        def pid(window, out):
            out._obj.value = 1
            return 1
        def rect(window, out):
            r = out._obj
            r.left, r.top, r.right, r.bottom = 1365, 573, 1785, 1010
            return True
        with patch("hover_details.work_area", return_value=(1, (0, 0, 1920, 1024))), \
             patch("hover_details.monitor_scale", return_value=1.0), \
             patch("hover_details.user.EnumWindows", side_effect=enum), \
             patch("hover_details.user.GetWindowLongW", return_value=0x80088), \
             patch("hover_details.user.IsWindowVisible", return_value=True), \
             patch("hover_details.user.GetWindowThreadProcessId", side_effect=pid), \
             patch("hover_details.user.GetClassNameW", return_value=1), \
             patch("hover_details.user.GetWindowRect", side_effect=rect), \
             patch("hover_details._see_through", return_value=False) as faded:
            self.assertTrue(hover_details.neighbour_card_over((1689, 1024, 1713, 1080)))
            faded.return_value = True       # LumaCenter's card has faded out
            self.assertFalse(hover_details.neighbour_card_over((1689, 1024, 1713, 1080)))


class HoverRecoveryTests(unittest.TestCase):
    def run_hover(self, factory, seconds=3.0):
        clock = [0.0]

        class Stop:
            def wait(self, _delay):
                clock[0] += 0.1
                return clock[0] > seconds

            def is_set(self):
                return clock[0] > seconds

        def sleep(_delay):
            clock[0] += 0.1

        icon = SimpleNamespace(_version4=True, hover_open=True, suppress_hover=False)
        agents = SimpleNamespace(panel=Mock(return_value=object()), dismiss_hover=threading.Event())
        hover = HoverDetails({'codex': icon}, lambda _: 'temporary tooltip', Stop(), agents)
        hover.feed.inline = True                # models built on this thread, on the fake clock
        tooltip = Mock()
        with patch('hover_details.enable_thread_dpi_awareness'), \
                patch('hover_details.AgentPanelWindow', side_effect=factory) as create, \
                patch('hover_details.TrackingTooltip', return_value=tooltip) as tips, \
                patch('hover_details.notification_area_at', return_value=True), \
                patch.object(hover, 'target_at', return_value=('codex', (0, 0, 24, 24))), \
                patch('hover_details.user.GetCursorPos', return_value=True), \
                patch('hover_details.user.GetAsyncKeyState', return_value=0), \
                patch('hover_details.time.monotonic', side_effect=lambda: clock[0]), \
                patch('hover_details.time.sleep', side_effect=sleep), \
                self.assertLogs('hover_details', level='ERROR'):
            hover.run()
        return create, tips, tooltip

    @staticmethod
    def panel(error=None):
        panel = Mock(active=False, provider=None, closing_at=None)
        panel.scene = SimpleNamespace(dragging=False, press=False)
        panel.contains.return_value = True
        panel.frame = Mock(side_effect=error, return_value=[])

        def opened(provider, _model, _anchor, _now):
            panel.provider, panel.active = provider, True
        panel.open.side_effect = opened
        return panel

    def test_render_failure_recovers_without_restarting_tray(self):
        failed = self.panel(OSError(8, 'not enough memory'))
        recovered = self.panel()
        create, tips, tooltip = self.run_hover(iter([failed, recovered]).__next__)
        self.assertEqual(create.call_count, 2)
        failed.destroy.assert_called_once()
        recovered.frame.assert_called()
        tooltip.show.assert_called()
        tooltip.hide.assert_called()
        self.assertEqual(tips.call_count, 1)

    def test_initial_window_creation_failure_is_not_permanent(self):
        recovered = self.panel()
        create, _, tooltip = self.run_hover(Mock(side_effect=[OSError(8, 'not enough memory'), recovered]))
        self.assertEqual(create.call_count, 2)
        recovered.frame.assert_called()
        tooltip.show.assert_called()

    def test_repeated_failures_are_rate_limited_and_reuse_tooltip(self):
        create, tips, _ = self.run_hover(lambda: self.panel(OSError(8, 'not enough memory')), seconds=4.6)
        self.assertGreaterEqual(create.call_count, 2)
        self.assertLessEqual(create.call_count, 3)
        self.assertEqual(tips.call_count, 1)



class PanelFeedTests(unittest.TestCase):
    """Panel models are built off the hover thread: a stalled window thread is
    ghosted by Windows (an opaque frozen copy: a black frame, old data)."""

    def test_a_slow_model_never_blocks_the_caller(self):
        import hover_details
        release, model = threading.Event(), object()
        agents = Mock()
        agents.panel.side_effect = lambda provider: (release.wait(5), model)[1]
        feed = hover_details.PanelFeed(agents)
        started = time.monotonic()
        self.assertIs(feed.get("codex", started, 1.5), hover_details.PENDING)
        self.assertLess(time.monotonic() - started, 0.5)
        release.set()
        for _ in range(100):
            found = feed.get("codex", time.monotonic(), 1.5)
            if found is not hover_details.PENDING:
                break
            time.sleep(0.02)
        self.assertIs(found[0], model)
        feed.stop()

    def test_an_old_model_does_not_open_the_panel(self):
        import hover_details
        feed = hover_details.PanelFeed(Mock(), inline=True)
        feed.models["codex"] = ("old", time.monotonic() - 60)
        feed.agents.panel.return_value = "fresh"
        self.assertIs(feed.get("codex", time.monotonic(), 1.5), hover_details.PENDING)   # a minute old
        self.assertEqual(feed.get("codex", time.monotonic(), 1.5)[0], "fresh")

    def _hover(self):
        callers = []
        agents = Mock()
        agents.panel.side_effect = lambda provider: (callers.append(threading.get_ident()), f"model {provider}")[1]
        hover = HoverDetails({}, Mock(), threading.Event(), agents=agents)
        panel = Mock(provider="codex", closing_at=None)
        panel.scene = SimpleNamespace(dragging=None, press=None)
        panel.contains.return_value = False
        panel.frame.return_value = []
        return hover, panel, callers

    def test_the_hover_thread_only_takes_finished_models(self):
        hover, panel, callers = self._hover()
        now = time.monotonic()
        hover.panel_seen = now
        with patch("hover_details.notification_area_at", return_value=False):
            hover.drive_panel(panel, wintypes.POINT(5, 5), "codex", (0, 0, 24, 24), False, False, now)
            for _ in range(100):
                if hover.feed.entry("codex"):
                    break
                time.sleep(0.02)
            hover.drive_panel(panel, wintypes.POINT(5, 5), "codex", (0, 0, 24, 24), False, False, time.monotonic())
        panel.refresh.assert_called_with("model codex", ANY)
        self.assertTrue(callers)
        self.assertNotIn(threading.get_ident(), callers)
        hover.feed.stop()

    def test_switching_icons_keeps_the_card_while_the_new_model_is_built(self):
        hover, panel, _ = self._hover()
        hover.feed.request = Mock()             # never finishes
        hover.panel_seen = 10.0
        with patch("hover_details.notification_area_at", return_value=True):
            hover.drive_panel(panel, wintypes.POINT(5, 5), "grok", (0, 0, 24, 24), False, False,
                              10.0 + hover.TRAY_GRACE + 0.1)
        panel.close.assert_not_called()
        panel.open.assert_not_called()

    def test_ghosting_is_disabled_for_the_process(self):
        import hover_details
        with patch("hover_details.user.DisableProcessWindowsGhosting", create=True) as off:
            self.assertTrue(hover_details.disable_ghosting())
        off.assert_called_once_with()


class PanelPacingTests(unittest.TestCase):
    """The window draws only when the scene changes and reuses one bitmap."""

    def window(self, scene):
        import hover_details
        window = hover_details.AgentPanelWindow.__new__(hover_details.AgentPanelWindow)
        window.hwnd, window.surface, window.scene = 1, Mock(), scene
        window.provider, window.anchor, window.work, window.scale = "codex", (900, 1040, 924, 1064), (0, 0, 1920, 1040), 1.0
        window.rect = window.closing_at = window.image = window.placed = None
        window.opened_at, window.shown, window.checked_at, window.drawn_at = 0.0, True, 0.0, 0.0
        return window

    @staticmethod
    def scene(**state):
        scene = Mock(dragging=None, press=None, bodies={}, **state)
        scene.step.return_value = []
        scene.render.return_value = Image.new("RGBA", (448, 400))
        return scene

    def test_resting_panel_is_not_redrawn(self):
        scene = self.scene(dirty=False, animating=False, ambient=False)
        window = self.window(scene)
        with patch("hover_details.is_window_covered", return_value=False):
            for index in range(60):
                window.frame(None, False, False, 1.0 + index / 60)
        self.assertEqual(scene.render.call_count, 1)                 # the first frame only
        self.assertEqual(window.surface.present.call_count, 1)
        window.surface.move.assert_not_called()                      # same place, same opacity

    def test_moving_scene_draws_every_tick_and_ambient_at_thirty_fps(self):
        scene = self.scene(dirty=False, animating=True, ambient=True)
        window = self.window(scene)
        with patch("hover_details.is_window_covered", return_value=False):
            for index in range(30):
                window.frame(None, False, False, 1.0 + index / 60)
            self.assertEqual(scene.render.call_count, 30)
            scene.animating = False
            scene.render.reset_mock()
            for index in range(60):
                window.frame(None, False, False, 2.0 + index / 60)
        self.assertIn(scene.render.call_count, range(28, 33))

    def test_opening_fade_moves_without_rerendering(self):
        scene = self.scene(dirty=False, animating=False, ambient=False)
        window = self.window(scene)
        window.opened_at = 1.0
        with patch("hover_details.is_window_covered", return_value=False):
            for index in range(15):
                window.frame(None, False, False, 1.0 + index / 60)
        self.assertEqual(scene.render.call_count, 1)
        alphas = [c.args[3] for c in window.surface.move.call_args_list]
        self.assertTrue(alphas and alphas == sorted(alphas) and alphas[-1] == 255)

    def test_surface_reuses_one_bitmap_between_frames(self):
        import hover_details
        created = []

        def dib(_dc, _header, _usage, bits, *_):
            bits._obj.value = 1
            created.append(len(created) + 100)
            return created[-1]
        with patch("hover_details.gdi.CreateCompatibleDC", return_value=5), \
                patch("hover_details.gdi.CreateDIBSection", side_effect=dib), \
                patch("hover_details.gdi.SelectObject", return_value=7) as select, \
                patch("hover_details.gdi.DeleteObject") as delete, \
                patch("hover_details.gdi.DeleteDC") as delete_dc, \
                patch("hover_details.ctypes.memmove"), \
                patch("hover_details.user.UpdateLayeredWindow", return_value=True) as update:
            surface = hover_details.LayeredSurface()
            for height in (400, 380, 400, 400):
                surface.present(1, Image.new("RGBA", (448, height)), 10, 20)
            surface.move(1, 10, 18, 128)
            self.assertEqual(created, [100])
            surface.present(1, Image.new("RGBA", (448, 520)), 10, 20)    # taller: one new bitmap
            self.assertEqual(created, [100, 101])
            delete.assert_called_once_with(100)
            surface.close()
        self.assertEqual(update.call_count, 6)
        self.assertEqual(select.call_args_list[-1], call(5, 7))          # original bitmap restored
        delete_dc.assert_called_once_with(5)


class ModelIqTrayTests(unittest.TestCase):
    def test_asl_scores_are_settings_only(self):
        import tempfile
        from pathlib import Path
        import model_iq
        from test_model_iq import PAYLOAD
        tray = QuotaTray.__new__(QuotaTray)
        tray.iq_state, tray.iq_config = model_iq.IqState(), {"key": "", "shown": None}
        tray.iq_wake, tray.iq_lock, tray.update_ui = threading.Event(), threading.Lock(), Mock()
        now = time.time()
        with patch.dict("os.environ", {model_iq.ENV_KEY: "", tray_app.aa_iq.ENV_KEY: ""}):
            self.assertEqual(tray.panel_intel(now), ((), "设置 AA API Key"))
            self.assertIn("ASL", tray.refresh_model_iq())
            tray.iq_config["key"] = "test-key"
            with patch.object(model_iq, "_request", return_value=PAYLOAD), tempfile.TemporaryDirectory() as folder, \
                    patch.object(tray_app, "IQ_STATE_PATH", Path(folder) / "s.json"), \
                    patch.object(tray_app, "IQ_CONFIG_PATH", Path(folder) / "c.json"):
                self.assertIn("已读取 5", tray.refresh_model_iq())
                self.assertEqual(tray.panel_intel(now), ((), "设置 AA API Key"))
                intel = model_iq.hover_line(tray.iq_state.scores())
                self.assertEqual([item[0] for item in intel], ["GPT-5.6 Sol", "Opus 4.7", "Gemini 3 Pro"])
                running = model_iq.hover_line(tray.iq_state.scores(), ["claude-sonnet-4-5"])
                self.assertEqual([(item[0], item[3]) for item in running],
                                 [("GPT-5.6 Sol", False), ("Opus 4.7", False), ("Gemini 3 Pro", False)])
                intel = model_iq.hover_line(tray.iq_state.scores(), ["claude-opus-4-7"])
                self.assertEqual(intel[1], ("Opus 4.7", "72", "ok", True))
                tray.iq_state.blocked_day, tray.iq_state.error = model_iq.utc_day(time.time()), "今日免费额度已用完"
                with patch("time.time", return_value=now + 40 * 3600):
                    self.assertIn("ASL · 旧", tray.model_iq_status()["info"])
                    self.assertTrue(tray.model_iq_status()["models"])
                self.assertFalse(tray.iq_wake.is_set())          # same key: no extra call
                self.assertEqual(tray.model_iq_status()["calls"], 1)
