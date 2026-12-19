import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import aa_iq
import model_iq


NOW = 1_797_000_000


def row(slug, coding, intelligence):
    return {"slug": slug, "name": slug.title() + " (High)", "model_creator": {"name": "OpenAI"},
            "evaluations": {"artificial_analysis_coding_index": coding,
                            "artificial_analysis_intelligence_index": intelligence}}


def page(*items, number=1, count=1):
    return {"pagination": {"page": number, "total_pages": count, "page_size": 2, "has_more": number < count},
            "intelligence_index_version": 5.1, "data": list(items)}


class AABoardTests(unittest.TestCase):
    def test_all_pages_retained_and_indices_rank_independently(self):
        pages = [page(row("gpt-6.2-astra", 70.32, 75), row("no-code", None, 85), count=2),
                 page(row("gpt-6.3-astra", 70.34, 74), number=2, count=2)]
        get = Mock(side_effect=pages)
        state = aa_iq.read(aa_iq.AAState(), "test-key", NOW, get)
        self.assertEqual([c.args for c in get.call_args_list], [("test-key", 1), ("test-key", 2)])
        self.assertEqual(state.version, 5.1)
        self.assertEqual([m.score for m in state.scores()], [70.34, 70.32])
        self.assertEqual([m.score for m in state.scores("intelligence")], [85, 75, 74])
        best, = model_iq.best_per_maker(state.scores())
        self.assertEqual((best.id, best.name, best.provider), ("gpt-6.3-astra", "Gpt-6.3-Astra (High)", "OpenAI"))
        self.assertFalse(aa_iq.due(state, NOW + aa_iq.READ_SECONDS - 1))
        self.assertTrue(aa_iq.due(state, NOW + aa_iq.READ_SECONDS))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "aa.json"
            aa_iq.save_state(path, state)
            self.assertNotIn("test-key", path.read_text())
            restored = aa_iq.load_state(path)
            self.assertEqual(restored, state)
            aa_iq.read(restored, "test-key", NOW + 1, get)
            self.assertEqual(get.call_count, 2)

    def test_null_and_invalid_are_not_zero_or_other_metric(self):
        state = aa_iq.read(aa_iq.AAState(), "test", NOW, Mock(return_value=page(
            row("one", True, 0), row("two", float("inf"), 101))))
        self.assertEqual(state.scores(), [])
        self.assertEqual([m.score for m in state.scores("intelligence")], [0])
        with self.assertRaises(ValueError):
            state.scores("score")

    def test_incomplete_or_overlapping_results_never_replace_last_board(self):
        item = row("new", 70, 80)
        first = page(item, row("b", 1, 2), count=2)
        last = page(row("c", 0, 0), number=2, count=2)
        for responses in ([first, OSError("test-key")], [first, first], [first, page(item, number=2, count=2)],
                          [first, {**last, "intelligence_index_version": 6}], [first, page(number=2, count=2)],
                          [page(item, count=aa_iq.MAX_PAGES + 1)], [page(row("bad", None, None))],
                          [{**first, "pagination": {**first["pagination"], "has_more": False}}]):
            with self.subTest(responses=responses):
                old = aa_iq.read(aa_iq.AAState(), "test-key", NOW, Mock(return_value=page(row("old", 10, 20))))
                get = Mock(side_effect=responses)
                aa_iq.read(old, "test-key", NOW + 60, get)
                self.assertEqual((old.fetched_at, old.scores()[0].id), (NOW, "old"))
                self.assertTrue(old.error)
                self.assertNotIn("test-key", old.error)
                self.assertEqual(get.call_count, len(responses))

    def test_rate_limit_blocks_automatic_and_manual_until_reset(self):
        for headers, wait in (({"Retry-After": "60"}, 60), ({"X-RateLimit-Reset": str(NOW + 500)}, 500),
                              ({}, 86400)):
            limited = urllib.error.HTTPError(aa_iq.API_URL, 429, "limit", headers, None)
            get = Mock(side_effect=[limited, page(row("new", 1, 2))])
            state = aa_iq.read(aa_iq.AAState(), "test", NOW, get)
            self.assertFalse(aa_iq.due(state, NOW + wait - 1))
            aa_iq.read(state, "test", NOW + wait - 1, get)
            self.assertEqual(get.call_count, 1)
            self.assertTrue(aa_iq.due(state, NOW + wait))
            aa_iq.read(state, "test", NOW + wait, get)
            self.assertEqual(state.error, "")
            self.assertEqual(state.retry_at, 0)

    def test_budget_counts_pages_and_defers_until_a_whole_read_fits(self):
        state = aa_iq.AAState(calls=[NOW - 100 + n for n in range(aa_iq.DAILY_LIMIT - 1)])
        get = Mock(return_value=page(row("first", 2, 3), row("second", 4, 5), count=2))
        aa_iq.read(state, "test", NOW, get)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(len(state.calls), aa_iq.DAILY_LIMIT)
        self.assertEqual(state.retry_at, NOW - 99 + 86400)
        self.assertEqual(state.rows, [])

    def test_official_free_endpoint_and_no_redirects_or_key_in_url(self):
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
                page(row("model", 10, 20))).encode()
            state = aa_iq.read(aa_iq.AAState(), "test-key", NOW)
            self.assertEqual(state.error, "")
            request = build.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://artificialanalysis.ai/api/v2/language/models/free?page=1")
            self.assertEqual(request.get_header("X-api-key"), "test-key")
            self.assertNotIn("X-api-key", request.headers)
            self.assertIsNone(build.call_args.args[0].redirect_request(request, None, 302, "", {}, "https://example.org/"))
