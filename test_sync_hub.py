import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import sync_hub
from quota_sources import QuotaSnapshot
from usage_store import UsageStore, WeeklyLedger


def reading(provider="codex", used=40.0, at=1000.0, error=None):
    return QuotaSnapshot(provider, provider, 300, used, 100 - used, int(at) + 3600, at, False, error)


def record(payload, received=1000.0):
    return {"received_at": received, "payload": payload}


def cooling(seconds=3389, until="2026-11-11T18:24:25Z", code="machine_cooldown"):
    """Instabox's answer while the hub's machine is in its forced cool-down (the body reads once)."""
    detail = {"code": code, "message": f"machine is cooling down until {until}", "retryable": True}
    if seconds is not None:
        detail["retryAfterSeconds"] = seconds
    return urllib.error.HTTPError("u", 409, "Conflict", None, io.BytesIO(json.dumps({"error": detail}).encode()))


class FakeClient:
    def __init__(self, devices=None):
        self.devices = devices if devices is not None else {}
        self.puts: list[tuple[str, dict]] = []
        self.fail: Exception | None = None

    def put(self, device, payload):
        if self.fail:
            raise self.fail
        self.puts.append((device, payload))
        self.devices[device] = record(payload)

    def get_all(self):
        if self.fail:
            raise self.fail
        return dict(self.devices)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "sync.json"
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for name in ("URL", "LINK_TOKEN", "TOKEN", "DEVICE"):
            os.environ.pop(f"CIRCLOW_SYNC_{name}", None)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_no_file_means_sync_is_off(self):
        self.assertIsNone(sync_hub.load_config(self.path))

    def test_file_settings_and_environment_overrides(self):
        self.path.write_text(json.dumps({"url": "https://hub.example/", "token": "t", "device": "my pc"}), encoding="utf-8")
        config = sync_hub.load_config(self.path)
        self.assertEqual(config["url"], "https://hub.example")
        self.assertEqual(config["device"], "my-pc")
        os.environ["CIRCLOW_SYNC_DEVICE"] = "mac-air"
        self.assertEqual(sync_hub.load_config(self.path)["device"], "mac-air")

    def test_a_token_is_required(self):
        self.path.write_text(json.dumps({"url": "https://hub.example"}), encoding="utf-8")
        self.assertIsNone(sync_hub.load_config(self.path))

    def test_device_ids_are_safe_for_the_hub(self):
        self.assertEqual(sync_hub.device_id("Mac Book/Pro!"), "Mac-Book-Pro")
        self.assertRegex(sync_hub.device_id(), r"^(win|mac)-[A-Za-z0-9_.-]+$")
        self.assertEqual(sync_hub.device_id("///"), "device")

    def test_a_mac_keeps_its_first_name_when_the_host_name_changes(self):
        self.path.write_text(json.dumps({"url": "https://hub.example", "token": "t"}), encoding="utf-8")

        def named(host, platform="darwin"):
            with mock.patch.object(sync_hub.sys, "platform", platform), \
                    mock.patch.object(sync_hub.socket, "gethostname", return_value=host):
                return sync_hub.load_config(self.path)["device"]

        self.assertEqual(named("PC", "win32"), "win-PC")
        self.assertFalse((self.folder / sync_hub.DEVICE_FILE).exists())      # only the Mac needs it
        self.assertEqual(named("MacBook-Pro.local"), "mac-MacBook-Pro.local")
        self.assertEqual(named("MacBookPro"), "mac-MacBook-Pro.local")
        (self.folder / sync_hub.DEVICE_FILE).write_text(" \n", encoding="utf-8")   # damaged: named afresh
        self.assertEqual(named("MacBookPro"), "mac-MacBookPro")
        os.environ["CIRCLOW_SYNC_DEVICE"] = "studio"                         # a chosen name still wins
        self.assertEqual(named("MacBookPro"), "studio")

    def test_a_name_that_cannot_be_saved_still_syncs(self):
        with mock.patch.object(Path, "write_text", side_effect=PermissionError), self.assertLogs("Circlow", "WARNING"):
            self.assertRegex(sync_hub.kept_device_id(self.folder / "x.txt"), r"^(win|mac)-")


class ClientTests(unittest.TestCase):
    def test_both_tokens_travel_in_headers_not_the_url(self):
        seen = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def opener(request, timeout):
            seen.append(request)
            return Response(b'{"devices": {"a": {}}}')

        client = sync_hub.HubClient({"url": "https://hub.example", "token": "app", "link_token": "gate"}, opener)
        client.put("win-pc", {"x": 1})
        self.assertEqual(client.get_all(), {"a": {}})
        put = seen[0]
        self.assertEqual(put.get_method(), "PUT")
        self.assertEqual(put.full_url, "https://hub.example/v1/devices/win-pc")
        self.assertEqual(put.get_header("X-sync-token"), "app")
        self.assertEqual(put.get_header("Authorization"), "Bearer gate")
        self.assertNotIn("app", put.full_url)
        self.assertEqual(json.loads(put.data), {"x": 1})


class SnapshotTests(unittest.TestCase):
    def test_claude_first_sync_uses_actual_sample_times_and_only_advances(self):
        from tray_app import QuotaTray
        now = 1_800_000_000
        with patch("time.time", return_value=now), patch("quota_sources.accounts.key", return_value="mine"), \
                patch.dict(sync_hub.quota_sources.ACCOUNT_SINCE, clear=True):
            tray = QuotaTray.__new__(QuotaTray)
            tray.history = None
            tray.snapshots = {"claude": sync_hub.quota_sources.placeholder("claude")}
            payloads = {}
            for name, age in (("mac", 12), ("older", 18), ("newer", 6), ("future", -1)):
                item = reading("claude", used=1.2, at=now-age)
                item.account = "mine"
                item.secondary_window_minutes = 10080
                item.secondary_used_percent, item.secondary_remaining_percent = 4.2, 95.8
                item.secondary_resets_at = now + 80000
                payloads[name] = record({"snapshots": {"claude": item.to_dict()}})
            taken = sync_hub.merge_snapshots(payloads, "win", dict(tray.snapshots), tray.accept_snapshot)
            self.assertEqual([s.updated_at for _, s in taken], [now-12, now-6])
            self.assertEqual(tray.snapshots["claude"].secondary_used_percent, 4.2)

    def test_claude_first_sync_requires_same_account_and_fresh_valid_windows(self):
        now = 1_800_000_000
        item = reading("claude", used=5, at=now-12).to_dict()
        item.update(account="mine", secondary_window_minutes=10080, secondary_used_percent=0,
                    secondary_remaining_percent=100, secondary_resets_at=None)
        with patch("time.time", return_value=now), patch("quota_sources.accounts.key", return_value="mine") as local, \
                patch.dict(sync_hub.quota_sources.ACCOUNT_SINCE, clear=True):
            loading = sync_hub.quota_sources.placeholder("claude")
            def take(**changes):
                incoming = {"mac": record({"snapshots": {"claude": dict(item, **changes)}})}
                return sync_hub.merge_snapshots(incoming, "win", {"claude": loading}, lambda *a: True)
            self.assertEqual(len(take()), 1)  # a real idle weekly window
            for fields in (dict(account=None), dict(account="foreign"), dict(stale=True), dict(held=True),
                           dict(updated_at=now-601), dict(updated_at=now+1), dict(updated_at=float("nan")),
                           dict(used_percent=None), dict(used_percent=True), dict(used_percent=float("nan")),
                           dict(remaining_percent=12), dict(resets_at=None), dict(resets_at=now),
                           dict(resets_at=now+7*86400), dict(secondary_resets_at=now-1)):
                with self.subTest(fields=fields):
                    self.assertEqual(take(**fields), [])
            local.return_value = None
            self.assertEqual(take(), [])
            local.return_value = "mine"
            sync_hub.quota_sources.ACCOUNT_SINCE["claude"] = now - 3
            self.assertEqual(take(), [])

    def test_first_sync_exception_never_replaces_real_samples_or_other_sources(self):
        now = 1_800_000_000
        with patch("time.time", return_value=now), patch("quota_sources.accounts.key", return_value="mine"):
            for shown in (reading("claude", used=0, at=now, error="正在读取…"),
                          sync_hub.quota_sources.placeholder("claude", "未登录"),
                          sync_hub.quota_sources.placeholder("codex")):
                item = reading(shown.provider, at=now-12)
                item.account = "mine"
                payloads = {"mac": record({"snapshots": {shown.provider: item.to_dict()}})}
                self.assertEqual(sync_hub.merge_snapshots(payloads, "win", {shown.provider: shown}, lambda *a: True), [])

    def test_stale_readings_without_errors_never_travel(self):
        stale = reading(at=2000)
        stale.stale = True
        self.assertEqual(sync_hub.snapshot_payload({"codex": stale}), {})
        incoming = {"mac": record({"snapshots": {"codex": stale.to_dict()}})}
        self.assertEqual(sync_hub.merge_snapshots(incoming, "win", {"codex": reading()}, lambda *a: True), [])

    def test_held_readings_are_never_broadcast_or_applied(self):
        held = reading(at=2000)
        held.held = True
        self.assertEqual(sync_hub.snapshot_payload({"codex": held}), {})
        incoming = {"win": record({"snapshots": {"codex": held.to_dict()}})}
        self.assertEqual(sync_hub.merge_snapshots(incoming, "mac", {"codex": reading()}, lambda *a: True), [])

    def test_both_limits_travel_together_even_if_panel_displays_only_week(self):
        for src, dst in (("mac", "win"), ("win", "mac")):
            snap = reading("claude", used=20, at=2000)
            snap.secondary_window_minutes = 10080
            snap.secondary_used_percent = 99
            snap.secondary_remaining_percent = 1
            snap.secondary_resets_at = 90200
            incoming = {src: record({"snapshots": sync_hub.snapshot_payload({"claude": snap})})}
            current = {"claude": reading("claude")}
            self.assertEqual(sync_hub.merge_snapshots(incoming, dst, current, lambda *a: True), [("claude", snap)])
            self.assertEqual(current["claude"], snap)

    def test_only_real_readings_are_shared(self):
        shared = sync_hub.snapshot_payload({"codex": reading(), "claude": reading("claude", error="读取失败"),
                                            "grok": None, "mimo": reading("mimo", at=0)})
        self.assertEqual(set(shared), {"codex"})

    def test_a_reading_round_trips(self):
        original = reading()
        original.credits_balance = float("inf")
        back = sync_hub.snapshot_from(json.loads(json.dumps(original.to_dict())))
        self.assertEqual(back.used_percent, 40.0)
        self.assertEqual(back.credits_balance, float("inf"))
        self.assertIsNone(sync_hub.snapshot_from({"provider": "codex"}))
        self.assertIsNone(sync_hub.snapshot_from("junk"))

    def test_only_newer_readings_from_other_devices_are_taken(self):
        payloads = {
            "me": record({"snapshots": {"codex": reading(at=5000).to_dict()}}),
            "mac": record({"snapshots": {"codex": reading(used=70, at=2000).to_dict(),
                                         "claude": reading("claude", at=500).to_dict(),
                                         "grok": reading("grok", at=9000).to_dict()}}),
        }
        current = {"codex": reading(at=1000), "claude": reading("claude", at=800)}
        accepted = []
        taken = sync_hub.merge_snapshots(payloads, "me", current, lambda p, s, src: accepted.append(src) or True)
        self.assertEqual([(p, s.used_percent) for p, s in taken], [("codex", 70)])   # grok is not enabled here
        self.assertEqual(accepted, ["sync:mac"])

    def test_gemini_from_a_device_signed_in_to_another_account_is_not_taken(self):
        def gemini(at, account):
            return QuotaSnapshot("gemini", "Gemini", 10080, 10.0, 90.0, 9000, at, False, None, account=account)
        current = {"gemini": gemini(1000.0, "mine")}
        payloads = {"mac": record({"snapshots": {"gemini": gemini(1200.0, "other").to_dict()}})}
        self.assertEqual(sync_hub.merge_snapshots(payloads, "me", dict(current), lambda *a: True), [])
        payloads = {"mac": record({"snapshots": {"gemini": gemini(1200.0, None).to_dict()}})}   # an older build
        taken = sync_hub.merge_snapshots(payloads, "me", dict(current), lambda *a: True)
        self.assertEqual([(p, s.account) for p, s in taken], [("gemini", "mine")])
        payloads = {"mac": record({"snapshots": {"gemini": gemini(1300.0, "mine").to_dict()}})}
        self.assertEqual(len(sync_hub.merge_snapshots(payloads, "me", dict(current), lambda *a: True)), 1)

    def test_readings_of_another_account_wait_until_this_one_is_old(self):
        import quota_sources
        def codex(at, account):
            return QuotaSnapshot("codex", "Codex", 300, 10.0, 90.0, 9000, at, False, None, account=account)
        def merged(at, account, local=None):
            payloads = {"mac": record({"snapshots": {"codex": codex(at, account).to_dict()}})}
            with patch.object(quota_sources.accounts, "key", return_value=local):
                return [s.account for _, s in sync_hub.merge_snapshots(payloads, "me", {"codex": codex(1000.0, "mine")}, lambda *a: True)]
        late = 1000.0 + quota_sources.OTHER_ACCOUNT_SECONDS
        self.assertEqual(merged(1200.0, "other"), [])
        self.assertEqual(merged(late, "other"), ["other"])
        self.assertEqual(merged(late, "other", local="mine"), [])        # signed in here: always this account
        with patch.dict(quota_sources.ACCOUNT_SINCE, {"codex": 900.0}, clear=True):
            self.assertEqual(merged(1200.0, None), [])                   # an older build, maybe still on the other
            self.assertEqual(merged(1200.0, "mine"), ["mine"])

    def test_a_reading_passed_on_does_not_come_back(self):
        mine = reading(at=3000)
        payloads = {"mac": record({"snapshots": {"codex": mine.to_dict()}})}
        taken = sync_hub.merge_snapshots(payloads, "me", {"codex": mine}, lambda *a: True)
        self.assertEqual(taken, [])


class LoopTests(unittest.TestCase):
    def make(self, client, merged=None):
        state = {"n": 0}

        def collect(now):
            return {"label": "PC", "sent_at": now, "snapshots": {}, "n": state["n"]}

        loop = sync_hub.SyncLoop(client, "win-pc", collect, lambda payloads, now: (merged if merged is not None else []).append(payloads))
        return loop, state

    def test_unchanged_payload_is_sent_again_only_as_a_heartbeat(self):
        client = FakeClient({"mac-air": record({"label": "Mac · air"})})
        merged = []
        loop, state = self.make(client, merged)
        self.assertTrue(loop.tick(0))
        self.assertFalse(loop.tick(60))                               # not due yet
        self.assertTrue(loop.tick(sync_hub.SYNC_EVERY))
        self.assertEqual(len(client.puts), 1)                         # unchanged: read only
        state["n"] = 1
        loop.tick(2 * sync_hub.SYNC_EVERY)
        self.assertEqual(len(client.puts), 2)
        loop.tick(2 * sync_hub.SYNC_EVERY + sync_hub.HEARTBEAT)
        self.assertEqual(len(client.puts), 3)
        self.assertEqual(len(merged), 4)
        self.assertIn("另有 1 台设备：Mac · air", loop.status(10))

    def test_failures_back_off_and_say_why(self):
        client = FakeClient()
        loop, _ = self.make(client)
        client.fail = urllib.error.HTTPError("u", 503, "x", None, None)
        self.assertFalse(loop.tick(0))
        self.assertEqual(loop.next_at, sync_hub.BACKOFF[0])
        self.assertFalse(loop.tick(sync_hub.BACKOFF[0]))
        self.assertEqual(loop.next_at, sync_hub.BACKOFF[0] + sync_hub.BACKOFF[1])
        self.assertIn("服务器暂停或冷却中", loop.status(sync_hub.BACKOFF[0]))
        client.fail = None
        self.assertTrue(loop.tick(loop.next_at))
        self.assertIn("已同步", loop.status())
        self.assertIn("暂无其他设备", loop.status())

    def test_a_cooling_machine_is_left_alone_until_it_is_back(self):
        client = FakeClient()
        loop, _ = self.make(client)
        now = 1_794_000_000.0
        client.fail = cooling(3389)
        with self.assertLogs("Circlow", "INFO") as logs:
            self.assertFalse(loop.tick(now))
        self.assertIn("cooling down until", logs.output[0])
        back = now + 3389
        self.assertEqual(loop.next_at, back + sync_hub.COOLDOWN_MARGIN)       # the stated end, not the 2-minute back-off
        status = loop.status(now + 60)
        self.assertIn("冷却中", status)
        self.assertIn(time.strftime("%H:%M", time.localtime(back)), status)   # when it is back
        self.assertNotIn("409", status)
        client.fail = OSError("must not be called")
        self.assertFalse(loop.tick(now + 1800))                                # still cooling: no call at all
        self.assertEqual(loop.failures, 1)
        client.fail = None
        with self.assertLogs("Circlow", "INFO"):
            self.assertTrue(loop.tick(loop.next_at))
        self.assertIn("已同步", loop.status(loop.next_at))
        self.assertEqual(loop.cooling_until, 0.0)

    def test_only_a_stated_cool_down_counts(self):
        from datetime import datetime, timezone
        now = 1_794_000_000.0
        self.assertEqual(sync_hub.cooldown_end(cooling(3389), now), now + 3389)
        until = datetime(2026, 11, 11, 18, 24, 25, tzinfo=timezone.utc).timestamp()
        self.assertEqual(sync_hub.cooldown_end(cooling(None), until - 600), until)            # no seconds: the time in the message
        self.assertIsNone(sync_hub.cooldown_end(cooling(None), until + 60))                   # already over
        self.assertIsNone(sync_hub.cooldown_end(cooling(None, until="later"), now))           # no time at all
        self.assertIsNone(sync_hub.cooldown_end(cooling(10 ** 7, until="later"), now))        # absurd: not believed
        self.assertIsNone(sync_hub.cooldown_end(cooling(3389, code="machine_busy"), now))     # another 409
        self.assertIsNone(sync_hub.cooldown_end(urllib.error.HTTPError("u", 503, "x", None, None), now))
        self.assertIsNone(sync_hub.cooldown_end(urllib.error.HTTPError("u", 409, "x", None, io.BytesIO(b"not json")), now))
        self.assertIsNone(sync_hub.cooldown_end(urllib.error.HTTPError("u", 409, "x", None, None), now))
        self.assertIsNone(sync_hub.cooldown_end(OSError("down"), now))


class UsageMergeTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_other_devices_count_in_totals_but_are_never_exported(self):
        store = UsageStore(self.folder / "usage.json.gz")
        hour = 3600 * 1000
        store.hours = {"codex": {hour: [500, 2]}}
        store.set_remote("mac-air", "Mac · air", {"codex": {str(hour): [300, 1]}, "bad": "x"})
        self.assertEqual(store.hourly(["codex"], hour), {hour: 800})
        self.assertEqual(store.hourly(["codex"], hour, everywhere=False), {hour: 500})
        self.assertEqual(store.replies(["codex"], hour), 3)
        self.assertEqual(store.export_hours(hour), {"codex": {str(hour): [500, 2]}})
        self.assertEqual(store.by_device(["codex"], hour), [("本机", 500), ("Mac · air", 300)])
        store.keep_remote(["win-pc"])                                 # the hub dropped the Mac
        self.assertEqual(store.hourly(["codex"], hour), {hour: 500})

    def test_weeks_merge_keeping_the_larger_figures(self):
        ledger = WeeklyLedger(self.folder / "weekly.json")
        ledger.weeks = {"codex": [{"reset_at": 100000.0, "used": 60.0, "tokens": 1000}]}
        changed = ledger.merge({"codex": [{"reset_at": 100500.0, "used": 70.0, "tokens": 900},
                                          {"reset_at": 700000.0, "used": 20.0, "tokens": 10}],
                                "junk": "x"})
        self.assertTrue(changed)
        self.assertEqual(ledger.weeks["codex"], [{"reset_at": 100000.0, "used": 70.0, "tokens": 1000},
                                                 {"reset_at": 700000.0, "used": 20.0, "tokens": 10}])
        self.assertFalse(ledger.merge(ledger.export()))
        self.assertTrue((self.folder / "weekly.json").exists())


class TwinTests(unittest.TestCase):
    """One machine listed under two names is counted once."""
    HOURS = [3600 * n for n in range(1000, 1010)]

    def payload(self, rows, platform="darwin", **extra):
        return {"platform": platform, "usage": {"codex": {str(h): v for h, v in rows.items()}}, **extra}

    def rows(self, first=0, last=10, scale=1):
        return {h: [100 * scale * (i + 1), i + 1] for i, h in enumerate(self.HOURS) if first <= i < last}

    def pair(self):
        old = self.rows(0, 7)
        old[self.HOURS[6]] = [5, 1]                                   # its last hour was not over yet
        return {"mac-old": record(self.payload(old, label="Mac · old"), 1000.0),
                "mac-new": record(self.payload(self.rows(2, 10), label="Mac · new"), 9000.0)}

    def total(self, devices):
        store = UsageStore(Path(tempfile.gettempdir()) / "circlow-twin-test-never-written.gz")
        for device, item in devices.items():
            store.set_remote(device, device, item["payload"]["usage"])
        return sum(store.hourly(["codex"], 0).values())

    def test_a_renamed_machine_is_counted_once_and_keeps_its_older_hours(self):
        devices = self.pair()
        kept = sync_hub.drop_twins(devices, "win-pc", {"platform": "win32"})
        self.assertEqual(list(kept), ["mac-new"])
        self.assertEqual(self.total(kept), sum(v[0] for v in self.rows().values()))
        self.assertGreater(self.total(devices), self.total(kept))
        self.assertNotIn(str(self.HOURS[0]), devices["mac-new"]["payload"]["usage"]["codex"])   # input untouched

    def test_this_machines_own_old_name_is_dropped(self):
        devices = self.pair()
        kept = sync_hub.drop_twins(devices, "mac-new", devices["mac-new"]["payload"])
        self.assertEqual(list(kept), ["mac-new"])
        self.assertEqual(kept["mac-new"], devices["mac-new"])

    def test_different_machines_stay_apart(self):
        other = record(self.payload(self.rows(scale=3)), 8000.0)
        devices = {**self.pair(), "mac-studio": other}
        self.assertEqual(list(sync_hub.drop_twins(devices, "win-pc", {})), ["mac-new", "mac-studio"])
        same_hours = record(self.payload(self.rows(), platform="win32"), 8000.0)
        self.assertEqual(len(sync_hub.drop_twins({"a": same_hours, "b": record(self.payload(self.rows()))}, "c", {})), 2)

    def test_too_little_in_common_is_not_a_twin(self):
        a, b = self.payload(self.rows(0, 2)), self.payload(self.rows(0, 10))
        self.assertFalse(sync_hub.same_machine(b, a))                 # one settled hour
        self.assertFalse(sync_hub.same_machine({"usage": a["usage"]}, {"usage": a["usage"]}))   # platform not known

    def test_damaged_records_pass_through(self):
        devices = {"x": "junk", "y": {"payload": None}, "z": record({"platform": "darwin", "usage": {"codex": {"q": [1], "7": None}, "b": 3}}),
                   **self.pair()}
        self.assertEqual(set(sync_hub.drop_twins(devices, "win-pc", {})), {"x", "y", "z", "mac-new"})

    def test_the_loop_hands_on_one_record_and_names_one_device(self):
        client, merged = FakeClient(self.pair()), []
        loop = sync_hub.SyncLoop(client, "win-pc", lambda now: {"platform": "win32"}, lambda payloads, now: merged.append(payloads))
        self.assertTrue(loop.tick(5))
        self.assertEqual(set(merged[0]), {"win-pc", "mac-new"})
        self.assertIn("另有 1 台设备：Mac · new", loop.status(10))


class AppMergeTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def payloads(self):
        hour = 3600 * 1000
        return {"mac-air": record({"label": "Mac · air", "snapshots": {"codex": reading(used=80, at=9000).to_dict()},
                                   "usage": {"codex": {str(hour): [300, 1]}},
                                   "weekly": {"codex": [{"reset_at": 100000.0, "used": 50.0, "tokens": 5}]}})}

    def test_the_tray_takes_newer_readings_hours_and_weeks(self):
        from tray_app import QuotaTray
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"codex": reading(at=1000), "claude": reading("claude", at=1000)}
        tray.history = None
        tray.usage = UsageStore(self.folder / "usage.json.gz")
        tray.weekly = WeeklyLedger(self.folder / "weekly.json")
        tray.sync = sync_hub.SyncLoop(FakeClient(), "win-pc", tray.sync_payload, tray.sync_merge)
        tray.update_ui = mock.Mock()
        tray.sync_merge(self.payloads(), 9500)
        self.assertEqual(tray.snapshots["codex"].used_percent, 80)
        self.assertEqual(tray.usage.by_device(["codex"], 0), [("本机", 0), ("Mac · air", 300)])
        self.assertEqual(tray.weekly.weeks["codex"][0]["used"], 50.0)
        tray.update_ui.assert_called_once()
        tray.sync_merge(self.payloads(), 9600)                       # the same round again: nothing new
        tray.update_ui.assert_called_once()
        payload = tray.sync_payload(9700)
        self.assertEqual(set(payload["snapshots"]), {"codex", "claude"})
        self.assertEqual(payload["usage"], {})                        # the Mac's hours are not passed on
        self.assertNotIn("iq", payload)                               # nothing read yet

    def test_only_asl_scores_sync_between_devices(self):
        import aa_iq
        import model_iq
        import tray_app
        from tray_app import QuotaTray

        def tray_with(state):
            tray = QuotaTray.__new__(QuotaTray)
            tray.snapshots, tray.history, tray.usage, tray.weekly = {}, None, None, None
            tray.iq_state, tray.aa_state = state, aa_iq.AAState()
            tray.update_ui = mock.Mock()
            return tray

        scores = [model_iq.ModelScore("a", "claude-opus-5-5", "anthropic", 71.0),
                  model_iq.ModelScore("b", "gpt-6.1-sol", "openai", 74.5)]
        windows_state = model_iq.IqState(models=[vars(s) for s in scores], fetched_at=9000.0,
                                         attempted_at=9000.0, calls={"x": 3})
        windows = tray_with(windows_state)
        windows.iq_config = {"key": "asl-test-key"}
        windows.aa_state = aa_iq.AAState(rows=[{"slug": "local", "name": "AA-local-only", "intelligence": 85.0}],
                                         fetched_at=9100.0)
        with mock.patch.object(sync_hub, "device_label", return_value="Windows · pc"), \
                mock.patch.dict(os.environ, {aa_iq.ENV_KEY: "aa-test-key"}), mock.patch("aa_key.load") as load_key:
            payload = windows.sync_payload(9500)
        load_key.assert_not_called()
        self.assertEqual(payload["iq"], {"models": windows_state.models, "fetched_at": 9000.0})
        for local in ("AA-local-only", "asl-test-key", "aa-test-key"):
            self.assertNotIn(local, json.dumps(payload))
        mac = tray_with(model_iq.IqState())
        mac.sync = sync_hub.SyncLoop(FakeClient(), "mac-air", mac.sync_payload, mac.sync_merge)
        with mock.patch.object(tray_app, "IQ_STATE_PATH", self.folder / "iq.json"):
            mac.sync_merge({"win-pc": record(payload)}, 9600)
            self.assertEqual(model_iq.load_state(self.folder / "iq.json").fetched_at, 9000.0)     # kept on disk
        mac.update_ui.assert_called_once()
        self.assertEqual(mac.iq_state.scores(), list(reversed(scores)))
        self.assertEqual((mac.iq_state.synced_from, mac.iq_state.calls), ("Windows · pc", {}))
        self.assertFalse(model_iq.due(mac.iq_state, 9600))                # a fresh synced read waits its turn
        # Ignore retired rankings from older clients and any remote AA data.
        payload["grok_iq"] = {"score": 60.0, "top_score": 80.0, "fetched_at": 9300.0}
        payload["aa_iq"] = vars(windows.aa_state)
        mac.sync_merge({"win-pc": record(payload)}, 9700)                # the same round again: nothing new
        mac.update_ui.assert_called_once()
        self.assertEqual(mac.aa_state, aa_iq.AAState())
        echoed = mac.sync_payload(9800)                                  # passed on, but never newer
        self.assertNotIn("grok_iq", echoed)
        self.assertNotIn("aa_iq", echoed)
        windows.sync = sync_hub.SyncLoop(FakeClient(), "win-pc", windows.sync_payload, windows.sync_merge)
        self.assertFalse(windows.merge_synced_iq({"mac-air": record(echoed)}, "win-pc"))
        self.assertEqual(windows.iq_state.synced_from, "")
        stale = {"models": [{"name": "old"}], "fetched_at": 8000.0}
        self.assertFalse(model_iq.adopt(mac.iq_state, stale, "elsewhere"))   # older than the one shown
        self.assertFalse(model_iq.adopt(mac.iq_state, {"models": [], "fetched_at": 9999.0}, "elsewhere"))


class ServerTests(unittest.TestCase):
    """The hub itself, on a local port."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        (cls.folder / "token").write_text("secret\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"SYNC_DIR": str(cls.folder / "devices"),
                                          "SYNC_TOKEN_FILE": str(cls.folder / "token")}):
            sys.modules.pop("sync_server", None)
            cls.server_module = importlib.import_module("sync_server")
        from http.server import ThreadingHTTPServer
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.server_module.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        sys.modules.pop("sync_server", None)
        shutil.rmtree(cls.folder, ignore_errors=True)

    def call(self, method, path, body=None, token="secret"):
        headers = {"X-Sync-Token": token} if token else {}
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, None

    def test_put_list_delete_and_auth(self):
        self.assertEqual(self.call("GET", "/v1/health", token=None)[0], 200)
        self.assertEqual(self.call("GET", "/v1/devices", token="wrong")[0], 401)
        self.assertEqual(self.call("PUT", "/v1/devices/bad%21name", {"a": 1})[0], 400)
        self.assertEqual(self.call("PUT", "/v1/devices/win-pc", [1])[0], 400)
        self.assertEqual(self.call("PUT", "/v1/devices/win-pc", {"label": "PC"})[0], 200)
        status, body = self.call("GET", "/v1/devices")
        self.assertEqual(status, 200)
        self.assertEqual(body["devices"]["win-pc"]["payload"], {"label": "PC"})
        self.assertEqual(self.call("DELETE", "/v1/devices/win-pc")[0], 200)
        self.assertNotIn("win-pc", self.call("GET", "/v1/devices")[1]["devices"])

    def test_the_client_talks_to_the_hub(self):
        client = sync_hub.HubClient({"url": self.url, "token": "secret"})
        client.put("mac-air", {"label": "Mac"})
        self.assertEqual(client.get_all()["mac-air"]["payload"], {"label": "Mac"})

    def test_live_tps_goes_through_memory_only(self):
        self.assertEqual(self.call("PUT", "/v1/live/win-pc", {"providers": {}}, token="wrong")[0], 401)
        self.assertEqual(self.call("PUT", "/v1/live/bad%21name", {"a": 1})[0], 400)
        client = sync_hub.HubClient({"url": self.url, "token": "secret"})
        client.put_live("win-pc", {"label": "PC", "providers": {"codex": {"tps": 80}}})
        live, hub_now = client.get_live()
        self.assertEqual(live["win-pc"]["payload"]["providers"]["codex"]["tps"], 80)
        self.assertLess(abs(hub_now - time.time()), 5)
        self.assertFalse(any(self.folder.rglob("*win-pc*")))           # nothing written to disk
        self.server_module.LIVE["old"] = {"received_at": time.time() - 3600, "payload": {}}
        self.assertNotIn("old", client.get_live()[0])


def perf(providers, total=None):
    rows = {}
    for provider, (tps, sample_at, active, tokens) in providers.items():
        rows[provider] = {"label": provider, "display_tps": tps, "generation_tps": tps, "display_model": f"{provider}-model",
                          "last_sample_at": sample_at, "active_sessions": active, "output_tokens_60": tokens,
                          "output_tps_60": round(tokens / 60, 2)}
    return {"providers": rows, "total_output_tps_60": total if total is not None else round(sum(r["output_tokens_60"] for r in rows.values()) / 60, 2)}


class LiveTpsTests(unittest.TestCase):
    NOW = 10_000.0

    def remote(self, providers, late=1.0, hub_now=50_000.0, label="Mac · air"):
        """A record as the hub returns it: ages measured on the Mac, hub clock unrelated to ours."""
        payload = sync_hub.live_payload(perf(providers), 7_000.0, label)
        return {"mac-air": {"received_at": hub_now - late, "payload": payload}}, hub_now

    def test_the_payload_carries_ages_not_timestamps(self):
        payload = sync_hub.live_payload(perf({"codex": (90.0, 9_990.0, 1, 600), "grok": (None, None, 0, 0)}), self.NOW, "PC")
        self.assertEqual(payload["providers"], {"codex": {"active": 1, "tps": 90.0, "age": 10.0, "model": "codex-model", "tokens_60": 600}})

    def test_every_device_shows_the_total_tps_and_the_summed_output(self):
        local = perf({"codex": (60.0, self.NOW - 40, 1, 1200), "claude": (30.0, self.NOW - 20, 0, 0)})
        live, hub_now = self.remote({"codex": (95.0, 7_000.0 - 5, 2, 600)}, late=2.0)
        merged = sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)
        codex = merged["providers"]["codex"]
        self.assertEqual(codex["display_tps"], 155.0)                   # both generating: 60 + 95
        self.assertEqual(codex["generation_tps"], 155.0)
        self.assertEqual(codex["display_model"], "codex-model")
        self.assertAlmostEqual(codex["last_sample_at"], self.NOW - 7)
        self.assertEqual((codex["active_sessions"], codex["output_tokens_60"], codex["output_tps_60"]), (3, 1800, 30.0))
        self.assertEqual((codex["local_tps"], codex["local_active"], codex["local_output_tps_60"]), (60.0, 1, 20.0))
        self.assertEqual(codex["devices"], [{"label": "Mac · air", "tps": 95.0, "active": 2}])
        self.assertEqual(merged["providers"]["claude"]["display_tps"], 30.0)
        self.assertEqual(merged["providers"]["claude"]["devices"], [])
        self.assertEqual((merged["total_output_tps_60"], merged["local_total_output_tps_60"]), (30.0, 20.0))
        self.assertEqual(local["providers"]["codex"]["display_tps"], 60.0)      # the input is left alone

    def test_only_devices_generating_now_add_up(self):
        # The Mac finished a reply 7 s ago and is idle; this PC is generating: 60, not 155.
        local = perf({"codex": (60.0, self.NOW - 40, 1, 1200)})
        live, hub_now = self.remote({"codex": (95.0, 7_000.0 - 5, 0, 0)}, late=2.0)
        codex = sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]
        self.assertEqual((codex["display_tps"], codex["local_tps"]), (60.0, 60.0))
        # Nobody generating: the most recent reply's speed, wherever it ran.
        local = perf({"codex": (60.0, self.NOW - 40, 0, 0)})
        codex = sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]
        self.assertEqual(codex["display_tps"], 95.0)
        # A working device whose last reply is too old to show adds nothing.
        local = perf({"codex": (60.0, self.NOW - sync_hub.SAMPLE_AGE - 1, 1, 0)})
        live, hub_now = self.remote({"codex": (95.0, 7_000.0 - 5, 1, 600)}, late=2.0)
        codex = sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]
        self.assertEqual(codex["display_tps"], 95.0)
        # Three devices at once.
        live["mac-mini"] = {"received_at": hub_now - 1, "payload": sync_hub.live_payload(
            perf({"codex": (40.5, 7_000.0 - 3, 1, 300)}), 7_000.0, "Mac · mini")}
        local = perf({"codex": (60.0, self.NOW - 2, 1, 1200)})
        codex = sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]
        self.assertEqual(codex["display_tps"], 195.5)
        self.assertEqual(codex["local_tps"], 60.0)

    def test_both_devices_agree(self):
        """Windows folds in the Mac and the Mac folds in Windows: the same figures."""
        windows = perf({"codex": (60.0, self.NOW - 40, 1, 1200)})
        mac_now = 7_000.0
        mac = perf({"codex": (95.0, mac_now - 5, 2, 600)})
        hub_now = 50_000.0
        live = {"win-pc": {"received_at": hub_now, "payload": sync_hub.live_payload(windows, self.NOW, "PC")},
                "mac-air": {"received_at": hub_now, "payload": sync_hub.live_payload(mac, mac_now, "Mac")}}
        on_windows = sync_hub.combine(windows, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]
        on_mac = sync_hub.combine(mac, live, hub_now, "mac-air", mac_now)["providers"]["codex"]
        for key in ("display_tps", "active_sessions", "output_tps_60"):
            self.assertEqual(on_windows[key], on_mac[key], key)
        self.assertEqual((on_windows["local_tps"], on_mac["local_tps"]), (60.0, 95.0))

    def test_a_silent_device_or_an_old_reply_no_longer_counts(self):
        local = perf({"codex": (60.0, self.NOW - 40, 0, 0)})
        live, hub_now = self.remote({"codex": (95.0, 7_000.0 - 5, 1, 600)}, late=sync_hub.LIVE_FRESH + 5)
        self.assertEqual(sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]["display_tps"], 60.0)
        live, hub_now = self.remote({"codex": (95.0, 7_000.0 - sync_hub.SAMPLE_AGE + 1, 0, 0)}, late=10)
        self.assertEqual(sync_hub.combine(local, live, hub_now, "win-pc", self.NOW)["providers"]["codex"]["display_tps"], 60.0)

    def test_without_other_devices_only_the_local_fields_are_added(self):
        local = perf({"codex": (60.0, self.NOW - 4, 1, 300)})
        merged = sync_hub.combine(local, {}, self.NOW, "win-pc", self.NOW)["providers"]["codex"]
        self.assertEqual((merged["display_tps"], merged["local_tps"], merged["devices"]), (60.0, 60.0, []))

    def test_the_live_loop_speeds_up_while_anyone_works(self):
        client = mock.Mock()
        client.get_live.return_value = ({}, 1000.0)
        payloads = {"value": {"providers": {}}}
        loop = sync_hub.LiveLoop(client, "win-pc", lambda now: payloads["value"])
        self.assertTrue(loop.tick(0))
        self.assertEqual(loop.next_at, sync_hub.LIVE_IDLE)
        payloads["value"] = {"providers": {"codex": {"active": 1}}}
        loop.wake()
        self.assertTrue(loop.tick(5))
        self.assertEqual(loop.next_at, 5 + sync_hub.LIVE_ACTIVE)
        payloads["value"] = {"providers": {}}
        client.get_live.return_value = ({"mac-air": {"received_at": 999.0, "payload": {"providers": {"codex": {"active": 2}}}}}, 1000.0)
        loop.tick(loop.next_at)
        self.assertEqual(loop.next_at - 8, sync_hub.LIVE_ACTIVE)                 # the Mac is working
        client.put_live.side_effect = OSError("down")
        self.assertFalse(loop.tick(loop.next_at))
        live, hub_now = loop.view(20)
        self.assertIn("mac-air", live)
        self.assertEqual(hub_now, 1000.0 + 12)

    def test_the_live_loop_waits_out_a_cool_down(self):
        client = mock.Mock()
        client.put_live.side_effect = cooling(600)
        loop = sync_hub.LiveLoop(client, "win-pc", lambda now: {"providers": {}})
        now = 1_794_000_000.0
        self.assertFalse(loop.tick(now))
        back = now + 600 + sync_hub.COOLDOWN_MARGIN
        self.assertEqual(loop.next_at, back)
        with mock.patch.object(sync_hub.time, "time", return_value=now + 60):
            loop.wake()                                    # work starts while the hub cools: no point calling
        self.assertEqual(loop.next_at, back)
        self.assertFalse(loop.tick(now + 300))
        self.assertEqual(client.put_live.call_count, 1)
        client.put_live.side_effect = None
        client.get_live.return_value = ({}, 1000.0)
        self.assertTrue(loop.tick(back))
        with mock.patch.object(sync_hub.time, "time", return_value=back + 1):
            loop.wake()                                    # the hub is back: waking works again
        self.assertEqual(loop.next_at, 0.0)

    def test_the_tray_shows_the_shared_figure_and_its_own(self):
        from tray_app import QuotaTray
        tray = QuotaTray.__new__(QuotaTray)
        self.assertIsNone(QuotaTray.local_tps("codex", {"display_tps": 60.0}))     # no sync: no "本机" line
        self.assertEqual(QuotaTray.local_tps("codex", {"local_tps": 60.0}), 60.0)
        self.assertIsNone(QuotaTray.local_tps("gemini", {"local_tps": 60.0}))
        tray.live = mock.Mock(device="win-pc")
        tray.live.view.return_value = self.remote({"codex": (95.0, 7_000.0 - 5, 2, 600)})
        merged = tray.with_other_devices(perf({"codex": (60.0, self.NOW - 40, 1, 1200)}), self.NOW)
        self.assertEqual(merged["providers"]["codex"]["display_tps"], 155.0)       # both generating: the total
        tray.live = None
        local = perf({"codex": (60.0, self.NOW - 40, 1, 1200)})
        self.assertIs(tray.with_other_devices(local, self.NOW), local)


class LumaStatusTest(unittest.TestCase):
    """Luma Center's status file rides along in the payload while it is fresh."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = self.folder / "luma-status.json"

    def write(self, **fields):
        data = {"schema": 1, "platform": "win32", "written_at": 5000.0, "interval": 1,
                "current": {"t": 5000.0, "power": 321.5, "fans": [{"name": "CPU", "rpm": 900}]},
                "minutes": [{"t": 4980, "power": 300.0}], "label": "not passed on"}
        data.update(fields)
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_a_fresh_file_is_passed_on_without_extras(self):
        self.write()
        status = sync_hub.luma_status(5100, self.path)
        self.assertEqual(status["current"]["power"], 321.5)
        self.assertEqual(set(status), set(sync_hub.LUMA_FIELDS))

    def test_a_stale_missing_or_broken_file_is_left_out(self):
        self.write()
        self.assertIsNone(sync_hub.luma_status(5000 + sync_hub.LUMA_FRESH + 1, self.path))   # Luma stopped
        self.assertIsNone(sync_hub.luma_status(4000, self.path))                              # written in the future
        self.assertIsNone(sync_hub.luma_status(5100, self.folder / "missing.json"))
        self.path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(sync_hub.luma_status(5100, self.path))
        self.write(written_at="soon")
        self.assertIsNone(sync_hub.luma_status(5100, self.path))

    def test_an_oversized_file_is_not_read(self):
        self.write(minutes=[{"t": i, "power": 1.0} for i in range(20000)])
        self.assertGreater(self.path.stat().st_size, sync_hub.LUMA_MAX_BYTES)
        self.assertIsNone(sync_hub.luma_status(5100, self.path))

    def test_the_tray_payload_carries_it(self):
        from tray_app import QuotaTray
        self.write()
        tray = QuotaTray.__new__(QuotaTray)
        tray.snapshots = {"codex": reading(at=1000)}
        tray.usage = tray.weekly = None
        with mock.patch.object(sync_hub, "luma_path", return_value=self.path):
            self.assertEqual(tray.sync_payload(5100)["luma"]["platform"], "win32")
            self.assertNotIn("luma", tray.sync_payload(99999))


if __name__ == "__main__":
    unittest.main()
