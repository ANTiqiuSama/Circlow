"""Artificial Analysis Data API v2, for the user's own devices.

One paginated read supplies both rankings. Cache only the fields needed for
display, locally; no API key, device sync or mixing different indices.
https://artificialanalysis.ai/data-api/docs/reference
"""
from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Callable

import app_identity
import model_iq
from model_iq import ModelScore, valid_score

SITE = "https://artificialanalysis.ai/"
SIGNUP = SITE + "api-key-management-redirect"
API_URL = SITE + "api/v2/language/models/free"
ENV_KEY = "CIRCLOW_AA_KEY"
READ_SECONDS = 6 * 3600
DAILY_LIMIT = 100
MAX_PAGES = 20
METRICS = ("coding", "intelligence")


@dataclass
class AAState:
    rows: list[dict] = field(default_factory=list)
    fetched_at: float = 0.0
    attempted_at: float = 0.0
    error: str = ""
    version: float | None = None
    retry_at: float = 0.0
    calls: list[float] = field(default_factory=list)

    def scores(self, metric: str = "coding") -> list[ModelScore]:
        """Never substitute the overall index for a missing coding score."""
        if metric not in METRICS:
            raise ValueError("unknown AA index")
        result = []
        for row in self.rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in ("slug", "name")):
                continue
            score = valid_score(row.get(metric))
            if score is not None:
                result.append(ModelScore(row["slug"], row["name"], str(row.get("provider") or ""), score))
        return sorted(result, key=lambda item: -item.score)


def due(state: AAState, now: float) -> bool:
    if state.retry_at:
        return now >= state.retry_at
    last = max(state.attempted_at, state.fetched_at)
    return not last or now - last >= READ_SECONDS


def _panel_name(model: ModelScore) -> str:
    # The full reasoning effort is available in settings.
    return re.sub(r" \([^()]*\)$", "", model.short)


def _latest_grok(state: AAState, scores: list[ModelScore]) -> ModelScore | None:
    """Latest dated Grok with an Intelligence Index, then version and best effort."""
    releases = {r["slug"]: r.get("release_date") for r in state.rows
                if isinstance(r, dict) and isinstance(r.get("slug"), str)}

    def order(item: ModelScore):
        try:
            released = date.fromisoformat(str(releases.get(item.id) or "")[:10])
        except ValueError:
            released = date.min
        return released, model_iq.family_version(item.name)[1], item.score

    candidates = (item for item in scores if model_iq.maker(item) == "xai"
                  and re.match(r"grok\b", item.short, re.I))
    return max(candidates, key=order, default=None)


def panel(state: AAState | None, now: float, makers: set[str] | None = None,
          limit: int = model_iq.HOVER_MAX, *, running: list[str] | None = None,
          include_latest_grok: bool = False) -> tuple[tuple, str]:
    """One score per maker. A missing Intelligence Index is never replaced by Coding."""
    if not state:
        return (), ""
    scores = state.scores("intelligence")
    label = "AA 智能"
    if state.fetched_at and now - state.fetched_at >= model_iq.STALE_SECONDS:
        label += " · 旧"
    grok = None
    if include_latest_grok and (makers is None or "xai" in makers):
        grok = _latest_grok(state, scores)
        if grok:
            scores = [item for item in scores if model_iq.maker(item) != "xai"]
    best = model_iq.ranked(scores, running, makers, limit)
    if grok:
        # A running client can report the base name without the reasoning effort.
        base = replace(grok, name=_panel_name(grok))
        active = any(model_iq.match(local, [grok, base]) for local in running or ())
        best.append((grok, active))
    return tuple((_panel_name(m), model_iq.score_text(m, decimal=True), "ok", active)
                 for m, active in best), label if best else ""


def grok_column(state: AAState | None, now: float) -> tuple:
    """Use the same raw index and name as the score row."""
    scores, label = panel(state, now, {"xai"}, 1)
    if not scores:
        return ()
    name, value, *_ = scores[0]
    return label, value, name, ""


def table(state: AAState, limit: int = 20) -> list[dict]:
    """Display both indices for each identical slug, including missing fields."""
    intelligence = {s.id: s for s in state.scores("intelligence")}
    coding = {s.id: s for s in state.scores("coding")}
    def text(item):
        return model_iq.score_text(item, decimal=True) if item else "—"
    result = []
    for slug in list(dict.fromkeys([*intelligence, *coding]))[:limit]:
        item = intelligence.get(slug) or coding[slug]
        result.append({"rank": str(len(result) + 1), "name": item.name, "vendor": item.provider,
                       "score": text(coding.get(slug)) + " / " + text(intelligence.get(slug))})
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _request(key: str, page: int) -> dict:
    req = urllib.request.Request(f"{API_URL}?page={page}", headers={
        "User-Agent": app_identity.USER_AGENT, "Accept": "application/json"})
    req.add_unredirected_header("X-Api-Key", key)
    with urllib.request.build_opener(_NoRedirect()).open(req, timeout=12) as response:
        return json.loads(response.read(4_000_000))


def _rows(payload: dict) -> list[dict]:
    """Keep the official name including its reasoning mode and its exact slug."""
    result = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            raise ValueError("unexpected model")
        creator = item.get("model_creator") or {}
        values = item.get("evaluations") or {}
        row = {"slug": (item.get("slug") or "").strip(), "name": (item.get("name") or "").strip(),
               "provider": (creator.get("name") or "").strip(), "release_date": item.get("release_date") or ""}
        if not row["slug"] or not row["name"]:
            raise ValueError("missing model identity")
        for metric in METRICS:
            row[metric] = valid_score(values.get(f"artificial_analysis_{metric}_index"))
        if any(row[m] is not None for m in METRICS):
            result.append(row)
    return result


def _board(state: AAState, key: str, now: float, get: Callable) -> tuple[list[dict], float | None]:
    rows = []
    for page in range(1, MAX_PAGES + 1):
        state.calls.append(now)
        payload = get(key, page)
        meta, data = payload["pagination"], payload["data"]
        count, size = meta["total_pages"], meta["page_size"]
        version = valid_score(payload.get("intelligence_index_version"))
        if (type(count) is not int or not page <= count <= MAX_PAGES or type(size) is not int or size < 1
                or meta["page"] != page or meta["has_more"] is not (page < count)
                or not isinstance(data, list) or not 0 < len(data) <= size):
            raise ValueError("inconsistent pages")
        if page == 1:
            expected = count, size, version
            remaining = DAILY_LIMIT - len(state.calls)
            if count - 1 > remaining:
                # The next attempt needs all pages, including a new first one.
                state.retry_at = state.calls[count - remaining - 1] + 86400
                raise ValueError("not enough requests for all pages")
        elif (count, size, version) != expected:
            raise ValueError("board changed during pagination")
        rows.extend(_rows(payload))
        if page == count:
            if not rows or len({r["slug"] for r in rows}) != len(rows):
                raise ValueError("empty or overlapping pages")
            return rows, version
    raise ValueError("missing final page")


def _reset(headers, now: float) -> float:
    """AA uses a 24 h window starting with the first request, not UTC midnight."""
    for name, base in (("Retry-After", now), ("X-RateLimit-Reset", 0)):
        try:
            stamp = base + float((headers or {}).get(name))
            if now < stamp <= now + 86400:
                return stamp
        except (ValueError, TypeError):
            pass
    return now + 86400


def read(state: AAState, key: str, now: float, get: Callable[[str, int], dict] | None = None) -> AAState:
    """Only replace a complete snapshot with another complete snapshot."""
    if not key.strip():
        state.error = "请先填写 AA API Key"
        return state
    if now < state.retry_at or (not state.retry_at and state.attempted_at and now - state.attempted_at < 30):
        return state
    state.calls = [t for t in state.calls if now - 86400 < t <= now]
    state.attempted_at, state.retry_at = now, 0.0
    if len(state.calls) >= DAILY_LIMIT:
        state.retry_at = state.calls[0] + 86400
        state.error = "AA 本机 24 小时请求上限已达"
        return state
    try:
        rows, version = _board(state, key.strip(), now, get or _request)
    except urllib.error.HTTPError as error:
        if error.code == 429:
            state.retry_at = _reset(error.headers, now)
            state.error = "AA 请求已限流，额度恢复后自动重试"
        elif error.code in (401, 403):
            state.error = "AA API Key 无效或没有访问权限"
        else:
            state.error = f"AA 读取失败（HTTP {error.code}）"
    except Exception as error:
        state.error = "AA 剩余额度不足以读取整榜" if state.retry_at else f"AA 读取失败（{type(error).__name__}）"
    else:
        state.rows, state.version, state.fetched_at, state.error = rows, version, now, ""
    return state


def load_state(path: Path) -> AAState:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        state = AAState(**{k: v for k, v in data.items() if k in AAState.__dataclass_fields__})
        if isinstance(state.rows, list) and isinstance(state.calls, list) and all(
                math.isfinite(t) for t in (state.fetched_at, state.attempted_at, state.retry_at, *state.calls)):
            return state
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        pass
    return AAState()


def save_state(path: Path, state: AAState) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
