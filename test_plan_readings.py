"""Reset headings and compact projections on the two desktop panels."""
from dataclasses import replace
from datetime import datetime
import unittest
from unittest.mock import Mock, patch

import agent_panel as panel
import mac_engine
from forecast import Forecast, reset_distance
from quota_charts import _short_exhaustion, panel_windows, reset_plan
from quota_sources import QuotaSnapshot


# Local wall time so midnight is the same boundary in every test environment.
NOW = int(datetime(2026, 12, 31, 23, 30).timestamp())
DUE = NOW + 3600
WEEK = QuotaSnapshot("codex", "Codex", 10080, 40, 60, DUE, NOW, False, None)
BOTH = QuotaSnapshot("codex", "Codex", 300, 70, 30, DUE, NOW, False, None, 10080, 80, 20, DUE)


def runs_out(seconds):
    return Forecast("danger", "", exhausts_at=NOW + seconds, before_reset=True)


def card(item, *projections):
    # The input windows have already been clamped to the announced deadline.
    windows = panel_windows(item, NOW)
    history = Mock()
    history.forecast_for.side_effect = projections
    plan = reset_plan(item, windows, DUE, NOW, history if projections else None, None)
    return panel.PanelModel("codex", "C", "Codex", "在工作",
                            tuple((reset_distance(w[2], NOW), w[1], "") for w in windows), 41.4, (),
                            quota_names=tuple(w[0] for w in windows), quota_resets=tuple(w[2] for w in windows),
                            quota_minutes=tuple(w[3] for w in windows), quota_plan=plan,
                            forecast="预计剩余 10%", local_tps=41.1)


def render(scene, scale):
    """Record text with its actual glyph bounds and ink, including cached headings."""
    for cached in (panel.background, panel._slices, panel._background):
        cached.cache_clear()
    words = {}
    original = panel.ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kw):
        box = draw.textbbox(xy, text, font=kw.get("font"), anchor=kw.get("anchor"))
        words.setdefault(text, []).append((box, kw.get("fill")))
        return original(draw, xy, text, *args, **kw)

    with patch.object(panel.ImageDraw.ImageDraw, "text", record), patch("time.time", return_value=NOW):
        scene.render(scale)
    return words


class PlanReadingTests(unittest.TestCase):
    def test_mac_duration_uses_the_forecast_instant_only_for_early_depletion(self):
        for projection, expected in ((runs_out(1200), NOW + 1200), (runs_out(3600), None),
                                     (Forecast("unknown", ""), None), (Forecast("idle", "", 0), None)):
            view = mac_engine.panel_view(card(WEEK, projection), NOW)
            self.assertEqual(view["columns"][0].get("exhausts_at"), expected)
            self.assertEqual(view["columns"][0]["reset_at"], DUE)
            self.assertEqual(view["columns"][0]["lasts_until_reset"], projection.tone == "idle")
        unknown = mac_engine.panel_view(card(WEEK), NOW)["columns"][0]
        self.assertIsNone(unknown["exhausts_at"])
        self.assertFalse(unknown["lasts_until_reset"])

    def test_gear_reserves_the_same_slot_with_or_without_a_plan(self):
        base = replace(card(WEEK), intel_note="AA 智能", status="11 个在工作",
                       today_tokens=86400000, today_cost=76.7)
        for model in (base, replace(base, provider="mimo", title="Xiaomi MiMo", quota_plan=None,
                                    today_used=1234, plan_tokens=638000)):
            for scale in (1, 1.25, 1.5, 2):
                scene = panel.Scene()
                scene.set_model(model, 0)
                words = render(scene, scale)
                x, y = panel.gear_center(model, scene.field.value)
                status = words[model.status][0][0]
                self.assertLess(status[2], (x - panel.GEAR_HIT) * scale)
                self.assertLessEqual(abs((status[1]+status[3])/2 - y*scale), 3*scale)
                self.assertLess(words[model.tokens_text][0][0][2], status[0])
                self.assertFalse(scene.over_gear((x, panel.METER_TOP + panel.header_offset(model) + 6)))
                self.assertFalse(panel.over_banner(model, (x, y-panel.GEAR_HIT)))
                scene.step(1, (x,y), True, False)
                self.assertEqual(scene.step(1.1, (x,y), False, False), [("settings",)])

    def test_earlier_short_reset_and_idle_week_keep_separate_headings(self):
        model = card(replace(BOTH, resets_at=NOW + 1200), Forecast("idle", "", 0), Forecast("idle", "", 0.01))
        view = mac_engine.panel_view(model, NOW)
        self.assertFalse(view["shared_reset"])
        columns = view["columns"]
        self.assertEqual([c["plan_label"] for c in columns], ["5h · 23:50 重置", "明天 00:30 前重置"])
        self.assertEqual([c["estimate_short"] for c in columns], ["", ""])
        self.assertEqual([c["estimate"] for c in columns], ["重置时约剩 30%", "重置时约剩 20%"])
        self.assertEqual(view["forecast"], "")
        scene = panel.Scene()
        scene.set_model(model, 0)
        words = render(scene, 1)
        self.assertIn("20分钟", words)
        self.assertIn("1小时", words)
        self.assertNotIn(model.quota_plan.notice, words)
        self.assertIn(model.forecast, words)
        self.assertFalse(any("届时约剩" in word for word in words))

    def test_only_the_earliest_runout_is_highlighted_across_midnight(self):
        model = card(BOTH, runs_out(2400), runs_out(1200))
        view = mac_engine.panel_view(model, NOW)
        self.assertTrue(view["shared_reset"])
        self.assertEqual([c["exhausts_at"] for c in view["columns"]], [NOW + 2400, NOW + 1200])
        short, week = view["columns"]
        self.assertEqual((short["estimate_short"], short["estimate"]), ("约 00:10 用完", "预计明天 00:10 用完"))
        self.assertEqual(week["estimate_short"], "约 23:50 用完")
        self.assertEqual((short["estimate_first"], week["estimate_first"]), (False, True))
        scene = panel.Scene()
        scene.set_model(model, 0)
        for scale in (1, 1.25, 1.5, 2):
            words = render(scene, scale)
            self.assertNotIn(short["estimate_short"], words)
            self.assertNotIn(week["estimate_short"], words)
            self.assertIn(model.forecast, words)
            self.assertEqual(len(words["1小时"]), 2)
            for i, (box, _) in enumerate(words["1小时"]):
                self.assertLess(box[2], model.columns()[i+1][0] * scale)

    def test_a_runout_names_its_day_only_when_it_is_not_today(self):
        for end, reset, text in ((1200, 3 * 86400, "约 23:50 用完"), (1200, 3600, "约 23:50 用完"),
                                 (2400, 3600, "约 00:10 用完"), (2400, 3 * 86400, "明天 00:10 左右用完")):
            with self.subTest(end=end, reset=reset):
                self.assertEqual(_short_exhaustion(NOW + end, NOW + reset, NOW), text)

    def test_stale_or_unaffected_week_retains_ordinary_countdown(self):
        for item in (replace(WEEK, stale=True), replace(WEEK, resets_at=NOW + 1200)):
            model = card(item)
            view = mac_engine.panel_view(model, NOW, item)
            self.assertIsNone(model.quota_plan)
            self.assertNotIn("plan_label", view["columns"][0])
            self.assertEqual(view["forecast"], "" if item.stale else model.forecast)
            scene = panel.Scene()
            scene.set_model(model, 0)
            self.assertIn(reset_distance(item.resets_at, NOW), render(scene, 1))

    def test_windows_compares_rounded_tps_even_while_the_counter_is_animating(self):
        model = card(WEEK)
        scene = panel.Scene()
        scene.set_model(model, 0)
        self.assertFalse(any("本机" in word for word in render(scene, 1)))
        scene.set_model(replace(model, local_tps=40.4), 1)
        self.assertIn("本机 40", render(scene, 1))

    def test_windows_announced_week_uses_the_original_long_meter(self):
        # Same numbers as an ordinary weekly meter: 93% left with 5d 2h to go.
        reset = NOW + 122 * 3600
        model = replace(card(WEEK), quota=(("5天2小时", 93, ""),), quota_resets=(reset,),
                        quota_tones=("scheduled",), reset_announced=True, announced_slots=(0,))
        ordinary = replace(model, quota_plan=None, quota_tones=("",), reset_announced=False, announced_slots=())
        self.assertEqual(panel.field_top(model), panel.field_top(ordinary))
        for scale in (1, 1.25, 1.5, 2):
            with self.subTest(scale=scale), patch("time.time", return_value=NOW):
                scene = panel.Scene()
                scene.set_model(model, 0)
                scene.meters[0].value = 93
                words = render(scene, scale)
                self.assertEqual(len(words["5天2小时"]), 1)
                self.assertEqual(words["5天2小时"][0][1], panel.RESET_GOLD)
                self.assertNotIn(model.quota_plan.notice, words)
                self.assertNotIn("剩余", words)
                self.assertIn(model.forecast, words)
                ((box, ink),) = words["宽裕 20%"]
                self.assertEqual(ink, panel.SPARE)
                (left, right), (tps, _) = model.columns()
                self.assertEqual(right, tps - 16)
                base = round(panel.MARGIN * scale)
                self.assertAlmostEqual(box[0], base + left * scale, delta=1)
                self.assertLess(box[2], base + right * scale)
                self.assertGreater(box[1], base + (panel.METER_TOP + panel.BAR_MID + panel.BAR_H / 2) * scale)
                self.assertLess(box[3], base + (panel.chart_top(model) - 4) * scale)
                frame = scene.render(scale)
                mid = round(base + left * scale) + round(round((right - left) * scale) * panel.PACE_EVEN)
                y = int(base + (panel.METER_TOP + panel.BAR_MID) * scale)
                self.assertEqual(frame.getpixel((mid, y)), panel.TEXT)
                self.assertEqual(frame.getpixel((mid - round(4 * scale), y)), panel.RESET_GOLD)
                self.assertEqual(frame.getpixel((mid + round(4 * scale), y)), panel.SPARE)
                gear = panel.gear_center(model, scene.field.value)
                scene.step(1, gear, True, False)
                self.assertIn(("settings",), scene.step(1.1, gear, False, False))
                # Same text with an expired announcement must evict the gold cached header.
                gold_header = scene.model.render_header(scale)
                scene.set_model(ordinary, 2)
                self.assertNotEqual(gold_header, scene.model.render_header(scale))
                self.assertEqual(render(scene, scale)["5天2小时"][0][1], panel.MUTED_TEXT)

    def test_automatic_meter_keeps_low_balance_and_card_exceptions(self):
        base = card(WEEK)
        scene = panel.Scene()
        for tone, text in (("low", "低额度"), ("scheduled", "接近用尽")):
            model = replace(base, quota=(("1小时", 4, text),), quota_tones=(tone,),
                            reset_announced=True, announced_slots=(0,))
            scene.set_model(model, 1)
            words = render(scene, 1)
            self.assertEqual(words[text][0][1], panel.CLAY)
            self.assertEqual(words["1小时"][0][1], panel.RESET_GOLD)
            self.assertFalse(any(w.startswith(("宽裕", "超前")) for w in words))
        for item in (replace(base, provider="claude"), replace(base, quota_tags=("重置卡",))):
            scene.set_model(item, 2)
            self.assertEqual(scene.model.quota_plan, base.quota_plan)
        # Windows drawing must not mutate what the native Mac panel receives.
        self.assertEqual(mac_engine.panel_view(base, NOW)["quota_reset"], base.quota_plan.notice)
