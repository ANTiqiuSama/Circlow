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
        tray.grok_iq = SimpleNamespace(coding={"gpt-6.3-astra": 88.6, "gemini-4-carbon": 83.3},
                                     coding_release="20261216", coding_checked_at=self.now)
        tray.aa_state = aa_iq.AAState(rows=[dict(slug="gpt-6-3-astra", name="GPT-6.3 Astra (Max)",
                                                  provider="OpenAI", intelligence=61, coding=None)], fetched_at=self.now)
        tray.aa_lock = threading.Lock()
        tray.aa_saved = True
        tray.aa_wake = threading.Event()

    def test_asl_sync_and_old_livebench_cache_cannot_replace_aa(self):
        tray = self.tray
        scores, source = tray.panel_intel(self.now, ["gpt-6.2-astra"])
        self.assertEqual((source, scores[0]), ("AA 智能", ("GPT-6.3 Astra", "61", "ok", False)))
        new = model_iq.ModelScore("new", "gpt-6.3-astra", "openai", 96)
        self.assertTrue(model_iq.adopt(tray.iq_state, {"fetched_at": self.now+2, "models": [vars(self.asl), vars(new)]}, "Win"))
        self.assertEqual(tray.panel_intel(self.now+3), (scores, source))
        self.assertEqual(tray.panel_intel(self.now+90000)[1], "AA 智能 · 旧")
        self.assertTrue(tray.panel_intel(self.now, ["gpt-6.3-astra"])[0][0][3])
        self.assertFalse(tray.panel_intel(self.now, ["gpt-6.2-astra"])[0][0][3])

    def test_no_substitution_when_aa_is_absent_or_lacks_intelligence(self):
        tray = self.tray
        with patch.dict(os.environ, {aa_iq.ENV_KEY: ""}):
            tray.aa_state.rows[0].update(intelligence=None, coding=91)
            self.assertEqual(tray.panel_intel(self.now), ((), "暂无 AA 智能指数"))
            tray.aa_state.rows.clear()
            self.assertEqual(tray.panel_intel(self.now), ((), "AA 读取中"))
            tray.aa_saved = False
            self.assertEqual(tray.panel_intel(self.now), ((), "设置 AA API Key"))
            tray.aa_state.error = "test"
            self.assertEqual(tray.panel_intel(self.now), ((), "AA 读取失败"))
            self.assertEqual(aa_iq.grok_column(tray.aa_state, self.now), ())

    def test_raw_intelligence_and_numeric_tie_break_leave_out_the_reasoning_mode(self):
        state = self.tray.aa_state
        for version, score in [("6.4", 60.9), ("6.10", 61), ("6.11", 60.99)]:
            state.rows.append(dict(state.rows[0], slug="gpt-" + version, name=f"GPT-{version} Astra (Max)", intelligence=score))
        state.rows.append(dict(slug="grok-4-7", name="Grok 4.7 (Xhigh)", provider="SpaceXAI", intelligence=34))
        self.assertEqual(aa_iq.panel(state, self.now)[0][0][:2], ("GPT-6.10 Astra", "61"))
        column = aa_iq.grok_column(state, self.now)
        self.assertEqual(column, ("AA 智能", "34", "Grok 4.7", ""))
        self.assertEqual(agent_panel.score_title(column), "Grok 4.7")
        self.assertEqual(agent_panel.score_title(aa_iq.grok_column(state, self.now + 90000)), "Grok 4.7 · 旧")
        model = agent_panel.PanelModel("grok", "X", "Grok", "空闲", (("5天11小时", 78, ""),), 0, (), column_iq=column)
        extra = mac_engine.panel_view(model, self.now)["extra"]
        self.assertEqual((extra["label"], extra["name"], extra["glyph"], extra["value"]),
                         ("Grok 4.7", "AA 智能 · Grok 4.7", "scores", "34"))

    def test_one_aa_row_and_hit_targets_at_four_dpis(self):
        tray = self.tray
        scores, source = tray.panel_intel(self.now)
        model = agent_panel.PanelModel("codex", "C", "Codex", "空闲", (), 0, (), banner="Codex 12/20 08:00 前重置",
                                       banner_alert="官方预告", intel=scores, intel_note=source)
        self.assertEqual(agent_panel.header_offset(model), 56)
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
            self.assertNotIn("LiveBench", texts)
            for value, times in (("AA 智能", 0), ("61", 1)):                # a glyph stands for the source
                self.assertEqual(texts.count(value), times, (value, scale))
        for offset in (0, 24):
            point = (150, agent_panel.PAD + 8 + offset)
            scene.step(1+offset, point, True, False)
            self.assertIn(("settings", "iq"), scene.step(1.02+offset, point, False, False))
        native = mac_engine.panel_view(model, self.now, intel=mac_engine.usable_intel(tray, model, self.now))
        self.assertEqual((native["intel"][0]["score"], native["intel_note"]), ("61", "AA 智能"))
        with patch("time.time", return_value=self.now):
            status = mac_engine.iq_view(tray)
        self.assertEqual(status["aa_models"][0]["score"], "— / 61")
        self.assertNotIn("LiveBench", status["info"])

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
