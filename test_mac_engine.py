"""The macOS engine behind the SwiftUI app: its messages and commands (mac/PROTOCOL.md)."""
import io
import json
import queue
import threading
import unittest
from types import SimpleNamespace

import agent_panel
import mac_engine


class FakeScheduler:
    def __init__(self):
        self.requests = []

    def request(self, keys, now, reason=""):
        self.requests.append((keys, reason))

    def describe(self, key, now):
        return "下次刷新约 1 分钟后（空闲）"


class FakeTray:
    def __init__(self):
        self.snapshots = {"codex": object(), "grok": object()}
        self.scheduler = FakeScheduler()
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.saved = []
        self.startup = False

    def save_preferences(self, prefs):
        self.saved.append(prefs)

    def startup_enabled(self):
        return self.startup

    def toggle_startup(self):
        self.startup = not self.startup


def icons():
    return {key: SimpleNamespace(details_visible=False, hover_open=False) for key in ("codex", "grok")}


class OutputTest(unittest.TestCase):
    def test_one_compact_json_object_per_line(self):
        stream = io.StringIO()
        output = mac_engine.Output(stream)
        self.assertTrue(output.send("notify", title="环流", body="已重置"))
        line = stream.getvalue()
        self.assertTrue(line.endswith("\n"))
        self.assertEqual(json.loads(line), {"type": "notify", "title": "环流", "body": "已重置"})
        self.assertNotIn("\\u", line)                 # Chinese stays readable

    def test_a_closed_pipe_stops_sending_quietly(self):
        class Broken(io.StringIO):
            def write(self, _text):
                raise BrokenPipeError
        output = mac_engine.Output(Broken())
        self.assertFalse(output.send("state"))
        self.assertFalse(output.send("state"))


class HelpersTest(unittest.TestCase):
    def test_clean_drops_empty_values_but_keeps_false_and_zero(self):
        cleaned = mac_engine.clean({"a": "", "b": None, "c": [], "d": {}, "e": False, "f": 0, "g": {"h": ""},
                                    "i": [{"j": None, "k": 1}], "l": float("nan")})
        self.assertEqual(cleaned, {"e": False, "f": 0, "i": [{"k": 1}]})

    def test_colours_are_hex(self):
        self.assertEqual(mac_engine.hex_rgb((116, 217, 236, 255)), "#74d9ec")
        self.assertEqual(mac_engine.hex_rgb("#ffcb80"), "#ffcb80")


class PanelTest(unittest.TestCase):
    def model(self, **changes):
        values = dict(provider="codex", letter="X", title="Codex", status="2 个在工作",
                      quota=(("2小时", 62.0, ""), ("6天", None, "")), tps=41.24, bubbles=(),
                      status_tone="live", forecast="按当前速度可用到重置", forecast_tone="ok",
                      today_tokens=1.2e9, today_cost=97.3, local_tps=5.06)
        values.update(changes)
        return agent_panel.PanelModel(**values)

    def test_columns_tps_and_status(self):
        view = mac_engine.panel_view(self.model(), 1000.0)
        first, second = view["columns"]
        self.assertEqual((first["label"], first["value"], first["unit"], first["fraction"]), ("2小时", "62", "%", 0.62))
        self.assertEqual((second["value"], second["fraction"]), ("—", None))
        self.assertTrue(first["color"].startswith("#"))
        self.assertEqual(view["tps"], {"label": "总 TPS", "value": "41.2", "unit": "tok/s", "note": "本机 5.1", "delay": ""})
        self.assertEqual(mac_engine.panel_view(self.model(tps_note="首字 1.1 秒"), 1000.0)["tps"]["delay"], "首字 1.1 秒")
        self.assertEqual(view["tone_color"], mac_engine.STATUS_COLORS["live"])
        self.assertIn("$", view["tokens"])

    def test_only_distinct_local_rates_need_a_second_number(self):
        for local, note in [(41.22, ""), (41.16, ""), (0, "本机 0.0"), (41.3, "本机 41.3")]:
            reading = mac_engine.panel_view(self.model(local_tps=local), 1000.0)["tps"]
            self.assertEqual((reading["label"], reading["value"], reading["note"]), ("总 TPS", "41.2", note))

    def test_credits_replace_the_used_up_figure(self):
        view = mac_engine.panel_view(self.model(quota=(("2小时", 0.0, "购买额度"),), quota_figures=(("58.9", "K"),),
                                                quota_tones=("paid",)), 1000.0)
        column = view["columns"][0]
        self.assertEqual((column["value"], column["unit"], column["note"], column["tone"]), ("58.9", "K", "购买额度", "paid"))

    def test_coding_scores_lead_with_the_running_model(self):
        view = mac_engine.panel_view(self.model(intel=(("GPT-5.5", "71", "ok", True), ("Opus", "69", "ok", False))), 1000.0)
        self.assertEqual([(item["name"], item["score"], item["running"]) for item in view["intel"]],
                         [("GPT-5.5", "71", True), ("Opus", "69", False)])
        self.assertNotEqual(view["intel"][0]["color"], view["intel"][1]["color"])

    def test_mimo_sends_todays_tokens_with_their_credits_as_the_note(self):
        mimo = dict(provider="mimo", letter="M", quota=(("套餐额度", 87.4, ""),), today_used=3.43e9)
        self.assertEqual(mac_engine.panel_view(self.model(**mimo, plan_tokens=12.4e6), 1000.0)["extra"],
                         {"label": "今日 token", "value": "12.4", "unit": "M", "note": "3.43B Credits"})
        self.assertEqual(mac_engine.panel_view(self.model(**mimo), 1000.0)["extra"],
                         {"label": "今日 Credits", "value": "3.43", "unit": "B", "note": ""})

    def test_gemini_has_no_tps_column(self):
        self.assertIsNone(mac_engine.panel_view(self.model(provider="gemini", letter="G"), 1000.0)["tps"])

    def test_bubbles_carry_their_source_colour(self):
        bubble = agent_panel.BubbleModel("k", "重构设置页", "编辑", "X", True, members=(("X", True), ("X", False)),
                                         waiting="asked")
        view = mac_engine.panel_view(self.model(bubbles=(bubble,)), 1000.0)
        self.assertEqual(view["bubbles"][0]["count"], 2)
        self.assertEqual(view["bubbles"][0]["waiting"], "asked")
        self.assertTrue(view["bubbles"][0]["color"].startswith("#"))

    def test_codex_reset_notice_needs_half_a_chance(self):
        low = mac_engine.panel_view(self.model(banner="Codex 重置 49%"), 1000.0)
        self.assertEqual((low["banner"], low["banner_alert"]), ("", ""))
        notice = "Codex 12/20 08:00 前重置"
        self.assertEqual(mac_engine.panel_banner(notice, "官方预告"), (notice, "官方预告"))
        high = mac_engine.panel_view(self.model(banner="Codex 重置 50%"), 1000.0)
        self.assertEqual(high["banner"], "Codex 重置 50%")
        self.assertEqual(mac_engine.panel_view(self.model(banner="Codex 重置 —"), 1000.0)["banner"], "")

    def test_old_figures_are_not_announced_but_signing_out_is(self):
        stale = SimpleNamespace(stale=True, error="读取超时")
        view = mac_engine.panel_view(self.model(forecast="显示 09:12 的读数；读取超时", forecast_tone="warn"), 1000.0, stale)
        self.assertEqual(view["forecast"], "")
        view = mac_engine.panel_view(self.model(forecast="显示 12-01 09:12 的读数；读取超时"), 1000.0)
        self.assertEqual(view["forecast"], "")
        out = SimpleNamespace(stale=True, error="RuntimeError: 未登录 Codex，可在设置 → 来源登录")
        view = mac_engine.panel_view(self.model(forecast="显示 09:12 的读数；未登录 Codex", forecast_tone="warn"), 1000.0, out)
        self.assertEqual((view["forecast"], view["forecast_tone"]), ("未登录 Codex，可在设置 → 来源登录", "warn"))
        fresh = SimpleNamespace(stale=False, error=None)
        self.assertEqual(mac_engine.panel_view(self.model(), 1000.0, fresh)["forecast"], "按当前速度可用到重置")

    def test_iq_line_keeps_the_three_best_usable_makers(self):
        import model_iq
        scores = [model_iq.ModelScore("a", "claude-opus-5.5", "anthropic", 96.0),
                  model_iq.ModelScore("b", "gpt-6.2-astra", "openai", 97.0),
                  model_iq.ModelScore("c", "claude-sonnet-5.5", "anthropic", 95.0),
                  model_iq.ModelScore("d", "gemini-4-pro", "google", 94.0),
                  model_iq.ModelScore("e", "grok-5", "xai", 90.0),
                  model_iq.ModelScore("f", "deepseek-v4", "deepseek", 99.0)]
        states = {"claude": None, "codex": "blocked", "gemini": None, "grok": None}
        signed = {"grok": "未登录 Grok，可在设置 → 来源登录"}
        tray = SimpleNamespace(
            snapshots={key: SimpleNamespace(error=signed.get(key)) for key in states},
            exhausted_state=lambda key: (states[key], ()), source_working=lambda key: False,
            aa_state=SimpleNamespace(scores=lambda metric: scores, fetched_at=0))
        model = self.model(intel=(("Opus 5.5", "96", "ok", True), ("GPT-6.2 Astra", "97", "ok", False)))
        intel = mac_engine.usable_intel(tray, model)
        # Codex waits for its reset, Grok is signed out, DeepSeek is no source here; one model per maker.
        self.assertEqual([(item["name"], item["running"]) for item in intel], [("Opus 5.5", True), ("Gemini 4 Pro", False)])
        view = mac_engine.panel_view(model, 1000.0, None, intel)
        self.assertEqual([item["name"] for item in view["intel"]], ["Opus 5.5", "Gemini 4 Pro"])
        states["codex"] = "paid"                    # bought credit: GPT can be used
        self.assertEqual([item["name"] for item in mac_engine.usable_intel(tray, model)], ["GPT-6.2 Astra", "Opus 5.5", "Gemini 4 Pro"])
        tray.snapshots["grok"].error = None         # signed in again, but fourth
        self.assertEqual(len(mac_engine.usable_intel(tray, model)), 3)
        self.assertIsNone(mac_engine.usable_intel(tray, self.model()))     # nothing read yet: tray_app's note stays

    def test_chart_carries_the_pace_forward_to_empty_or_reset(self):
        line = agent_panel.BurnSeries("5 小时", 0, ((0.0, 80.0), (3600.0, 60.0)), rate=20.0, reset_at=5400.0, letter="X")
        chart = agent_panel.BurnChart(0.0, 7200.0, 3600.0, (line,))
        series = mac_engine.chart_view(chart, 3600.0)["series"][0]
        self.assertEqual(series["points"][-1], [3600.0, 60.0])
        self.assertEqual(series["forecast"], [[3600.0, 60.0], [5400.0, 50.0]])     # stops at the reset
        self.assertEqual((series["rate"], series["reset_at"]), (20.0, 5400.0))       # for a widened view

    def test_idle_lines_have_no_forecast_and_empty_charts_none(self):
        line = agent_panel.BurnSeries("每周", 1, ((0.0, 90.0),), rate=5.0, letter="X", idle=True)
        chart = agent_panel.BurnChart(0.0, 7200.0, 3600.0, (line,))
        self.assertEqual(mac_engine.chart_view(chart, 0.0)["series"][0]["forecast"], [])
        self.assertIsNone(mac_engine.chart_view(chart, 0.0)["series"][0]["rate"])
        self.assertIsNone(mac_engine.chart_view(agent_panel.BurnChart(0.0, 1.0, 0.0, ()), 0.0))
        self.assertIsNone(mac_engine.chart_view(None, 0.0))


class WindowLengthTest(unittest.TestCase):
    """The app draws a bar's base from the reset and the window's length."""

    def test_the_panel_carries_each_windows_length(self):
        import agent_panel
        model = agent_panel.PanelModel("codex", "C", "Codex", "空闲", (("5 小时", 70.0, ""), ("每周", 40.0, "")), 0.0, (), "idle",
                                       quota_resets=(4600.0, None), quota_minutes=(300, None))
        five, week = mac_engine.panel_view(model, 1000.0)["columns"]
        self.assertEqual((five["reset_at"], five["window_seconds"]), (4600.0, 18000))
        self.assertIsNone(week["window_seconds"])


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.tray, self.icons = FakeTray(), icons()
        self.engine = mac_engine.Engine(self.tray, self.icons, mac_engine.Output(self.stream))
        self.engine.prefs = {}

    def sent(self):
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def test_an_open_panel_puts_its_source_on_the_fastest_tier(self):
        self.engine.handle({"cmd": "panel", "provider": "grok"}, 1.0)
        self.assertTrue(self.icons["grok"].details_visible)
        self.assertFalse(self.icons["codex"].details_visible)
        self.assertTrue(self.tray.wake.is_set())
        self.engine.handle({"cmd": "panel", "provider": None}, 2.0)
        self.assertFalse(self.icons["grok"].details_visible)

    def test_an_open_menu_does_too(self):
        self.engine.handle({"cmd": "menu", "provider": "codex", "open": True}, 1.0)
        self.assertTrue(self.icons["codex"].hover_open)
        self.engine.handle({"cmd": "menu", "provider": "codex", "open": False}, 1.0)
        self.assertFalse(self.icons["codex"].hover_open)

    def test_refresh_reads_only_running_sources(self):
        self.engine.handle({"cmd": "refresh", "providers": ["grok", "mimo"]}, 1.0)
        self.engine.handle({"cmd": "refresh", "providers": ["mimo"]}, 1.0)
        self.engine.handle({"cmd": "refresh", "providers": None}, 1.0)
        self.assertEqual([keys for keys, _ in self.tray.scheduler.requests], [["grok"], None])

    def test_settings_requests_are_checked(self):
        self.engine.handle({"cmd": "settings", "open": True, "page": "detail", "detail": "nope", "range": 7}, 1.0)
        self.assertEqual(self.engine.settings, {"page": "detail", "detail": None, "range": 30})
        self.engine.handle({"cmd": "settings", "open": True, "page": "overview", "range": 1440}, 1.0)
        self.assertEqual(self.engine.settings["range"], 1440)
        self.engine.handle({"cmd": "settings", "open": False}, 1.0)
        self.assertIsNone(self.engine.settings)

    def test_pin_keeps_other_choices(self):
        self.engine.handle({"cmd": "set_pin", "provider": "codex", "on": True}, 1.0)
        self.engine.handle({"cmd": "set_pin", "provider": "grok", "on": True}, 2.0)
        self.engine.handle({"cmd": "set_pin", "provider": "codex", "on": False}, 3.0)
        self.assertEqual(self.tray.saved[-1], {"pinned_icons": ["grok"]})
        self.assertEqual(self.engine.prefs["pinned_icons"], ["grok"])

    def test_template_follows_rendering_mode(self):
        import os
        from unittest.mock import patch
        from PIL import Image
        for icon in self.icons.values():
            icon.icon = Image.new("RGBA", (22, 22))
        for mode in ("color", "mono"):
            self.engine.sent_icons.clear()
            with patch.dict(os.environ, {"CIRCLOW_MENU_ICONS": mode}):
                self.engine.send_icons(1.0)
            self.assertEqual(self.sent()[-1]["template"], mode == "mono")

    def test_startup_follows_the_switch(self):
        self.engine.handle({"cmd": "set_startup", "on": True}, 1.0)
        self.engine.handle({"cmd": "set_startup", "on": True}, 1.0)
        self.assertTrue(self.tray.startup)

    def test_a_refused_change_answers_with_its_reason(self):
        import providers
        original = providers.enabled_keys
        providers.enabled_keys = lambda *args: ["codex"]
        try:
            self.engine.handle({"cmd": "set_menu_bar", "keys": ["mimo"], "id": "a"}, 1.0)
            self.engine.handle({"cmd": "set_menu_bar", "keys": ["codex"], "id": "b"}, 1.0)
        finally:
            providers.enabled_keys = original
        replies = {message["id"]: message for message in self.sent() if message["type"] == "result"}
        self.assertFalse(replies["a"]["ok"])
        self.assertTrue(replies["b"]["ok"])
        self.assertEqual(self.tray.saved, [{"menu_bar": ["codex"]}])
        self.assertEqual(self.engine.prefs["menu_bar"], ["codex"])

    def test_bubbles_merge_and_split_through_the_tray(self):
        calls = []
        self.tray.merge = lambda first, second: calls.append(("merge", first, second)) or "m1"
        self.tray.split = lambda key: calls.append(("split", key)) or ["a", "b"]
        self.engine.handle({"cmd": "merge", "first": "a", "second": "b", "id": 1}, 1.0)
        self.engine.handle({"cmd": "split", "key": "m1", "id": 2}, 1.0)
        self.assertEqual(calls, [("merge", "a", "b"), ("split", "m1")])
        self.assertEqual([m["text"] for m in self.sent() if m["type"] == "result"], ["m1", "2"])

    def test_unknown_commands_and_quit(self):
        self.engine.handle({"cmd": "fly"}, 1.0)
        self.assertFalse(self.engine.done)
        self.engine.handle({"cmd": "quit"}, 1.0)
        self.assertTrue(self.engine.done)

    def test_state_is_sent_only_when_it_changed(self):
        views = iter([{"items": [1]}, {"items": [1]}, {"items": [2]}])
        self.engine.state = lambda now: next(views)
        self.engine.send_icons = lambda now: None
        for moment in (1.0, 2.0, 3.0):
            self.engine.publish(moment)
        states = [message for message in self.sent() if message["type"] == "state"]
        self.assertEqual([message["items"] for message in states], [[1], [2]])


class ReaderTest(unittest.TestCase):
    def test_lines_become_commands_and_the_end_is_none(self):
        inbox = queue.Queue()
        mac_engine.read_commands(io.StringIO('{"cmd":"panel"}\n\nnot json\n[1]\n{"cmd":"quit"}\n'), inbox)
        self.assertEqual([inbox.get_nowait() for _ in range(3)], [{"cmd": "panel"}, {"cmd": "quit"}, None])


if __name__ == "__main__":
    unittest.main()
