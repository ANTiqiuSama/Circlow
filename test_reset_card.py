"""Claude's dated reset card (/usage) is planned for like an announced Codex reset."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

import accounts
import cli_usage
import mac_engine
import mac_menu
import quota_sources
import reset_watch
import settings_view
from forecast import QuotaHistory
from quota_sources import QuotaSnapshot
from test_tray_logic import PanelFixture

READ = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
CARD = datetime(2026, 12, 25, 7, 59, tzinfo=timezone.utc).timestamp()      # Dec 24, 11:59 pm PT
NOW = READ.timestamp()
SHORT, WEEK = int(NOW + 2 * 3600), int(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc).timestamp())
PAGE = """  2x usage and a free reset
  As a holiday gift, you get up to 2x usage until Jan 3 at 4 pm PT, plus a limit reset{gap}to use by Dec 24 at clau.de/reset. Usage limits
  Current session · 2x
  ██████   28% used
  Resets 6:30pm (Asia/Shanghai)
  Current week (all models) · Up to 2x
  ███      13% used
  Resets Dec 27, 8pm (Asia/Shanghai)
"""


def claude(card=CARD, short=72.0, week=87.0, **fields):
    return QuotaSnapshot("claude", "Claude Code", 300, 100 - short, short, SHORT, NOW, False, None,
                         10080, 100 - week, week, WEEK, reset_card_until=card, **fields)


class CardPageTests(unittest.TestCase):
    def test_a_bare_date_runs_to_the_end_of_the_day_in_pacific_time(self):
        for gap in (" ", "\n  "):                                          # the terminal may wrap inside it
            self.assertEqual(cli_usage.parse_claude_card(PAGE.format(gap=gap), READ), CARD)
        self.assertEqual(cli_usage.parse_claude_card("a limit reset to use by Dec 24 at 5 pm PT", READ), CARD - 6 * 3600 - 59 * 60)

    def test_other_lines_are_no_card(self):
        for text in ("", "Resets Dec 27, 8pm (Asia/Shanghai)", "2x usage until Jan 3 at 4 pm PT",
                     "Fable reset to use by Dec 24", "5-hour limit reset · next reset available Dec 24",
                     "a limit reset to use by Dec 20", "a limit reset to use by Smarch 24"):
            self.assertIsNone(cli_usage.parse_claude_card(text, READ), text)

    def test_the_figures_beside_it_are_read_as_before(self):
        with patch.object(cli_usage, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz=None: READ
            parsed = cli_usage.parse_claude_usage(PAGE.format(gap=" "))
        self.assertEqual((parsed["used_percent"], parsed["secondary_used_percent"]), (28.0, 13.0))
        self.assertEqual(parsed["reset_card_until"], CARD)


class CardReadingTests(unittest.TestCase):
    def setUp(self):
        quota_sources._CLAUDE_PROBE.clear()
        self.addCleanup(quota_sources._CLAUDE_PROBE.clear)

    def test_claude_codes_own_answer_comes_before_the_page(self):
        quota_sources._CLAUDE_PROBE.update(snapshot=claude(), good=claude(), at=NOW)
        for kept, expected in ((None, CARD), (CARD - 60, CARD - 60), (0.0, 0.0)):       # unknown, held, spent
            with patch("quota_sources._read_claude_quota", return_value=claude(None)), \
                    patch("accounts.claude_card", return_value=kept):
                self.assertEqual(quota_sources.get_claude_quota().reset_card_until, expected)

    def test_the_kept_answer_names_the_unused_full_card(self):
        full = {"id": "full", "resets_left": 1, "ends_at": "2026-12-25T07:59:00+00:00", "paused": False,
                "clears": ["five_hour", "seven_day", "seven_day_overage_included"]}
        fable = dict(full, ends_at="2026-12-24T07:59:00+00:00", clears=["five_hour", "seven_day_overage_included"])

        def card(grants, owner="me", **more):
            return accounts._card({"oauthAccount": {"accountUuid": "me"}, "cachedUsageUtilization": {
                "accountUuid": owner, "utilization": {"cedar_ember": grants and {"eligible": True, "grants": grants, **more}}}})
        with patch("time.time", return_value=NOW):
            self.assertEqual(card([fable, full]), CARD)
            for spent in ([fable], [dict(full, resets_left=0)], [dict(full, paused=True)],
                          [dict(full, ends_at="2026-12-21T07:59:00+00:00")]):
                self.assertEqual(card(spent), 0.0)
            self.assertEqual(card([full], eligible=False), 0.0)
            self.assertIsNone(card(None))                       # an answer without cards
            self.assertIsNone(card([full], owner="another"))    # the account before a switch
            self.assertIsNone(accounts._card({}))

    def test_the_cache_keeps_it(self):
        saved = {"providers": [claude().to_dict()]}
        self.assertEqual(quota_sources.decode_snapshots(saved)["claude"].reset_card_until, CARD)


@patch("time.time", return_value=NOW)
class CardPlanTests(PanelFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tray.agents, self.tray.reset_outlook = [], None
        self.history = self.tray.history = QuotaHistory(Path(self.folder.name) / "card.json")
        self.tray.snapshots["claude"] = claude()

    def due(self, now=NOW):
        return reset_watch.planning_deadline(self.tray, "claude", now)

    def test_only_a_card_ending_before_a_regular_reset_counts(self, _clock):
        self.assertEqual(self.due(), CARD)
        self.assertIsNone(self.due(CARD + 1))
        for card in (None, 0.0, WEEK + 60.0):
            self.tray.snapshots["claude"] = claude(card)
            self.assertIsNone(self.due(), card)
        self.tray.snapshots["claude"] = claude()
        self.assertIsNone(reset_watch.planning_deadline(self.tray, "codex", NOW))

    def test_a_week_that_fell_back_spent_the_card(self, _clock):
        for age, used in ((7200, 30), (3600, 33), (60, 1)):
            self.history.add("claude:secondary", NOW - age, used, WEEK)
        self.assertIsNone(self.due())

    def test_both_desktops_plan_the_week_by_the_card_and_keep_the_five_hours(self, _clock):
        for compact in (True, False):                                      # Windows, Mac
            self.tray.compact_resets = compact
            model = self.tray.panel("claude")
            self.assertEqual(model.quota_resets, (SHORT, CARD))
            self.assertEqual(model.quota_tones, ("scheduled", "scheduled"))
            self.assertEqual([title for title, *_ in model.header[5]], ["2小时", "2天23小时"])
            self.assertEqual([tag for *_, tag in model.header[5]], ["", "重置卡"])
            self.assertFalse(model.quota_plan.shared)
            self.assertIn("重置卡", model.quota_plan.rows[1].hint)
            self.assertNotIn("官方预告", repr(model.quota_plan))
            wire = mac_engine.panel_view(model, NOW)
            self.assertEqual([column["reset_at"] for column in wire["columns"]], [SHORT, CARD])
            self.assertEqual([(column["plan_label"], column["tag"]) for column in wire["columns"]], [("", ""), ("", "重置卡")])
        self.assertEqual(self.tray.snapshots["claude"].secondary_resets_at, WEEK)      # the account's own time stays

    def test_both_windows_count_down_to_a_card_that_ends_before_either(self, _clock):
        soon = NOW + 3600
        self.tray.snapshots["claude"] = claude(soon)
        model = self.tray.panel("claude")
        self.assertEqual([(title, tag) for title, *_, tag in model.header[5]], [("1小时", "重置卡")] * 2)
        self.assertFalse(mac_engine.panel_view(model, NOW)["shared_reset"])

    def test_five_hours_not_started_are_not_named_after_the_card(self, _clock):
        item = replace(claude(short=100.0), resets_at=None)
        self.tray.snapshots["claude"] = item
        for compact in (True, False):                                      # Windows, Mac
            self.tray.compact_resets = compact
            model = self.tray.panel("claude")
            self.assertEqual([(title, tag) for title, *_, tag in model.header[5]], [("5 小时", ""), ("2天23小时", "重置卡")])
            self.assertEqual(model.quota_plan.notice, f"周额度 · {datetime.fromtimestamp(CARD):%m/%d %H:%M} 前重置")
            columns = mac_engine.panel_view(model, NOW)["columns"]
            self.assertEqual([column["tag"] for column in columns], ["", "重置卡"])
            self.assertIsNone(columns[0]["reset_at"])
        self.assertNotIn("重置卡", mac_menu.quota_rows(item, NOW, CARD)[0])
        self.assertEqual(settings_view.detail_quota_rows(item, NOW, CARD)[0][2], "重置尚未排定")

    def test_the_tag_stays_when_the_week_is_used_up_and_goes_with_the_card(self, _clock):
        for item, title, tag in ((claude(week=0.0), "2天23小时", "重置卡"), (claude(short=0.0), "2天23小时", "重置卡"),
                                 (claude(0.0), "5天4小时", "")):
            self.tray.snapshots["claude"] = item
            self.assertEqual(self.tray.panel("claude").header[5][-1][::3], (title, tag))

    def test_the_macs_overview_names_the_card(self, _clock):
        rows = next(s for s in mac_engine.overview_view(self.tray, NOW, 30, [], None)["sources"] if s["key"] == "claude")["rows"]
        self.assertEqual([(row["label"], row["tag"]) for row in rows], [("5 小时", ""), ("每周", "重置卡")])

    def test_menus_and_settings_name_the_card(self, _clock):
        item = self.tray.snapshots["claude"]
        self.assertIn("重置卡", mac_menu.quota_rows(item, NOW, CARD)[1])
        self.assertNotIn("重置卡", mac_menu.quota_rows(item, NOW, CARD)[0])
        self.assertEqual(settings_view.detail_quota_rows(item, NOW, CARD)[1][2].split(" · ")[0], "重置卡 2 天 23 小时内有效")
        self.assertIn("需手动使用", self.tray.reset_detail(NOW, "claude"))
        trends = settings_view.quota_trends({"claude": item}, self.history, {}, NOW, {"claude": CARD})
        self.assertEqual([t.reset for t in trends], [SHORT, CARD])

    def test_the_hint_waits_until_the_card_helps_or_is_about_to_end(self, _clock):
        self.assertEqual(self.tray.claude_card_hint(NOW), "")
        self.tray.snapshots["claude"] = claude(short=0.0)
        self.assertIn("可用重置卡恢复", self.tray.claude_card_hint(NOW))
        late = CARD - 3600
        self.tray.snapshots["claude"] = replace(claude(), updated_at=late)
        self.assertIn("到期", self.tray.claude_card_hint(late))

    def test_a_reading_that_says_nothing_keeps_the_card_and_a_spent_card_ends_it(self, _clock):
        self.assertTrue(self.tray.accept_snapshot("claude", replace(claude(None), updated_at=NOW + 1), "status line"))
        self.assertEqual(self.tray.snapshots["claude"].reset_card_until, CARD)
        self.assertTrue(self.tray.accept_snapshot("claude", replace(claude(0.0), updated_at=NOW + 2), "refresh"))
        self.assertIsNone(self.due())


if __name__ == "__main__":
    unittest.main()
