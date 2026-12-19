"""LiveBench's coding scores and Grok 4.7's share of the best overall.

AI Stupid Level's 24 h board does not track xAI, so this column cannot use the
banner's coding score. It reads LiveBench's latest public release instead,
takes that board's weighted overall (0-100, the figure LiveBench leads with)
for every model, and shows Grok's as a share of the best one, captioned
"Grok 4.7/<best model>". The same public table has a separate Coding column.
Keep that column usable even if the Grok row or overall weights disappear.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date
from urllib.parse import urljoin, urlsplit

from model_iq import short_name, valid_score
import app_identity

SITE = "https://livebench.ai/"
ORIGIN = "https://livebench.ai"
MODEL_ID = "grok-4.7"
LABEL = "智商"
CAPTION = "Grok 4.7"
READ_SECONDS = 3 * 3600
USER_AGENT = app_identity.USER_AGENT


@dataclass
class GrokIq:
    score: float | None = None
    top_score: float | None = None    # the best overall on the same board
    top_model: str = ""
    release: str = ""
    script: str = ""          # homepage bundle path; unchanged means the release is unchanged
    fetched_at: float = 0.0
    attempted_at: float = 0.0
    error: str = ""
    synced_from: str = ""     # another device's label when its read is the one kept
    coding: dict[str, float] = field(default_factory=dict)
    coding_release: str = ""
    coding_script: str = ""
    coding_checked_at: float = 0.0
    coding_attempted_at: float | None = None
    coding_error: str = ""


def due(state: GrokIq | None, now: float) -> bool:
    """Fetch a missing local board immediately, then throttle even failed
    checks. A synced overall doesn't include the public coding board."""
    if state is None:
        return True
    last = state.coding_attempted_at
    if last is None and state.coding:
        last = state.coding_checked_at
    return last is None or now - last >= READ_SECONDS


def score_text(score: float | None) -> str:
    """Bare number, one decimal when LiveBench shows one."""
    if score is None:
        return "—"
    text = f"{score:.1f}"
    return text[:-2] if text.endswith(".0") else text


def share(state: GrokIq | None) -> float | None:
    """Grok's overall as a percentage of the best model's."""
    if state is None or state.score is None or not state.top_score:
        return None
    return min(100.0, 100.0 * state.score / state.top_score)


def column(state: GrokIq | None) -> tuple[str, str, str, str]:
    """(label, figure, caption, unit) for the spare header slot. The caption
    names only the model Grok is measured against (the denominator): with
    both names it ran past its column into the TPS one."""
    value = share(state)
    rival = short_name(state.top_model) if state is not None and state.top_model else ""
    return LABEL, "—" if value is None else f"{value:.0f}", rival, "" if value is None else "%"


def script_path(html: str) -> str | None:
    """Accept either relative or absolute URLs for the site's own bundle."""
    for path in re.findall(r"""<script\b[^>]*?\ssrc\s*=\s*["']([^"']+)["']""", html or "", re.I):
        url = urljoin(SITE, path)
        if url.startswith(SITE) and re.search(r"/(?:main|index)[.-][\w.-]+\.js$", urlsplit(url).path):
            return path
    return None


def _release_id(value: str) -> str:
    """Comparable date, including older caches with YYYY-MM-DD dates."""
    try:
        return date.fromisoformat(value).strftime("%Y%m%d")
    except (TypeError, ValueError):
        return ""


def latest_release(script: str) -> str | None:
    """Read date arrays independent of minification names and sort order."""
    arrays = re.findall(r"""\[\s*['"]20\d{6}['"](?:\s*,\s*['"]20\d{6}['"])*\s*,?\s*\]""", script or "")
    return max((_release_id(day) for array in arrays for day in re.findall(r"\d{8}", array)), default="") or None


def _rows(csv_text: str) -> csv.DictReader:
    reader = csv.DictReader(io.StringIO((csv_text or "").lstrip("\ufeff")))
    reader.fieldnames = [name.strip().lower() for name in reader.fieldnames or ()]
    return reader


def coding_scores(csv_text: str) -> dict[str, float]:
    """Only the explicit Coding column, independent of the overall weights."""
    scores = {}
    for row in _rows(csv_text):
        model = (row.get("model") or "").strip()
        score = valid_score(row.get("coding"))
        if model and score is not None:
            scores[model] = score
    return scores


def parse_row(csv_text: str, model_id: str = MODEL_ID) -> dict[str, str] | None:
    wanted = (model_id or "").strip().lower()
    for row in _rows(csv_text):
        if (row.get("model") or "").strip().lower() == wanted:
            return {key: (value or "") for key, value in row.items()}
    return None


def leader(csv_text: str, categories: dict) -> tuple[str, float] | None:
    """(model id, overall) of the highest-scoring model on the board."""
    best = None
    for row in _rows(csv_text):
        if not (row.get("model") or "").strip():
            continue
        score = overall({key: (value or "") for key, value in row.items()}, categories)
        if score is not None and (best is None or score > best[1]):
            best = ((row.get("model") or "").strip(), score)
    return best


def overall(row: dict[str, str], categories: dict) -> float | None:
    """LiveBench overall: weighted mean of the suites that have a score.
    A named weight is used as given; every other suite counts once.
    A blank cell is left out of both the total and the weight."""
    if not isinstance(categories, dict):
        return None
    weights = categories.get("_overall_weights")
    if not isinstance(weights, dict):
        weights = {}
    total = weight = 0.0
    found = False
    for category, columns in categories.items():
        if not isinstance(category, str) or category.startswith("_") or not isinstance(columns, list):
            continue
        values = []
        for name in columns:
            raw = row.get(str(name), row.get(str(name).lower(), ""))
            if raw is None or str(raw).strip() == "":
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                values.append(value)
        if not values:
            continue
        try:
            gain = float(weights.get(category, 1.0))
        except (TypeError, ValueError):
            gain = 1.0
        if not math.isfinite(gain) or gain <= 0:
            continue
        total += gain * (sum(values) / len(values))
        weight += gain
        found = True
    if not found or weight <= 0:
        return None
    return total / weight


def _get(url: str, timeout: float = 15.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(2_000_000).decode("utf-8", "replace")


def read(state: GrokIq, now: float, get=None) -> GrokIq:
    """One public table, two independent last-good results. Never stamp a
    cached release as current when discovery of the new bundle fails."""
    get = get or _get
    state.attempted_at = state.coding_attempted_at = now
    same_board = False
    try:
        path = script_path(get(SITE))
        if not path:
            raise ValueError("no bundle")
        current = max(_release_id(state.release), _release_id(state.coding_release))
        if path == state.coding_script and state.coding and state.coding_release == current and current:
            same_board = True
            state.coding_checked_at, state.coding_error = now, ""
            if (path == state.script and _release_id(state.release) == current
                    and state.score is not None and state.top_score):
                state.error = ""
                return state
            release = current       # e.g. retry last time's missing overall weights
        else:
            release = latest_release(get(urljoin(SITE, path)))
            if not release or release < current:
                raise ValueError("missing or older release")
        base = f"{ORIGIN}/data/{release}"
        table = get(f"{base}/table.csv")
        scores = coding_scores(table)
    except Exception as error:
        state.error = f"读取失败：{type(error).__name__}"
        if not same_board:
            state.coding_error = state.error
        return state

    if scores:
        state.coding = scores
        state.coding_release, state.coding_script = release, path
        state.coding_checked_at, state.coding_error = now, ""
    elif not same_board:
        state.coding_error = "LiveBench 暂无可用的编程分"

    try:
        row = parse_row(table)
        if row is None:
            raise ValueError("model missing")
        categories = json.loads(get(f"{base}/categories.json"))
        score = overall(row, categories)
        top = leader(table, categories)
        if score is None or top is None or top[1] <= 0:
            raise ValueError("no score")
    except Exception as error:
        state.error = f"读取失败：{type(error).__name__}"
        return state
    state.score = score
    state.top_model, state.top_score = top
    state.release = release
    state.script = path
    state.fetched_at = now
    state.error = state.synced_from = ""
    return state


SHARED = ("score", "top_score", "top_model", "release", "fetched_at")


def export(state: GrokIq | None) -> dict | None:
    """The last LiveBench result for the other devices (sync_hub)."""
    if state is None or state.score is None or not state.top_score or not state.fetched_at:
        return None
    return {name: getattr(state, name) for name in SHARED}


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def adopt(state: GrokIq, shared, source: str) -> bool:
    """Take another device's result (see export) when it was read later
    than the one here; True when taken."""
    if not isinstance(shared, dict):
        return False
    fetched, score, top = (_number(shared.get(name)) for name in ("fetched_at", "score", "top_score"))
    if fetched is None or fetched <= state.fetched_at or score is None or not top or top <= 0:
        return False
    if _release_id(shared.get("release")) < _release_id(state.release):
        return False
    state.score, state.top_score, state.fetched_at = score, top, fetched
    state.top_model, state.release = str(shared.get("top_model") or ""), str(shared.get("release") or "")
    state.synced_from = source
    return True


def load_state(path) -> GrokIq:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return GrokIq()
        state = GrokIq(**{key: value for key, value in data.items() if key in GrokIq.__dataclass_fields__})
        cached = state.coding if isinstance(state.coding, dict) else {}
        state.coding = {k.strip(): score for k, v in cached.items()
                        if k.strip() and (score := valid_score(v)) is not None}
        state.coding_release = _release_id(state.coding_release)
        state.coding_checked_at = _number(state.coding_checked_at) or 0.0
        state.coding_attempted_at = _number(state.coding_attempted_at)
        return state
    except (OSError, ValueError, TypeError, AttributeError):
        return GrokIq()


def save_state(path, state: GrokIq) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(state), ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
