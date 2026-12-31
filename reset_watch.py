"""Codex reset notices and community forecasts.

The live tray follows Will Codex Reset. Other readers remain available for
explicit comparisons. No account data is sent to the public feeds.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
import app_identity

ENABLED = (os.environ.get("CIRCLOW_RESET_WATCH") or "1").strip().lower() not in ("0", "off", "false", "no")
try:
    ALERT_PERCENT = max(1, min(100, int(os.environ.get("CIRCLOW_RESET_ALERT") or 60)))
except ValueError:
    ALERT_PERCENT = 60
POLL_SECONDS = 30 * 60           # normal cadence
POLL_SECONDS_HIGH = 10 * 60      # while a reset looks likely
STALE_SECONDS = 3 * 3600         # older forecasts are not shown as current
USER_AGENT = app_identity.USER_AGENT


@dataclass
class ResetOutlook:
    source: str
    page: str
    prob_24: int | None
    prob_48: int | None
    last_reset_at: float | None = None
    last_reset_id: str | None = None
    last_reset_text: str = ""
    promise: str = ""
    fetched_at: float = 0.0
    signal_at: float | None = None          # an official post the source scores as a reset promise
    signal_percent: int | None = None       # how strongly the source reads that post
    readings: list = field(default_factory=list)   # per source: {"source", "prob_24", "prob_48", "signal"}
    deadline: float | None = None          # localize only when presenting the announcement

    banked: bool = False                   # requires redemption, not an automatic reset
    next_round: bool = False               # a previous reset and a new promise in the same post
    signal_expires_at: float | None = None  # retires a notice without scheduling a reset

    def level(self, now: float | None = None) -> str:
        """Prioritize active announcements, then classify available estimates."""
        now = time.time() if now is None else now
        if now - self.fetched_at > STALE_SECONDS:
            return "unknown"
        if announced(self, now):
            return "watch" if self.deadline and (now >= self.deadline or self.deadline > now + 86400) else "high"
        if self.signal_at or reported(self, now):
            return "unknown"  # never re-display a cached promise floor after expiry
        if self.prob_24 is None:
            return "unknown"
        if self.prob_24 >= ALERT_PERCENT:
            return "high"
        if (self.prob_48 or 0) >= ALERT_PERCENT:
            return "watch"
        return "low"


def _when(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")[:32]).timestamp()
    except ValueError:
        # Nanosecond fractions ("…04:18:22.032775575Z") exceed fromisoformat.
        text = str(value)
        if "." in text:
            head, tail = text.split(".", 1)
            zone = "+00:00" if tail.endswith("Z") else ""
            try:
                return datetime.fromisoformat(head + "." + tail.rstrip("Z")[:6] + zone).timestamp()
            except ValueError:
                return None
        return None


def _percent(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(round(max(0.0, min(100.0, number))))


def parse_willreset(data: dict) -> ResetOutlook:
    promise = str(data.get("promise_quote") or "") if data.get("promise_active") else ""
    return ResetOutlook("willreset.com", "https://willreset.com/", _percent(data.get("prob_24")), _percent(data.get("prob_48")),
                        _when(data.get("last_reset_at")), str(data.get("last_reset_id") or "") or None,
                        str(data.get("last_reset_text") or "")[:80], promise[:80])


def _classify_post(outlook: ResetOutlook, text: str, scope: str = "") -> None:
    outlook.banked = bool(re.search(r"\bbanked\b|\breset (?:card|credit)s?\b", f"{text} {scope}", re.I))
    outlook.next_round = bool(re.search(r"\breset again\b|\banother reset\b", text, re.I))


def parse_codex_reset(data: dict) -> ResetOutlook:
    detail = data.get("reset_outlook") or {}
    probabilities = data.get("probabilities") or detail.get("probabilities") or {}
    hint = data.get("tease_signal") or {}
    quote = ((hint.get("post") or {}).get("quote") or "") if hint else ""
    last = data.get("last_reset_at")
    outlook = ResetOutlook("codex-reset.com", "https://codex-reset.com/", _percent(probabilities.get("rounded_24h")),
                           _percent(probabilities.get("rounded_48h")), _when(last), str(last) if last else None, "", str(quote)[:80])
    # Its published probability is the statistical model only; an official post it
    # scores as a promise ("it's reset day today") is reported separately.
    signal = data.get("official_signal") or detail.get("display_signal") or {}
    score = signal.get("score") or data.get("signal_score") or {}
    band = signal.get("signal_type") or score.get("band")
    window = signal.get("window") or {}
    due = _when(window.get("end_at") or window.get("target_at"))
    at = _when(signal.get("at"))
    mode = data.get("mode") or detail.get("mode")
    # A dated commitment is separate from the low historical baseline.
    # Do not convert teasers, cancelled announcements or old posts into alerts.
    if (at and mode not in ("cancelled", "canceled", "reset", "confirmed")
            and (band == "promise" or (band == "dated_commitment" and due and due > at))):
        outlook.signal_at = at
        outlook.deadline = due
        outlook.signal_percent = _percent(probabilities.get("signal_percent") or
                                          probabilities.get("commitment_floor_percent") or score.get("value"))
        _classify_post(outlook, str(signal.get("summary") or ""), str(signal.get("scope") or ""))
        outlook.promise = str(signal.get("summary") or "").split("\n", 1)[0][:80] or outlook.promise
    return outlook


RADAR_NAME = "willcodexreset.com"
RADAR_PAGE = f"https://{RADAR_NAME}/"
UNDATED_LABEL = "官方重置"


def parse_willcodexreset(data: dict, now: float | None = None) -> ResetOutlook:
    data = data.get("data") or {}
    if now is None:
        now = _when(data.get("updatedAt"))
    resets = [event for event in data.get("events") or [] if event.get("kind") == "reset"]
    latest = max(resets, key=lambda event: _when(event.get("occurredAt")) or 0, default=None)
    outlook = ResetOutlook(RADAR_NAME, RADAR_PAGE, _percent(data.get("probability24h")),
                           _percent(data.get("probability48h")), _when(latest.get("occurredAt")) if latest else None,
                           str(latest.get("id")) if latest else None, str(latest.get("title") or "")[:80] if latest else "")
    # Historical posts are still in the payload after a withdrawal.
    if data.get("hasAnnouncedReset") is False:
        return outlook
    for key in ("tiboRelevantPosts", "events", "tiboPosts"):
        for event in data.get(key) or ():
            signal = event.get("forecastSignal") or {}
            if event.get("kind") != "tibo" or signal.get("stage") != "scheduled":
                continue
            at, due = _when(event.get("occurredAt")), _when(signal.get("scheduledFor"))
            if at and at > (outlook.signal_at or 0):
                # A scheduled post can just say "tomorrow". Neither the
                # horizon nor the signal's expiry gives a reset time.
                if signal.get("scheduledFor") and (not due or due <= at):
                    continue
                # A follow-up may already be expired, even at publication.
                # Validate it before replacing the still-active original.
                detail = str(event.get("detail") or "")
                candidate = replace(outlook, signal_at=at, deadline=due, promise=detail[:80],
                                    signal_expires_at=_when(event.get("signalExpiresAt")))
                _classify_post(candidate, detail, str(signal.get("scope") or ""))
                candidate.banked |= event.get("resetType") == "banked"
                candidate.next_round |= signal.get("followsReset") is True
                if pending(candidate, outlook.last_reset_at, now if now is not None else at):
                    outlook = candidate
    return outlook


WILLRESET = "https://willreset.com/api/notify"
BACKUP_OUTLOOK = "https://quotaresetwatch.com/api/v1/outlook?product=codex"
RECHECK_SECONDS = 3600


def parse_backup_outlook(data: dict, now: float) -> ResetOutlook:
    """Only take current Codex odds. Publication times and editorial
    adjustments are neither completed resets nor official deadlines."""
    forecast = next((row for row in data.get("forecasts") or ()
                     if isinstance(row, dict) and row.get("product") == "codex"), None)
    if not forecast:
        raise ValueError("missing Codex forecast")
    generated = _when(forecast.get("generatedAt"))
    if not generated or not -120 <= now - generated <= STALE_SECONDS:
        raise ValueError("outdated Codex forecast")
    short, long = forecast.get("p24"), forecast.get("p48")
    if not (type(short) in (int, float) and type(long) in (int, float) and 0 <= short <= long <= 100):
        raise ValueError("invalid Codex probabilities")
    # A signal-only forecast may have no historical intervals. Require a
    # live public announcement in that case, never an owner's guess.
    adjustment = forecast.get("adjustment") or {}
    intervals = forecast.get("intervals")
    if type(intervals) is not int or intervals < 0:
        raise ValueError("invalid Codex sample count")
    if not intervals:
        if not (adjustment.get("kind") == "official-announcement"
                and adjustment.get("target") == "completed-public-reset"
                and (adjustment.get("announcement") or {}).get("status") == "announced"
                and (_when(adjustment.get("startsAt")) or float("inf")) <= now
                and (_when(adjustment.get("endsAt")) or 0) > now):
            raise ValueError("no Codex sample or active announcement")
    return ResetOutlook("quotaresetwatch.com", "https://quotaresetwatch.com/", round(short), round(long))


@dataclass
class WillResetFeed:
    """One slot in the average. Probe the original feed again after a
    cooldown, without delaying or changing the other two readers."""
    retry_at: float = 0
    failure: str = ""

    def read(self, get: Callable[[str], dict], now: float) -> ResetOutlook:
        if now >= self.retry_at:
            try:
                data = get(WILLRESET)
                item = parse_willreset(data)
                stamp = _when(data.get("fetched_at"))
                if stamp is not None and not -120 <= now - stamp <= STALE_SECONDS:
                    raise ValueError("outdated WillReset forecast")
                if item.prob_24 is None and not item.last_reset_at:
                    raise ValueError("no WillReset forecast")
            except Exception as error:
                self.failure = f"{type(error).__name__}: {error}"
                self.retry_at = now + RECHECK_SECONDS
                logging.getLogger("Circlow").info("WillReset unavailable (%s), trying Quota Reset Watch", self.failure)
            else:
                if self.failure:
                    logging.getLogger("Circlow").info("WillReset recovered")
                self.retry_at, self.failure = 0, ""
                return item
        try:
            return parse_backup_outlook(get(BACKUP_OUTLOOK), now)
        except Exception as error:
            raise ValueError(f"{self.failure}; {BACKUP_OUTLOOK}: {error}") from error


SOURCES = ((RADAR_PAGE + "api/reset-radar", parse_willcodexreset),)
COMPARISON_SOURCES = (
    (WILLRESET, parse_willreset),
    ("https://codex-reset.com/api/forecast", parse_codex_reset),
    *SOURCES,
)
SIGNAL_SECONDS = 24 * 3600       # undated promise
CONFIRM_SECONDS = 3600           # wait for reports after the announced deadline


def _get_json(url: str, timeout: float = 10.0) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(4_000_000).decode("utf-8"))


def pending(outlook: ResetOutlook, last_reset: float | None, now: float) -> bool:
    at = outlook.signal_at
    if not at or at > now:
        return False
    if last_reset and last_reset >= at:
        # One post can confirm the preceding rollout and promise another one
        # tomorrow. Trackers can observe that first rollout a few minutes apart.
        if not (outlook.next_round and last_reset - at < 600 and outlook.deadline
                and outlook.deadline - last_reset > 3600):
            return False
    if outlook.deadline:
        return at < outlook.deadline and now < outlook.deadline + CONFIRM_SECONDS
    if outlook.signal_expires_at is not None:
        return now < outlook.signal_expires_at
    return now - at < SIGNAL_SECONDS


def effective(outlook: ResetOutlook, last_reset: float | None, now: float) -> tuple[int | None, int | None, bool]:
    """(24 h, 48 h, promised) of one source, raised to its own reading of a
    fresh official promise that no reset has followed yet."""
    p24, p48 = outlook.prob_24, outlook.prob_48
    promised = pending(outlook, last_reset, now)
    if promised and outlook.signal_percent and (not outlook.deadline or outlook.deadline > now):
        if not outlook.deadline or outlook.deadline <= now + 86400:
            p24 = max(p24 or 0, outlook.signal_percent)
        if not outlook.deadline or outlook.deadline <= now + 2 * 86400:
            p48 = max(p48 or 0, outlook.signal_percent)
    return p24, p48, promised


def combine(outlooks: list[ResetOutlook], now: float, previous: ResetOutlook | None = None) -> ResetOutlook:
    """One forecast from every source that answered: the mean of their 24 h /
    48 h figures (each raised by a fresh official promise it reports), the most
    recent reset any of them saw, and the per-source readings for display."""
    latest = max(outlooks, key=lambda o: o.last_reset_at or 0.0)
    # A feed that missed the latest reset must not resurrect the earlier promise.
    if previous and (previous.last_reset_at or 0) > (latest.last_reset_at or 0) and previous.last_reset_at <= now:
        latest = previous
    last_reset = latest.last_reset_at
    readings = []
    for outlook in outlooks:
        p24, p48, promised = effective(outlook, last_reset, now)
        readings.append({"source": outlook.source, "prob_24": p24, "prob_48": p48, "signal": promised,
                         "raw_24": outlook.prob_24, "raw_48": outlook.prob_48, "last_reset_at": outlook.last_reset_at})
    mean = lambda values: round(sum(values) / len(values)) if values else None  # noqa: E731
    p24 = mean([r["prob_24"] for r in readings if r["prob_24"] is not None])
    p48 = mean([r["prob_48"] for r in readings if r["prob_48"] is not None])
    signal = max((o for o in outlooks if pending(o, last_reset, now)),
                 key=lambda o: (o.signal_at, bool(o.deadline), o.signal_percent or 0), default=None)
    # Keep a dated notice across a partial outage, but never count cached
    # probabilities as fresh votes. A live withdrawal supersedes the cache.
    if not signal and previous and previous.deadline and pending(previous, last_reset, now):
        reporters = {r["source"] for r in previous.readings if r.get("signal")}
        if reporters and reporters.isdisjoint(o.source for o in outlooks):
            signal = previous
            readings.extend({"source": name, "signal": True, "prob_24": None, "prob_48": None}
                            for name in sorted(reporters))
    lead = signal or max(outlooks, key=lambda o: o.prob_24 or 0)
    name = outlooks[0].source if len(outlooks) == 1 else f"{len(outlooks)} 个来源"
    result = ResetOutlook(name, lead.page, p24, p48, last_reset, latest.last_reset_id, latest.last_reset_text,
                          lead.promise, now, readings=readings)
    if signal:
        result.signal_at, result.deadline = signal.signal_at, signal.deadline
        result.signal_expires_at = signal.signal_expires_at
        result.signal_percent = signal.signal_percent
        result.banked = signal.banked or any(o.banked and o.signal_at == signal.signal_at for o in outlooks)
        result.next_round = signal.next_round
        # An explicit commitment floor is not diluted by a model that missed the post.
        result.prob_24, result.prob_48, _ = effective(result, last_reset, now)
    return result


def fetch_outlook(get: Callable[[str], dict] = _get_json, now: float | None = None,
                  previous: ResetOutlook | None = None, *,
                  willreset: WillResetFeed | None = None, sources=SOURCES) -> tuple[ResetOutlook | None, list[str]]:
    """Only an explicit comparison may consult other forecasters."""
    from concurrent.futures import ThreadPoolExecutor
    now = time.time() if now is None else now
    if sources == SOURCES and previous and previous.source != RADAR_NAME:
        previous = None
    errors, answers = [], []

    def read(source):
        url, parse = source
        try:
            if url == WILLRESET:
                return url, (willreset or WillResetFeed()).read(get, now), None
            if parse is parse_willcodexreset:
                return url, parse(get(url), now), None
            return url, parse(get(url)), None
        except Exception as error:   # network, JSON or layout change: the other sources still count
            return url, None, f"{url}: {type(error).__name__}: {error}"

    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        for url, outlook, error in pool.map(read, sources):
            if error:
                errors.append(error)
            elif outlook.prob_24 is None and not outlook.last_reset_at and not pending(outlook, outlook.last_reset_at, now):
                errors.append(f"{url}: no probability")
            else:
                answers.append(outlook)
    if not answers:
        return None, errors
    return combine(answers, now, previous), errors


def load(path: Path) -> ResetOutlook | None:
    try:
        outlook = ResetOutlook(**json.loads(path.read_text(encoding="utf-8")))
        # Never flash an old aggregate deadline on startup, even offline.
        return outlook if outlook.source == RADAR_NAME and outlook.page == RADAR_PAGE else None
    except (OSError, ValueError, TypeError):
        return None


def save(path: Path, outlook: ResetOutlook) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(outlook), ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def panel_line(outlook: ResetOutlook | None, now: float) -> str:
    """Explicit announcements take precedence over the community estimate."""
    if outlook is None:
        return "Codex 重置 读取中"
    if announced(outlook, now):
        if outlook.banked:
            return "Codex 预告发放重置卡"
        if outlook.deadline:
            when = datetime.fromtimestamp(outlook.deadline).strftime("%m/%d %H:%M")
            return f"Codex {when} 前重置" if now < outlook.deadline else "Codex 重置等待确认"
        return "Codex 已预告，时间待定"
    if reported(outlook, now):
        when = datetime.fromtimestamp(outlook.last_reset_at).strftime("%H:%M")
        return f"Codex {when} 重置记录"
    if outlook.level(now) == "unknown":
        return "Codex 重置 —"
    return f"Codex 重置 {outlook.prob_24}%"


def announced(outlook: ResetOutlook | None, now: float) -> bool:
    """A fresh official promise reported by any source (shown as a badge)."""
    return bool(outlook and now - outlook.fetched_at <= STALE_SECONDS
                and pending(outlook, outlook.last_reset_at, now))


def reported(outlook: ResetOutlook | None, now: float) -> bool:
    return bool(outlook and outlook.last_reset_at and now - outlook.fetched_at <= STALE_SECONDS
                and 0 <= now - outlook.last_reset_at < CONFIRM_SECONDS and not announced(outlook, now))


CARD_DROP, CARD_EMPTY = 10.0, 5.0       # a spent card: the week falls this much, to this or less


def _card_spent(history, resets_at) -> bool:
    """Whether the week already fell back inside its own window: the page may
    go on naming a card after it was used, and a card moves no reset time."""
    samples = history.samples("claude:secondary") if history is not None else []
    used = [s.used for s in samples if s.resets_at and resets_at and abs(s.resets_at - resets_at) <= 600]
    return any(a - b >= CARD_DROP and b <= CARD_EMPTY for a, b in zip(used, used[1:]))


def card_deadline(tray, now: float) -> float | None:
    """When Claude's unused reset card expires, if that is before a regular
    reset: the user will have spent it by then."""
    item = (getattr(tray, "snapshots", None) or {}).get("claude")
    until = getattr(item, "reset_card_until", None)
    if not until or until <= now:
        return None
    if not any(reset and reset > until for reset in (item.resets_at, item.secondary_resets_at)):
        return None
    return None if _card_spent(getattr(tray, "history", None), item.secondary_resets_at) else until


def by_card(provider: str) -> bool:
    """Whether a source's planning deadline is a reset card, spent by hand, rather than an announcement."""
    return provider == "claude"


CARD_TAG = "重置卡"


def deadline_tag(provider: str, reset: float | None, deadline: float | None) -> str:
    """What names a window whose time is a reset card's last moment, so its
    countdown is not taken for the regular reset; "" for any other."""
    return CARD_TAG if by_card(provider) and deadline and reset == deadline else ""


def automatic_announcement(tray, provider: str, now: float) -> ResetOutlook | None:
    """A live Codex reset promise, including one without a known time.
    Never tint estimates, manual grants or notices awaiting confirmation."""
    if not ENABLED or provider != "codex":
        return None
    outlook = getattr(tray, "reset_outlook", None)
    if not announced(outlook, now) or outlook.banked or (outlook.deadline and outlook.deadline <= now):
        return None
    return outlook


def planning_deadline(tray, provider: str, now: float) -> float | None:
    """Forecast against an announced automatic reset or Claude's dated reset
    card, never a probability or a grant without a date."""
    if by_card(provider):
        return card_deadline(tray, now)
    outlook = automatic_announcement(tray, provider, now)
    return outlook.deadline if outlook else None


def badge(outlook: ResetOutlook | None, now: float) -> str:
    if reported(outlook, now):
        return "社区报告"
    if not announced(outlook, now):
        return ""
    if not outlook.deadline and not outlook.banked:
        return UNDATED_LABEL
    return "待核实" if outlook.deadline and now >= outlook.deadline else "官方预告"
