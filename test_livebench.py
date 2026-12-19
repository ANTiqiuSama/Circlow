"""Public Coding data and the independent Grok comparison, without network I/O."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urljoin

import grok_iq as lb


TABLE = ("model,coding,math\n"
         "gpt-6.3-astra,88.6,41.0\n"
         "grok-4.7,50.3,70.0\n"
         "gemini-4-neon,79.0,96.0\n")
WEIGHTS = '{"Coding": ["coding"], "Math": ["math"]}'


def pages(release="20261216", table=TABLE, weights=WEIGHTS, path=None):
    path = path or f"/static/js/main.{release}.js"
    base = f"{lb.SITE}data/{release}"
    return {lb.SITE: f"<script defer src='{path}'></script>",
            urljoin(lb.SITE, path): f"const V$ = [ '{release}', '20261014', ];",
            f"{base}/table.csv": table, f"{base}/categories.json": weights}


class LiveBenchTests(unittest.TestCase):
    def test_bundle_discovery_ignores_variable_names_and_order(self):
        self.assertEqual(lb.latest_release('x = ["20261399","20261216","20261101"]'), "20261216")
        self.assertIsNone(lb.latest_release('x="20261216"'))
        self.assertIsNone(lb.script_path('<script src="https://elsewhere.invalid/static/js/main.abc.js"></script>'))
        for path in ("./static/js/main.abc.js", "/static/js/main.def.js", "static/js/main.123.js",
                     "https://livebench.ai/static/js/main.456.js?v=12", "/assets/index-A9_z.js"):
            with self.subTest(path=path):
                state = lb.read(lb.GrokIq(), 1000, pages(path=path).__getitem__)
                self.assertEqual(state.coding_release, "20261216")
                self.assertEqual(state.coding["gpt-6.3-astra"], 88.6)
                self.assertEqual(state.coding_checked_at, 1000)
                self.assertEqual((state.coding_error, state.error), ("", ""))
                self.assertEqual(state.top_model, "gemini-4-neon")
                self.assertAlmostEqual(state.score, 60.15)

    def test_coding_ignores_other_scores_and_invalid_cells(self):
        csv = ("\ufeffmodel, Coding ,score\n a ,0,72\nb,100,81\nc,,99\nd,NaN,20\ne,Infinity,60\n"
               "f,-1,87\ng,100.01,45\nh,true,60\n,91,50\ni, 66.3 ,51\n")
        self.assertEqual(lb.coding_scores(csv), {"a": 0, "b": 100, "i": 66.3})
        self.assertEqual(lb.coding_scores("model,score\na,78\n"), {})

    def test_refresh_old_cache_once_then_check_only_homepage(self):
        site = pages()
        old = lb.GrokIq(score=50, top_score=75, fetched_at=999, attempted_at=999,
                        release="20261216", script="/static/js/main.20261216.js")
        self.assertTrue(lb.due(old, 1000))
        state = lb.read(old, 1000, site.__getitem__)
        self.assertFalse(lb.due(state, 1001))
        self.assertTrue(lb.due(state, 1000 + lb.READ_SECONDS))
        get = Mock(side_effect=site.__getitem__)
        lb.read(state, 2000, get)
        get.assert_called_once_with(lb.SITE)
        self.assertEqual((state.fetched_at, state.coding_checked_at), (1000, 2000))
        self.assertEqual(state.coding_error, "")

    def test_new_coding_available_even_when_grok_or_overall_missing(self):
        for table, weights in (("model,coding\ngpt-6.4-astra,93.5\n", WEIGHTS),
                               (TABLE, "missing"), (TABLE, "{}")):
            with self.subTest(table=table, weights=weights):
                state = lb.read(lb.GrokIq(), 1000, pages().__getitem__)
                before = lb.export(state)
                new = pages("20261220", table, weights)
                lb.read(state, 2000, new.__getitem__)
                self.assertEqual((state.coding_release, state.coding_checked_at), ("20261220", 2000))
                self.assertEqual(state.coding, lb.coding_scores(table))
                self.assertFalse(state.coding_error)
                self.assertTrue(state.error)
                self.assertEqual(lb.export(state), before)
                self.assertFalse(lb.due(state, 2010))

    def test_no_stale_downgrade_or_failed_discovery_relabelled_as_a_new_board(self):
        state = lb.read(lb.GrokIq(), 1000, pages().__getitem__)
        before = lb.export(state)
        invalid = pages("20261222")
        invalid[urljoin(lb.SITE, "/static/js/main.20261222.js")] = "no release list"
        for site in (invalid, pages("20261106"), {lb.SITE: "no script"}):
            get = Mock(side_effect=site.__getitem__)
            lb.read(state, 2000, get)
            self.assertTrue(state.coding_error)
            self.assertEqual((state.coding_release, state.coding_checked_at), ("20261216", 1000))
            self.assertEqual(lb.export(state), before)
            self.assertFalse(any("/data/" in call.args[0] for call in get.call_args_list))
        self.assertFalse(lb.adopt(state, {**before, "release": "20261106", "fetched_at": 3000}, "Win"))

    def test_empty_coding_does_not_erase_last_scores_or_block_overall(self):
        state = lb.read(lb.GrokIq(), 1000, pages().__getitem__)
        site = pages("20261223", "model,math\ngrok-4.7,66\n")
        lb.read(state, 2000, site.__getitem__)
        self.assertEqual((state.score, state.release, state.error), (66, "20261223", ""))
        self.assertEqual(state.coding, lb.coding_scores(TABLE))
        self.assertEqual((state.coding_release, state.coding_checked_at), ("20261216", 1000))
        self.assertTrue(state.coding_error)

    def test_cache_survives_restart_and_failure_backoff_without_changing_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "lb.json"
            p.write_text(json.dumps({"top_score": 75, "attempted_at": 999}), encoding="utf-8")
            state = lb.load_state(p)
            self.assertTrue(lb.due(state, 1000))
            lb.read(state, 1000, Mock(side_effect=OSError))
            lb.save_state(p, state)
            state = lb.load_state(p)
            self.assertFalse(lb.due(state, 1010))
            self.assertTrue(lb.due(state, 1000 + lb.READ_SECONDS))
            self.assertIn("OSError", state.coding_error)
            lb.read(state, 2000, pages().__getitem__)
            lb.save_state(p, state)
            self.assertEqual(lb.load_state(p), state)
            payload = lb.export(state)
            self.assertEqual(set(payload), {"score", "top_score", "top_model", "release", "fetched_at"})
            other = lb.GrokIq()
            self.assertTrue(lb.adopt(other, payload, "Mac"))
            self.assertFalse(other.coding)
            self.assertTrue(lb.due(other, 2010))
