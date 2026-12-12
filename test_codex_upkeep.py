"""Codex upkeep: Windows shares the models its Codex offers; the Mac updates
only when another device reports one it lacks, and the default astra follows."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import codex_upkeep as cu

APPCAST = """<rss><channel>
<item><sparkle:shortVersionString>26.1209.22210</sparkle:shortVersionString>
<enclosure url="https://x/ChatGPT-26.1209.22210.zip" length="1" /></item>
<item><sparkle:shortVersionString>26.1209.32027</sparkle:shortVersionString>
<enclosure url="https://x/ChatGPT-26.1209.32027.zip" length="1" />
<sparkle:deltas><enclosure url="https://x/a.delta" /></sparkle:deltas></item>
</channel></rss>"""


def catalog(*slugs, hidden=()):
    return {"models": [{"slug": s, "visibility": "list"} for s in slugs] +
                      [{"slug": s, "visibility": "hide"} for s in hidden]}


class Home:
    def __init__(self, models=(), default="gpt-6.3-astra", local="Qwen-local"):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        (self.path / "local-mlx" / "backups").mkdir(parents=True)
        (self.path / "local-mlx" / "models.json").write_text(json.dumps({"models": [{"slug": local}]}))
        (self.path / "models_cache.json").write_text(json.dumps(catalog(*models, local)))
        (self.path / "config.toml").write_text(
            f'approval_policy = "never"\nmodel = "{default}"\nopenai_base_url = "{cu.ROUTER_URL}"\n\n'
            '[profiles.x]\nmodel = "other"\n')

    def config(self):
        return (self.path / "config.toml").read_text()


def payloads(*models, device="win", label="办公室 PC"):
    return {device: {"payload": {"label": label, "codex_models": {"models": list(models), "checked_at": 1.0}}},
            "mac": {"payload": {"label": "Mac"}}}


class Base(unittest.TestCase):
    def home(self, **kw):
        home = Home(**kw)
        self.addCleanup(home.dir.cleanup)
        return home


class HelperTests(Base):
    def test_catalog_leaves_out_hidden_and_local(self):
        self.assertEqual(cu.catalog_slugs(catalog("a", "b", "loc", hidden=("h",)), "loc"), ["a", "b"])

    def test_newest_astra_by_version(self):
        self.assertEqual(cu.newest_astra(["gpt-6-astra", "gpt-6.3-astra", "gpt-6.10-sol", "gpt-6.2-astra"]),
                         "gpt-6.3-astra")
        self.assertIsNone(cu.newest_astra(["gpt-6-sol"]))

    def test_appcast_newest_full_build(self):
        self.assertEqual(cu.parse_appcast(APPCAST), ("26.1209.32027", "https://x/ChatGPT-26.1209.32027.zip"))

    def test_default_model_only_top_level_line_changes(self):
        home = self.home()
        self.assertTrue(cu.set_default_model(home.path / "config.toml", "gpt-6.4-astra", home.path / "local-mlx/backups"))
        text = home.config()
        self.assertIn('model = "gpt-6.4-astra"', text)
        self.assertIn('[profiles.x]\nmodel = "other"', text)
        self.assertEqual(len(list((home.path / "local-mlx/backups").iterdir())), 1)
        self.assertEqual(cu.config_value(home.path / "config.toml", "openai_base_url"), cu.ROUTER_URL)

    def test_router_idle_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "router.log"
            now = time.mktime(time.strptime("2026-12-12 18:00:00", "%Y-%m-%d %H:%M:%S"))
            log.write_text("\n".join(json.dumps(e) for e in [
                {"method": "POST", "path": "/responses", "t": "12-12 17:20:00"},
                {"method": "GET", "path": "/models", "t": "12-12 17:59:00"}]))
            self.assertAlmostEqual(cu.router_log_idle_minutes(log, now), 40, delta=0.1)
            self.assertEqual(cu.router_log_idle_minutes(Path(tmp) / "none", now), float("inf"))


class ModelWatchTests(unittest.TestCase):
    def test_asks_in_background_then_shares(self):
        asked = threading.Event()

        def ask():
            asked.set()
            return ["gpt-6.3-astra"]

        watch = cu.ModelWatch(ask=ask, home=Path("/nonexistent"))
        self.assertIsNone(watch.models(time.time()))
        self.assertTrue(asked.wait(5))
        for _ in range(50):
            if watch.models(time.time()):
                break
            time.sleep(0.02)
        self.assertEqual(watch.models(time.time())["models"], ["gpt-6.3-astra"])
        self.assertGreater(watch.next_at, time.time() + cu.CHECK_EVERY - 60)


class MacUpkeepTests(Base):
    def make(self, home):
        notes = []
        upkeep = cu.MacUpkeep(home.path / "state.json", lambda t, b: notes.append((t, b)), home=home.path)
        return upkeep, notes

    def test_nothing_new_does_nothing(self):
        home = self.home(models=("gpt-6.3-astra", "gpt-6.2-sol"))
        upkeep, notes = self.make(home)
        with patch.object(upkeep, "maybe_update") as update:
            upkeep.on_sync(payloads("gpt-6.3-astra", "gpt-6.2-sol"), "mac", 1000.0)
        update.assert_not_called()
        self.assertEqual(notes, [])
        self.assertNotIn("pending", upkeep.state)

    def test_new_model_elsewhere_is_noted_once_and_waits_for_idle(self):
        home = self.home(models=("gpt-6.3-astra",))
        upkeep, notes = self.make(home)
        with patch.object(cu, "router_log_idle_minutes", return_value=5.0), \
                patch.object(threading, "Thread") as thread:
            upkeep.on_sync(payloads("gpt-6.3-astra", "gpt-6.4-astra"), "mac", 1000.0)
            upkeep.on_sync(payloads("gpt-6.3-astra", "gpt-6.4-astra"), "mac", 1120.0)
        thread.assert_not_called()
        self.assertEqual(len(notes), 1)
        self.assertIn("gpt-6.4-astra", notes[0][1])
        self.assertEqual(upkeep.state["pending"]["models"], ["gpt-6.4-astra"])
        self.assertIn("等 Codex 空闲", upkeep.view()["rows"][-1]["value"])
        self.assertTrue(json.loads((home.path / "state.json").read_text())["pending"])

    def test_idle_starts_the_update_and_handled_models_do_not_repeat(self):
        home = self.home(models=("gpt-6.3-astra",))
        upkeep, _ = self.make(home)
        with patch.object(cu, "router_log_idle_minutes", return_value=90.0), \
                patch.object(upkeep, "install_update", return_value=(True, "已是最新")), \
                patch.object(upkeep, "check_bridge", return_value=""):
            upkeep.on_sync(payloads("gpt-6.4-astra"), "mac", 1000.0)
            for _ in range(100):
                if not upkeep.busy:
                    break
                time.sleep(0.02)
        self.assertNotIn("pending", upkeep.state)
        self.assertEqual(upkeep.state["handled"], ["gpt-6.4-astra"])
        with patch.object(upkeep, "maybe_update") as update:
            upkeep.on_sync(payloads("gpt-6.4-astra"), "mac", 2000.0)
        update.assert_not_called()

    def test_default_astra_follows_the_newest_offered_here(self):
        home = self.home(models=("gpt-6.3-astra", "gpt-6.4-astra"))
        upkeep, notes = self.make(home)
        upkeep.on_sync(payloads("gpt-6.4-astra"), "mac", 1000.0)
        self.assertIn('model = "gpt-6.4-astra"', home.config())
        self.assertEqual(notes, [("Codex 默认模型", "gpt-6.3-astra → gpt-6.4-astra")])

    def test_a_non_astra_default_is_left_alone(self):
        home = self.home(models=("gpt-6.4-astra",), default="gpt-6.2-sol")
        upkeep, _ = self.make(home)
        upkeep.on_sync(payloads("gpt-6.4-astra"), "mac", 1000.0)
        self.assertIn('model = "gpt-6.2-sol"', home.config())

    def test_stale_daemon_is_updated_current_one_left_alone(self):
        import subprocess
        calls = []

        def run(cmd, timeout=0, **kw):
            calls.append(cmd[-1])
            out = json.dumps({"status": "running", "appServerVersion": version, "cliVersion": "0.177.1"})
            return subprocess.CompletedProcess(cmd, 0, out if cmd[-1] == "version" else "", "")

        home = self.home()
        upkeep = cu.MacUpkeep(home.path / "s.json", lambda t, b: None, home=home.path, run=run)
        version = "0.171.0-alpha.13.2"
        self.assertEqual(upkeep.update_daemon(), "后台服务已更新")
        self.assertEqual(calls, ["version", "update"])
        calls.clear()
        version = "0.177.3"
        self.assertEqual(upkeep.update_daemon(), "")
        self.assertEqual(calls, ["version"])

    def test_own_device_and_devices_without_models_are_ignored(self):
        home = self.home(models=("gpt-6.3-astra",))
        upkeep, notes = self.make(home)
        upkeep.on_sync(payloads("gpt-6.9-astra", device="mac"), "mac", 1000.0)
        upkeep.on_sync({"win": {"payload": {"label": "PC"}}}, "mac", 1000.0)
        self.assertEqual(notes, [])


class TraySyncTests(unittest.TestCase):
    def test_payload_carries_windows_models_and_merge_calls_upkeep(self):
        import tray_app

        class Watch:
            def models(self, now):
                return {"models": ["gpt-6.3-astra"], "checked_at": now}

        class Upkeep:
            calls = []

            def on_sync(self, payloads, me, now):
                self.calls.append(me)

        tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.snapshots, tray.codex_watch, tray.codex_upkeep = {}, Watch(), Upkeep()
        with patch.object(tray_app.model_iq, "export", return_value=None), \
                patch.object(tray_app.grok_iq, "export", return_value=None):
            payload = tray.sync_payload(5.0)
        self.assertEqual(payload["codex_models"]["models"], ["gpt-6.3-astra"])
        tray.sync = type("S", (), {"device": "mac"})()
        tray.history = tray.usage = tray.weekly = None
        with patch.object(tray_app.sync_hub, "merge_snapshots", return_value=[]), \
                patch.object(tray, "merge_synced_iq", return_value=False):
            tray.sync_merge({}, 5.0)
        self.assertEqual(Upkeep.calls, ["mac"])


if __name__ == "__main__":
    unittest.main()
