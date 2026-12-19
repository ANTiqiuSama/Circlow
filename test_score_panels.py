"""Freshness, independent board rankings, credentials and panel layout."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aa_iq
import aa_key
import agent_panel
import grok_iq
import mac_engine
import model_iq
import tray_app


class ScorePanels(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.tray = tray = tray_app.QuotaTray.__new__(tray_app.QuotaTray)
        tray.snapshots = {"codex": SimpleNamespace(error=None)}
        tray.exhausted_state = lambda _: (None, False)
        tray.update_ui = Mock()
        tray.iq_config = {}
        self.asl = model_iq.ModelScore("old", "gpt-6.2-astra", "openai", 96)
        tray.iq_state = model_iq.IqState(models=[vars(self.asl)], fetched_at=self.now-86400, synced_from="Win")
        tray.grok_iq = grok_iq.GrokIq(coding={"gpt-6.3-astra": 88.6, "gemini-4-carbon": 83.3},
                                     coding_release="20261216", coding_checked_at=self.now)
        tray.aa_state = aa_iq.AAState(rows=[dict(slug="gpt-6-3-astra", name="GPT-6.3 Astra (Max)",
                                                  provider="OpenAI", intelligence=61, coding=None)], fetched_at=self.now)
        tray.aa_lock = threading.Lock()
        tray.aa_saved = True
        tray.aa_wake = threading.Event()

    def test_stale_sync_switches_whole_board_and_new_valid_asl_takes_over(self):
        tray = self.tray
        scores, source = tray.panel_intel(self.now, ["gpt-6.2-astra"])
        self.assertEqual((source, scores[0]), ("LiveBench", ("GPT-6.3 Astra", "88.6", "ok", False)))
        self.assertEqual(model_iq.export(tray.iq_state)["models"][0]["name"], "gpt-6.2-astra")
        self.assertNotIn("coding", grok_iq.export(tray.grok_iq) or {})
        self.asl.score = None
        tray.iq_state.fetched_at = self.now
        self.assertEqual(tray.panel_intel(self.now)[1], "LiveBench")
        self.asl.score = 96
        new = model_iq.ModelScore("new", "gpt-6.3-astra", "openai", 96)
        self.assertTrue(model_iq.adopt(tray.iq_state, {"fetched_at": self.now+2, "models": [vars(self.asl), vars(new)]}, "Win"))
        self.assertEqual(tray.panel_intel(self.now+3), ((("GPT-6.3 Astra", "96", "ok", False),), ""))
        self.assertEqual(tray.panel_intel(self.now+90000)[1], "ASL · 旧")

    def test_actual_dual_rows_keep_metric_identity_and_hit_targets_at_four_dpis(self):
        tray = self.tray
        scores, source = tray.panel_intel(self.now)
        aa, label = aa_iq.panel(tray.aa_state, self.now)
        self.assertEqual((label, aa[0][:2]), ("AA 智能", ("GPT-6.3 Astra Max", "61")))
        model = agent_panel.PanelModel("codex", "C", "Codex", "空闲", (), 0, (), banner="Codex 12/20 08:00 前重置",
                                       banner_alert="官方预告", intel=scores, intel_note=source, aa_intel=aa, aa_note=label)
        self.assertEqual(agent_panel.header_offset(model), 80)
        scene = agent_panel.Scene()
        scene.set_model(model, 0)
        for scale in (1, 1.25, 1.5, 2):
            real = agent_panel.ImageDraw.ImageDraw.text
            texts = []
            def collect(draw, xy, text, *a, **kw):
                texts.append(text)
                return real(draw, xy, text, *a, **kw)
            with patch.object(agent_panel.ImageDraw.ImageDraw, "text", collect):
                scene.render(scale)
            for value in ("LiveBench", "88.6", "AA 智能", "61"):
                self.assertEqual(texts.count(value), 1, (value, scale))
        for offset in (0, 24, 48):
            point = (150, agent_panel.PAD + 8 + offset)
            scene.step(1+offset, point, True, False)
            self.assertIn(("settings", "iq"), scene.step(1.02+offset, point, False, False))
        native = mac_engine.panel_view(model, self.now, intel=mac_engine.usable_intel(tray, model, self.now))
        self.assertEqual((native["intel"][0]["score"], native["aa_intel"][0]["score"]), ("88.6", "61"))
        with patch("time.time", return_value=self.now):
            status = mac_engine.iq_view(tray)
        self.assertEqual(status["aa_models"][0]["score"], "— / 61")
        self.assertIn("GPT-6.3 Astra", status["pick"])

    def test_environment_override_does_not_require_vault_and_never_reaches_settings(self):
        with patch.dict(os.environ, {aa_iq.ENV_KEY: "unit-test-placeholder"}), \
                patch("aa_key.load", side_effect=AssertionError), patch("aa_iq.save_state"), patch("aa_iq.read") as read:
            self.tray.refresh_aa()
            read.assert_called_once()
            self.assertNotIn("unit-test-placeholder", json.dumps(self.tray.aa_status()))

    def test_saving_same_key_cannot_reset_cooldown(self):
        self.tray.aa_state.retry_at = self.now + 86400
        with patch("aa_key.load", return_value="unit-test-placeholder"), patch("aa_key.save") as save:
            self.tray.save_aa_key("unit-test-placeholder")
        save.assert_not_called()
        self.assertEqual(self.tray.aa_state.retry_at, self.now + 86400)

    def test_keychain_service_is_isolated_and_no_plaintext_file_is_created(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "platform", "darwin"), \
                patch("mimo_usage._keychain_store") as store, patch("mimo_usage._keychain_delete") as delete:
            path = Path(folder) / "key.bin"
            aa_key.save(path, "unit-test-placeholder")
            self.assertEqual(store.call_args.kwargs["service"], "com.antiqiusama.circlow.aa")
            self.assertFalse(path.exists())
            aa_key.save(path, "")
            delete.assert_called_once_with("api-key", service=aa_key.SERVICE)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_windows_dpapi_round_trip_and_clear(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "key.bin"
            aa_key.save(path, "unit-test-placeholder")
            self.assertNotIn(b"unit-test-placeholder", path.read_bytes())
            self.assertEqual(aa_key.load(path), "unit-test-placeholder")
            aa_key.save(path, "")
            self.assertFalse(path.exists())
