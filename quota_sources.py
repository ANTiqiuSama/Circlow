from __future__ import annotations

import json
import logging
import math
import re
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import accounts
import providers
import cli_quota
import cli_usage
import process_jail
from cli_usage import run_agy_usage

log = logging.getLogger("Circlow")


CACHE_PATH = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Circlow" / "state.json"


@dataclass
class QuotaSnapshot:
    provider: str
    label: str
    window_minutes: int | None
    used_percent: float | None
    remaining_percent: float | None
    resets_at: int | None
    updated_at: float | None
    stale: bool
    error: str | None
    # Optional second window (Codex reports a weekly limit next to the 5 h one).
    secondary_window_minutes: int | None = None
    secondary_used_percent: float | None = None
    secondary_remaining_percent: float | None = None
    secondary_resets_at: int | None = None
    # Separate model pools (Antigravity: Argon, Claude/GPT, Gemini). The
    # primary fields above mirror the first pool, which the ring shows.
    pools: list[dict[str, Any]] | None = None
    today_used: float | None = None          # MiMo Credits, not a daily quota
    today_date: str | None = None            # local date; do not reuse yesterday's total
    today_count: float | None = None         # MiMo: the account's tokens on today_date; None when not known
    credits_balance: float | None = None     # Codex purchased credits left; None when not reported
    reset_credits: int | None = None         # Codex free full resets (5 h + weekly) available
    reset_card_until: float | None = None    # Claude: when its unused reset card expires; 0 without one, None when not read
    held: bool = False                       # a doubtful reading set aside (not a failed read)
    # Claude: when each window's figure was last known to be new (a /usage
    # check: its read time; the status line: when the figure last changed,
    # 0 when unknown). None for other sources.
    changed_at: float | None = None
    secondary_changed_at: float | None = None
    # Which account was read (a fingerprint, see accounts.py; never the
    # address); None when unknown.
    account: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        if isinstance(self.credits_balance, (int, float)) and math.isinf(self.credits_balance):
            result['credits_balance'] = None
            result['credits_unlimited'] = True
        return result

    @property
    def display_remaining(self) -> float | None:
        """The binding window: whichever has less quota left."""
        values = [v for v in (self.remaining_percent, self.secondary_remaining_percent) if v is not None]
        return min(values) if values else None


LABELS = {spec.key: (spec.label, spec.window_minutes) for spec in providers.SPECS}
SECONDARY_FIELDS = ("secondary_window_minutes", "secondary_used_percent", "secondary_remaining_percent", "secondary_resets_at",
                    "secondary_changed_at")


def placeholder(provider: str, error: str = "正在读取…") -> QuotaSnapshot:
    label, window = LABELS[provider]
    return _unknown(provider, label, window, error)


def _unknown(provider: str, label: str, window_minutes: int | None, error: str) -> QuotaSnapshot:
    return QuotaSnapshot(
        provider=provider,
        label=label,
        window_minutes=window_minutes,
        used_percent=None,
        remaining_percent=None,
        resets_at=None,
        updated_at=time.time(),
        stale=False,
        error=error,
    )


def _codex_executable() -> str | None:
    found = providers.find_codex()
    return str(found) if found else None


class _JsonRpcProcess:
    def __init__(self, command: list[str]):
        # codex.CMD -> cmd.exe -> node -> codex app-server -> MCP servers: the
        # whole tree runs in one job and ends with close().
        self.process = process_jail.popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._lock = threading.Lock()
        self._messages: dict[int | str, dict[str, Any]] = {}
        self._events: dict[int | str, threading.Event] = {}
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            key = message.get("id")
            if key is None:
                continue
            with self._lock:
                self._messages[key] = message
                event = self._events.get(key)
            if event:
                event.set()

    def request(self, method: str, params: Any, timeout: float = 8.0) -> dict[str, Any]:
        request_id = int(time.time_ns())
        event = threading.Event()
        with self._lock:
            self._events[request_id] = event
        assert self.process.stdin is not None
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        with self._lock:
            self.process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
        if not event.wait(timeout):
            with self._lock:
                self._events.pop(request_id, None)
                self._messages.pop(request_id, None)
            raise TimeoutError(f"{method} timed out")
        with self._lock:
            message = self._messages.pop(request_id)
            self._events.pop(request_id, None)
        if "error" in message:
            raise RuntimeError(str(message["error"].get("message", message["error"])))
        return message.get("result", {})

    def close(self) -> None:
        # Always, even when the launcher already exited: node, codex and its MCP
        # servers outlive cmd.exe, and only ending the job reaches them.
        process_jail.stop(self.process)
        self._reader.join(timeout=2)
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                stream.close()


def _percent(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    return max(0.0, min(100.0, float(value)))


def _codex_credits(data: Any, has: str, balance: str) -> float | None:
    """Purchased credits left: 0 without credits, inf when unlimited, None if not reported."""
    if not isinstance(data, dict) or not isinstance(data.get(has), bool):
        return None
    if data.get("unlimited") is True:
        return float("inf")
    if not data.get(has):
        return 0.0
    try:
        if data.get(balance) is None:
            return None
        value = float(data[balance])
        return max(0.0, value) if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def parse_codex_rate_limits(bucket: dict[str, Any], reset_credits: Any = None) -> QuotaSnapshot:
    window = bucket.get("primary") or {}
    used_value = _percent(window.get("usedPercent"))
    if used_value is None:
        raise ValueError("Codex 额度响应缺少 usedPercent")
    secondary = bucket.get("secondary") or {}
    secondary_used = _percent(secondary.get("usedPercent")) if isinstance(secondary, dict) else None
    return QuotaSnapshot(
        provider="codex",
        label="Codex",
        window_minutes=window.get("windowDurationMins"),
        used_percent=used_value,
        remaining_percent=100.0 - used_value,
        resets_at=window.get("resetsAt"),
        updated_at=time.time(),
        stale=False,
        error=None,
        secondary_window_minutes=secondary.get("windowDurationMins") if secondary_used is not None else None,
        secondary_used_percent=secondary_used,
        secondary_remaining_percent=None if secondary_used is None else 100.0 - secondary_used,
        secondary_resets_at=secondary.get("resetsAt") if secondary_used is not None else None,
        credits_balance=_codex_credits(bucket.get("credits"), "hasCredits", "balance"),
        reset_credits=reset_credits if isinstance(reset_credits, int) and not isinstance(reset_credits, bool) and reset_credits >= 0 else None,
    )


def parse_codex_session_limits(limits: dict[str, Any], moment: float) -> QuotaSnapshot | None:
    """Rate limits Codex writes into its session records (token_count events,
    from the response headers of the request that just finished)."""
    def window(data):
        if not isinstance(data, dict):
            return None
        used = _percent(data.get("used_percent"))
        if used is None:
            return None
        reset = data.get("resets_at")
        if reset is None and data.get("resets_in_seconds") is not None:
            reset = moment + float(data["resets_in_seconds"])
        return used, data.get("window_minutes"), int(reset) if reset else None
    primary, secondary = window(limits.get("primary")), window(limits.get("secondary"))
    if primary is None:
        return None
    return QuotaSnapshot("codex", "Codex", primary[1], primary[0], 100.0 - primary[0], primary[2], moment, False, None,
                         secondary[1] if secondary else None, secondary[0] if secondary else None,
                         None if secondary is None else 100.0 - secondary[0], secondary[2] if secondary else None,
                         credits_balance=_codex_credits(limits.get("credits"), "has_credits", "balance"))


# A long reply can finish well beyond the 5 s settle delay. Keep the
# last confirmed figure through one normal polling interval. A changed
# window or a fresh account read still takes effect immediately.
CODEX_LAG_SECONDS = providers.BY_KEY["codex"].idle_seconds


def reconcile_codex_record(fresh: QuotaSnapshot, shown: QuotaSnapshot) -> bool:
    """Merge a passive observation in place before it reaches history or sync.

    Concurrent replies can carry older headers even though they finish later.
    Never extend the hold just because another late reply arrived. A direct
    account read can confirm a reset immediately.
    """
    if shown.stale or shown.error or switched(fresh, shown) or not shown.updated_at or not fresh.updated_at:
        return True
    # Passive reads cannot confirm a plan change. A week in the primary
    # slot is not a later 5 h reset. Wait for a direct read in either direction.
    if shown.window_minutes and fresh.window_minutes and shown.window_minutes != fresh.window_minutes:
        return False
    # A pre-reset stream can finish minutes after the new window began.
    # Never let it reinstate a retired window and trigger a second reset.
    for reset, incoming in ((shown.resets_at, fresh.resets_at),
                            (shown.secondary_resets_at, fresh.secondary_resets_at)):
        if reset and incoming and incoming < reset - 3:
            return False
    if fresh.updated_at - shown.updated_at > CODEX_LAG_SECONDS:
        return True
    held = advanced = False
    for prefix in ("", "secondary_"):
        reset = getattr(shown, prefix + "resets_at")
        incoming = getattr(fresh, prefix + "resets_at")
        before = getattr(shown, prefix + "remaining_percent")
        after = getattr(fresh, prefix + "remaining_percent")
        if before is None or not reset or reset <= fresh.updated_at:
            advanced |= after is not None
            continue
        if incoming and abs(reset - incoming) > 3:
            advanced = True
            continue
        if after is not None and after <= before:
            advanced |= after < before
            continue
        held |= after is not None
        for field in ("window_minutes", "used_percent", "remaining_percent", "resets_at"):
            setattr(fresh, prefix + field, getattr(shown, prefix + field))
    return not held or advanced


CODEX_SIGNED_OUT = "未登录 Codex，可在设置 → 来源登录"
CODEX_SIGNED_OUT_RE = re.compile(r"authentication required|not logged in|not signed in", re.I)


def get_codex_quota(raw: dict | None = None) -> QuotaSnapshot:
    executable = _codex_executable()
    if not executable:
        return _unknown("codex", "Codex", None, "未找到 Codex CLI（可设置 CIRCLOW_CODEX_EXE）")
    rpc: _JsonRpcProcess | None = None
    try:
        rpc = _JsonRpcProcess([executable, "app-server", "--stdio"])
        rpc.request(
            "initialize",
            {
                "clientInfo": {"name": "Circlow", "title": "Circlow", "version": "1.0.0"},
                "capabilities": {"optOutNotificationMethods": ["account/rateLimits/updated"]},
            },
        )
        result = rpc.request("account/rateLimits/read", None)
        if raw is not None:
            raw["response"] = result
        buckets = result.get("rateLimitsByLimitId") or {"codex": result.get("rateLimits", {})}
        bucket = buckets.get("codex") or result.get("rateLimits") or {}
        return parse_codex_rate_limits(bucket, (result.get("rateLimitResetCredits") or {}).get("availableCount"))
    except Exception as exc:
        if CODEX_SIGNED_OUT_RE.search(str(exc)):
            return _unknown("codex", "Codex", None, CODEX_SIGNED_OUT)
        return _unknown("codex", "Codex", None, read_failure(exc, "读取"))
    finally:
        if rpc:
            rpc.close()


def read_failure(exc: Exception, what: str = "读取 /usage ") -> str:
    """A failed read in words: no command line, temporary path or, for a
    message of our own, the exception's name."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"{what}失败：{exc.timeout:g} 秒内未返回结果"
    text = str(exc)
    if isinstance(exc, TimeoutError):
        return f"{what}失败：" + ("客户端响应超时" if text.isascii() else text)
    while text.startswith("RuntimeError: "):
        text = text[len("RuntimeError: "):]
    if type(exc) is RuntimeError and not text.isascii():
        return f"{what}失败：{text}"
    return f"{what}失败：{type(exc).__name__}: {text}"


def get_grok_quota(raw: dict | None = None) -> QuotaSnapshot:
    default = "grok" if sys.platform == "darwin" else "grok.exe"
    executable = os.environ.get("CIRCLOW_GROK_EXE") or shutil.which("grok") or str(Path.home() / ".grok/bin" / default)
    try:
        parsed = cli_usage.run_grok_usage(executable) or cli_quota.read_usage(executable, "grok", raw)
        return QuotaSnapshot("grok", "Grok", parsed["window_minutes"], parsed["used_percent"], parsed["remaining_percent"], parsed["resets_at"], time.time(), False, None)
    except Exception as exc:
        if str(exc) == cli_usage.GROK_SIGNED_OUT:
            return _unknown("grok", "Grok", 10080, cli_usage.GROK_SIGNED_OUT)
        return _unknown("grok", "Grok", 10080, read_failure(exc))


def get_gemini_quota() -> QuotaSnapshot:
    executable = os.environ.get("CIRCLOW_GEMINI_EXE") or shutil.which("agy") or str(
        Path.home() / (".local/bin/agy" if sys.platform == "darwin" else "AppData/Local/agy/bin/agy.exe"))
    try:
        parsed = run_agy_usage(executable)
        label = f"Gemini · {parsed['pool']}"
        if parsed["pool"] == "Gemini":
            minutes = parsed["window_minutes"]
            period = "每周" if minutes == 10080 else f"{minutes // 60} 小时" if minutes % 60 == 0 else f"{minutes} 分钟"
            label = f"Gemini（{period}）"
        return QuotaSnapshot("gemini", label, parsed["window_minutes"], parsed["used_percent"], parsed["remaining_percent"],
                             parsed["resets_at"], time.time(), False, None, pools=parsed["pools"],
                             account=parsed.get("account"))
    except Exception as exc:
        return _unknown("gemini", "Gemini", None, read_failure(exc))


# The status line only runs in CLI sessions; Desktop sessions never feed it.
# Past this age a native reading no longer stands for the account.
CLAUDE_NATIVE_FRESH_SECONDS = 600
# At most one hidden /usage session this often; reads in between reuse it.
CLAUDE_PROBE_GAP_SECONDS = 120
# While someone looks at Claude (hover), a status-line reading older than this
# no longer counts as current: Desktop and web use never reach the status line.
CLAUDE_HOVER_FRESH_SECONDS = 45
CLAUDE_HOVER_PROBE_GAP_SECONDS = 30
# While Claude is in use the status line can still trail the account (it
# holds each session's last request); /usage checks it at least this often.
CLAUDE_ACTIVE_VERIFY_SECONDS = 180
CLAUDE_HELD = "同一重置窗口的 Claude 额度读数异常回升，等待新的有效读数"
# Sources whose icon or panel is being looked at, and when each look began,
# and sources in use (all set by the tray).
WATCHED: frozenset[str] = frozenset()
ACTIVE: frozenset[str] = frozenset()
HOVER_STARTED: dict[str, float] = {}
_CLAUDE_PROBE: dict[str, Any] = {}
_CLAUDE_PROBE_LOCK = threading.Lock()


def native_claude_quota(report: dict) -> QuotaSnapshot:
    """Claude's quota as the status-line receiver last saw it (no /usage)."""
    return claude_live(_claude_native(report))


def _claude_window_live(used: float | None, reset: int | None, now: float) -> tuple[float | None, int | None]:
    if used is not None and reset is not None and reset <= now:
        return 0.0, None
    return used, reset


def claude_live(snapshot: QuotaSnapshot | None, now: float | None = None) -> QuotaSnapshot | None:
    """A Claude reading as it stands now: a window whose reset has passed is
    over, so it reads as the fresh window after it, unused with no reset
    known yet - as cli_usage reads a /usage section still showing the ended
    window. The status line and the last /usage result keep the ended
    window's figure until Claude Code redraws or /usage is asked again.
    The same object when no window has ended."""
    if snapshot is None or snapshot.provider != "claude":
        return snapshot
    now = time.time() if now is None else now
    used, reset = _claude_window_live(snapshot.used_percent, snapshot.resets_at, now)
    second, second_reset = _claude_window_live(snapshot.secondary_used_percent, snapshot.secondary_resets_at, now)
    if reset == snapshot.resets_at and second_reset == snapshot.secondary_resets_at:
        return snapshot
    return replace(snapshot, used_percent=used, remaining_percent=None if used is None else 100.0 - used,
                   resets_at=reset, secondary_used_percent=second,
                   secondary_remaining_percent=None if second is None else 100.0 - second,
                   secondary_resets_at=second_reset)


def _claude_native(report: dict) -> QuotaSnapshot:
    windows = report["rate_limits"]
    primary, secondary = windows.get("five_hour", {}), windows.get("seven_day", {})
    used, second = primary.get("used_percentage"), secondary.get("used_percentage")
    seen = report.get("observed_at", report["updated_at"])
    return QuotaSnapshot("claude", "Claude Code", 300, used, None if used is None else 100.0 - used,
                         primary.get("resets_at"), seen, time.time() - seen > CLAUDE_NATIVE_FRESH_SECONDS, None,
                         10080 if secondary else None, second, None if second is None else 100.0 - second,
                         secondary.get("resets_at"), changed_at=float(primary.get("changed_at") or 0.0),
                         secondary_changed_at=float(secondary.get("changed_at") or 0.0))


def _claude_saved(now: float, horizon: float, since: float) -> QuotaSnapshot | None:
    usage = accounts.claude_usage()
    if not usage or not 0 <= now - usage.fetched < horizon or usage.fetched < since:
        return None
    (used, reset), (week, end) = usage.five_hour, usage.seven_day
    if any(stamp is not None and stamp <= now for stamp in (reset, end)):
        return None
    return QuotaSnapshot("claude", "Claude Code", 300, used, 100 - used, reset, usage.fetched, False, None,
                         10080, week, 100 - week, end, account=usage.account,
                         changed_at=usage.fetched, secondary_changed_at=usage.fetched)


def _same_claude_display(exact: QuotaSnapshot, shown: QuotaSnapshot) -> bool:
    """The page rounds up to whole percentages and renders resets to the minute."""
    if switched(exact, shown):
        return False
    for value, displayed, reset, stamp in (
        (exact.used_percent, shown.used_percent, exact.resets_at, shown.resets_at),
        (exact.secondary_used_percent, shown.secondary_used_percent,
         exact.secondary_resets_at, shown.secondary_resets_at),
    ):
        if value is None or displayed not in (value, math.ceil(value)):
            return False
        if reset != stamp and (reset is None or stamp is None or abs(reset - stamp) >= 60):
            return False
    return True


def _claude_probe() -> QuotaSnapshot:
    executable = providers.find_claude()
    if executable is None:
        return _unknown("claude", "Claude", 300, "未找到 Claude Code（claude.exe / claude.cmd），可设置 CIRCLOW_CLAUDE_EXE")
    try:
        parsed = cli_quota.read_usage(str(executable))
        # A page that could not refresh shows older figures: they count from
        # when they were true, or a lower one would pass for an early reset.
        age = parsed.get("age_seconds") or 0.0
        now = time.time() - age
        _CLAUDE_PROBE["note"] = parsed.get("age_note")
        page = QuotaSnapshot("claude", "Claude Code", parsed["window_minutes"], parsed["used_percent"], parsed["remaining_percent"],
                             parsed["resets_at"], now, age > CLAUDE_NATIVE_FRESH_SECONDS, None,
                             parsed.get("secondary_window_minutes"), parsed.get("secondary_used_percent"),
                             parsed.get("secondary_remaining_percent"), parsed.get("secondary_resets_at"),
                             changed_at=now, secondary_changed_at=now, reset_card_until=parsed.get("reset_card_until"))
        # Concurrent sessions can write a different response during this read.
        # Only promote the precise sample when both numbers and cycles agree.
        if not age and not parsed.get("age_note"):
            saved = _claude_saved(now, CLAUDE_HOVER_FRESH_SECONDS, ACCOUNT_SINCE.get("claude", 0.0))
            if saved is not None and _same_claude_display(saved, page):
                return replace(saved, reset_card_until=page.reset_card_until)
        return page
    except Exception as exc:
        return _unknown("claude", "Claude", 300, read_failure(exc))


def _claude_probe_cached(gap: float = CLAUDE_PROBE_GAP_SECONDS, *, force: bool = False) -> QuotaSnapshot:
    with _CLAUDE_PROBE_LOCK:
        cached = _CLAUDE_PROBE.get("snapshot")
        if force:
            gap = 0
        elif _CLAUDE_PROBE.get("note"):
            gap = max(gap, CLAUDE_PROBE_GAP_SECONDS)        # it could not refresh: asking sooner does not help
        elif cached is not None and cached.error and cli_usage.CLAUDE_UNFINISHED not in cached.error:
            # A retry reads again: handing the same failure back would count
            # one failed read (the CLI updating itself) as several.
            gap = min(gap, CLAUDE_HOVER_PROBE_GAP_SECONDS)
        if cached is None or time.time() - _CLAUDE_PROBE["at"] >= gap:
            _CLAUDE_PROBE.pop("note", None)
            cached, good = _claude_probe(), _claude_last_good()
            note = _CLAUDE_PROBE.get("note")
            if note and cached.error is None and good is not None and (good.updated_at or 0) >= (cached.updated_at or 0):
                cached = _unknown("claude", "Claude", 300, note)      # nothing newer than what was read before
            _CLAUDE_PROBE.update(snapshot=cached, at=time.time())
            if cached.error is None:
                _CLAUDE_PROBE["good"] = cached
        return cached


def _claude_last_good() -> QuotaSnapshot | None:
    """The last `/usage` result that worked, also after a later failed one."""
    last = _CLAUDE_PROBE.get("snapshot")
    return last if last is not None and last.error is None else _CLAUDE_PROBE.get("good")


# A limit reset early (a reset card) drops a window's figure and keeps its
# reset time. A reading this much lower, and newer than the other, is that.
CLAUDE_CARD_DROP = 10.0


def _further(window_a: tuple, window_b: tuple) -> int:
    """1 when (used, reset, changed) a is further along than b, -1 when b
    is, else 0: a later reset is a newer window; in one window, more used is
    newer, except that a figure CLAUDE_CARD_DROP or more lower that is newer
    (changed later) is an early reset of the limit. A fresh window whose
    reset is not known yet (see claude_live) is never such a reset."""
    (used_a, reset_a, changed_a), (used_b, reset_b, changed_b) = window_a, window_b
    if used_a is None or used_b is None:
        return (used_a is not None) - (used_b is not None)
    if reset_a and reset_b and abs(reset_a - reset_b) > 180:
        return 1 if reset_a > reset_b else -1
    if reset_a and reset_b and changed_a is not None and changed_b is not None and \
            abs(used_a - used_b) >= CLAUDE_CARD_DROP:
        lower, higher = (changed_a, changed_b) if used_a < used_b else (changed_b, changed_a)
        if lower > higher:
            return 1 if used_a < used_b else -1
    return (used_a > used_b) - (used_a < used_b)


def claude_newer(first: QuotaSnapshot, second: QuotaSnapshot) -> QuotaSnapshot:
    """The reading further along, window by window: `/usage` and the status
    line can each trail the other, and the account's use never goes back
    within a window unless the limit was reset early (see _further). Both
    are compared as they stand now (claude_live): an ended window is not
    further along than the fresh one after it. A window that ties follows
    the other; `first` wins a full tie. When each reading is ahead in one
    window, a copy of the one ahead in the 5-hour window carries the
    other's weekly window."""
    now = time.time()
    a, b = claude_live(first, now), claude_live(second, now)
    primary = _further((a.used_percent, a.resets_at, a.changed_at), (b.used_percent, b.resets_at, b.changed_at))
    secondary = _further((a.secondary_used_percent, a.secondary_resets_at, a.secondary_changed_at),
                         (b.secondary_used_percent, b.secondary_resets_at, b.secondary_changed_at))
    if primary >= 0 and secondary >= 0:
        return first
    if primary <= 0 and secondary <= 0:
        return second
    base, weekly = (first, second) if primary > 0 else (second, first)
    return replace(base, updated_at=max(base.updated_at or 0, weekly.updated_at or 0) or None,
                   **{name: getattr(weekly, name) for name in SECONDARY_FIELDS})


def get_claude_quota(*, cached_at: float | None = None, force: bool = False) -> QuotaSnapshot:
    """Claude's quota and its reset card: from the answer Claude Code keeps,
    else as the last `/usage` page named it (the status line never does)."""
    snapshot = _read_claude_quota(cached_at=cached_at, force=force)
    card, last = accounts.claude_card(), _claude_last_good()
    if card is None:
        card = snapshot.reset_card_until
    if card is None and last is not None and not switched(snapshot, last):
        card = last.reset_card_until
    return snapshot if card == snapshot.reset_card_until else replace(snapshot, reset_card_until=card)


def _read_claude_quota(*, cached_at: float | None = None, force: bool = False) -> QuotaSnapshot:
    """Prefer live native figures. A recent account-wide usage answer
    can also satisfy the periodic verification, including on hover."""
    import claude_status
    now = time.time()
    since = max(ACCOUNT_SINCE.get("claude", 0.0), cached_at or 0.0)
    report = claude_status.latest()
    native = _claude_native(report) if report else None
    if native and not since <= (native.updated_at or 0) <= now + 1:
        native = None
    watched, active = "claude" in WATCHED, "claude" in ACTIVE
    verify = _CLAUDE_PROBE.pop("verify", False) or force
    checked = _CLAUDE_PROBE.get("at", 0.0)
    horizon = (CLAUDE_HOVER_FRESH_SECONDS if watched else
               CLAUDE_ACTIVE_VERIFY_SECONDS if active else CLAUDE_NATIVE_FRESH_SECONDS)
    saved = None if verify else _claude_saved(now, horizon, since)
    previous_probe = _CLAUDE_PROBE.get("snapshot")
    if saved and saved.updated_at <= checked and (
            _CLAUDE_PROBE.get("note") or (previous_probe and previous_probe.error)):
        saved = None   # an unsuccessful refresh cannot make an older disk sample fresh
    native_ok = native and not native.stale and not (
        watched and now - native.updated_at > CLAUDE_HOVER_FRESH_SECONDS)
    due = active and now - checked >= CLAUDE_ACTIVE_VERIFY_SECONDS
    if not verify and (saved or (native_ok and not due)):
        # A status line redraw can trail Desktop or another device. Keep
        # the later window, never stamp a cached sample with the read time.
        best = saved
        last = _claude_last_good()
        for candidate in (native if native_ok else None, last):
            if candidate is None or candidate.stale or (candidate.updated_at or 0) < since or switched(best, candidate):
                continue
            if best is None:
                best = candidate
            elif not (best is saved and best.updated_at >= (candidate.updated_at or 0)
                      and _same_claude_display(best, candidate)):
                best = claude_newer(best, candidate)
        return claude_live(best)
    previous = _claude_last_good()
    # Reopening the panel must not trigger a second CLI immediately
    # after a live read, even if Claude didn't rewrite its own cache.
    invalid = previous and (max(checked, previous.updated_at or 0) < since or any(
        reset and reset <= now for reset in (previous.resets_at, previous.secondary_resets_at)))
    if verify or invalid:
        gap = 0
    elif watched:
        gap = CLAUDE_HOVER_PROBE_GAP_SECONDS
    elif active:
        gap = CLAUDE_ACTIVE_VERIFY_SECONDS
    else:
        gap = CLAUDE_PROBE_GAP_SECONDS
    probed = _claude_probe_cached(gap, force=force)
    error = probed.error
    if error is None and cached_at and _CLAUDE_PROBE.get("note") and (probed.updated_at or 0) < cached_at:
        error = _CLAUDE_PROBE["note"]            # older than the restored figures
    if error is None:
        if native is not None and _CLAUDE_PROBE.get("note") and (native.updated_at or 0) > (probed.updated_at or 0):
            return claude_live(claude_newer(native, probed))
        # A confirmed drop or a precise reading from this probe must
        # not be masked by an older rounded status line.
        if native is None or native.stale or ((verify or probed.account)
                and (probed.updated_at or 0) >= native.updated_at and not _CLAUDE_PROBE.get("note")):
            return claude_live(probed)
        return claude_live(claude_newer(probed, native))
    # A failed read keeps the newest numbers seen, marked stale and with the
    # reason: an old status line alone may hold a window long over, which
    # reads as a full quota.
    last = _claude_last_good()
    kept = last if native is None else native if last is None else claude_newer(native, last)
    if kept is None:
        return probed
    if native is not None and not native.stale:
        return claude_live(kept)
    return replace(claude_live(kept), stale=True, error=error)


_MIMO_TRACKER = None
_MIMO_LOCK = threading.Lock()


def mimo_tracker():
    """Process-wide MiMo tracker (console anchor + local ledger)."""
    global _MIMO_TRACKER
    with _MIMO_LOCK:
        if _MIMO_TRACKER is None:
            import mimo_usage
            _MIMO_TRACKER = mimo_usage.MimoTracker()
        return _MIMO_TRACKER


def mimo_snapshot(view, label: str = "Xiaomi MiMo") -> QuotaSnapshot:
    """One window: the plan's yearly Credits pool, ending at the plan expiry."""
    window = None
    if view.period_start and view.period_end and view.period_end > view.period_start:
        window = int(round((view.period_end - view.period_start) / 60))
    remaining = None if view.used_percent is None else 100.0 - view.used_percent
    has_numbers = remaining is not None
    return QuotaSnapshot(
        "mimo", label, window, view.used_percent, remaining,
        int(view.period_end) if view.period_end else None,
        view.anchor_at or (time.time() if has_numbers else None),
        # Numbers from an older console read stay visible (marked stale)
        # instead of being replaced by "unknown" while logged out.
        bool(view.error) and has_numbers,
        None if has_numbers else (view.error or "暂无 MiMo 套餐数据"),
        today_used=view.today_used,
        today_date=view.day,
        today_count=view.today_tokens,
    )


def get_mimo_quota() -> QuotaSnapshot:
    import mimo_usage
    tracker = mimo_tracker()
    # The macOS menu-bar build has no Keychain-backed console session yet.
    # Use a manual plan and local token ledger; never create an unencrypted cookie file.
    # The console on every platform now (the Mac keeps its session in the
    # keychain); without a session, refresh() falls back to the manual plan.
    tracker.refresh(mimo_usage.fetch_with_renewal)
    return mimo_snapshot(tracker.view())


def _reader(provider: str):
    # Resolved at call time so tests and callers can patch the module attribute.
    return {"codex": get_codex_quota, "grok": get_grok_quota, "gemini": get_gemini_quota, "claude": get_claude_quota,
            "mimo": get_mimo_quota}[provider]


def _usage_shows_drop(before: float, reset: int, weekly: bool) -> bool:
    """Whether a /usage check of the last CLAUDE_ACTIVE_VERIFY_SECONDS shows
    the window `reset` 5 points or more below `before` too: the account
    itself went down (the limit was reset early), not another session."""
    probe = _CLAUDE_PROBE.get("snapshot")
    if (probe is None or probe.error or _CLAUDE_PROBE.get("note")
            or time.time() - _CLAUDE_PROBE.get("at", 0.0) > CLAUDE_ACTIVE_VERIFY_SECONDS):
        return False
    used, probe_reset = (probe.secondary_used_percent, probe.secondary_resets_at) if weekly else         (probe.used_percent, probe.resets_at)
    return used is not None and probe_reset is not None and abs(probe_reset - reset) <= 180 and before - used >= 5


# The account this device is signed in to is the one shown: a sign-in to
# another is followed with its first reading. Another device's reading of
# another account is taken only once the one shown is this old.
OTHER_ACCOUNT_SECONDS = 90 * 60
ACCOUNT_SINCE: dict[str, float] = {}        # when this run saw the source change accounts


def switched(snapshot: QuotaSnapshot | None, old: QuotaSnapshot | None) -> bool:
    """`snapshot` is of another account than `old` (both known)."""
    return bool(snapshot is not None and old is not None and snapshot.account and old.account
                and snapshot.account != old.account)


def other_account(snapshot: QuotaSnapshot, shown: QuotaSnapshot) -> bool:
    """Another device's reading of another account than the one shown here."""
    if not switched(snapshot, shown):
        return False
    if accounts.key(shown.provider) == shown.account:
        return True
    return (snapshot.updated_at or 0.0) - (shown.updated_at or 0.0) < OTHER_ACCOUNT_SECONDS


def follow_account(provider: str, shown: QuotaSnapshot | None, now: float | None = None) -> str | None:
    """The account signed in to here, noting a change from the one shown:
    what was recorded before it is the other account's."""
    account = accounts.key(provider)
    if account and shown is not None and shown.account and shown.account != account:
        ACCOUNT_SINCE[provider] = time.time() if now is None else now
        log.info("%s is signed in to another account; following it", provider)
        if provider == "claude":
            _CLAUDE_PROBE.clear()
    return account


def gemini_reading(snapshot: QuotaSnapshot, old: QuotaSnapshot | None) -> QuotaSnapshot:
    """The Gemini reading to show. Once the account is known, a failed read
    keeps the last figures, marked old, and a reading of unknown account
    counts as the same account. Before that a failed read keeps nothing:
    without the account, old figures may be someone else's."""
    if old is None or not old.account or old.provider != "gemini" or old.used_percent is None:
        return snapshot
    if snapshot.error:
        return replace(old, stale=True, error=snapshot.error, held=False)
    if not snapshot.account:
        return replace(snapshot, account=old.account)
    return snapshot


def keep_last_good(snapshot: QuotaSnapshot, old: QuotaSnapshot | None) -> QuotaSnapshot:
    """Keep stale figures on failure, except another account's."""
    if switched(snapshot, old):
        return snapshot
    if snapshot.provider == "claude" and old and not snapshot.error:
        # Claude statusLine observations can come from another session whose
        # held account figures suddenly look much less used. In the same
        # reset window, even >=95% remaining can be an idle session's
        # old value redrawn after a restart. Check when the figure changed,
        # not just when the session last wrote its status line.
        windows = ((old.used_percent, snapshot.used_percent, old.resets_at, snapshot.resets_at,
                    old.changed_at, snapshot.changed_at, False),
                   (old.secondary_used_percent, snapshot.secondary_used_percent,
                    old.secondary_resets_at, snapshot.secondary_resets_at,
                    old.secondary_changed_at, snapshot.secondary_changed_at, True))
        if any(before is not None and after is not None and old_reset is not None and new_reset is not None
               and abs(old_reset - new_reset) <= 180 and before - after >= 5
               and (after > 5 or (changed is not None and changed <= (previous or old.updated_at or 0)))
               and not _usage_shows_drop(before, new_reset, weekly)
               for before, after, old_reset, new_reset, previous, changed, weekly in windows):
            # Set aside, not a failed read: the scheduler keeps reading, and
            # the next read asks /usage at once instead of the status line.
            snapshot.error, snapshot.held = CLAUDE_HELD, True
            _CLAUDE_PROBE["verify"] = True
    if snapshot.provider == "gemini":
        return gemini_reading(snapshot, old)
    if snapshot.error and old and old.used_percent is not None and (
            snapshot.held or snapshot.used_percent is None or (snapshot.updated_at or 0) <= (old.updated_at or 0)):
        snapshot.used_percent = old.used_percent
        snapshot.remaining_percent = old.remaining_percent
        snapshot.resets_at = old.resets_at
        snapshot.window_minutes = old.window_minutes or snapshot.window_minutes
        snapshot.updated_at = old.updated_at
        snapshot.changed_at = old.changed_at
        for name in SECONDARY_FIELDS:
            setattr(snapshot, name, getattr(old, name))
        snapshot.account = snapshot.account or old.account
        snapshot.stale = True
    return claude_live(snapshot)          # carried-over figures of a window that has since ended


def collect(providers, previous: dict[str, QuotaSnapshot] | None = None, *, force_claude: bool = False) -> dict[str, QuotaSnapshot]:
    """Read the given providers in parallel; total time is the slowest one."""
    previous = previous or {}
    providers = list(providers)
    if not providers:
        return {}
    signed_in = {provider: follow_account(provider, previous.get(provider)) for provider in providers}
    with ThreadPoolExecutor(max_workers=len(providers), thread_name_prefix="quota") as pool:
        futures = {}
        for provider in providers:
            old = previous.get(provider)
            kwargs = {}
            if provider == "claude":
                if force_claude or (old and old.held):
                    kwargs["force"] = True
                # Includes a newer reading delivered by another device.
                if old and old.updated_at and old.used_percent is not None and not (
                        signed_in[provider] and old.account and old.account != signed_in[provider]):
                    kwargs["cached_at"] = old.updated_at
            futures[provider] = pool.submit(_reader(provider), **kwargs)
    results = {}
    for provider, future in futures.items():
        try:
            snapshot = future.result()
        except Exception as exc:  # Readers already catch; this is a last resort.
            snapshot = placeholder(provider, f"读取失败：{type(exc).__name__}: {exc}")
        if not snapshot.account and signed_in[provider]:
            snapshot.account = signed_in[provider]
        results[provider] = keep_last_good(snapshot, previous.get(provider))
    return results


def collect_all(previous: dict[str, QuotaSnapshot] | None = None) -> dict[str, QuotaSnapshot]:
    return collect(providers.enabled_keys(), previous)


def dump_snapshot(snapshots: dict[str, QuotaSnapshot]) -> str:
    payload = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "providers": [snapshot.to_dict() for snapshot in snapshots.values()],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def load_cached_snapshots() -> dict[str, QuotaSnapshot]:
    try:
        return decode_snapshots(json.loads(CACHE_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def decode_snapshots(payload: dict, *, live=False) -> dict[str, QuotaSnapshot]:
    result: dict[str, QuotaSnapshot] = {}
    for item in payload.get("providers", []):
        snapshot = QuotaSnapshot(
            provider=str(item["provider"]),
            label=str(item["label"]),
            window_minutes=item.get("window_minutes"),
            used_percent=item.get("used_percent"),
            remaining_percent=item.get("remaining_percent"),
            resets_at=item.get("resets_at"),
            updated_at=item.get("updated_at"),
            stale=bool(item.get("stale", True)) if live else True,
            error=item.get("error") if live else None,
            held=bool(item.get("held")) if live else False,
            changed_at=item.get("changed_at"),
            **{name: item.get(name) for name in SECONDARY_FIELDS},
            pools=item.get("pools") if isinstance(item.get("pools"), list) else None,
            today_used=item.get("today_used"),
            today_date=item.get("today_date"),
            today_count=item.get("today_count"),
            credits_balance=float("inf") if item.get("credits_unlimited") is True else item.get("credits_balance"),
            reset_credits=item.get("reset_credits"),
            reset_card_until=item.get("reset_card_until"),
            account=item.get("account") if isinstance(item.get("account"), str) else None,
        )
        result[snapshot.provider] = snapshot
    return result


_SAVED_CACHE: dict[str, Any] = {}


def save_cached_snapshots(snapshots: dict[str, QuotaSnapshot]) -> None:
    """state.json, rewritten only when a reading in it changed (every UI
    update asks; most change nothing)."""
    readings = [snapshot.to_dict() for snapshot in snapshots.values()]
    if _SAVED_CACHE.get("path") == CACHE_PATH and _SAVED_CACHE.get("readings") == readings:
        return
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CACHE_PATH.with_suffix(".tmp")
        temporary.write_text(dump_snapshot(snapshots), encoding="utf-8")
        temporary.replace(CACHE_PATH)
    except OSError:
        return
    _SAVED_CACHE.update(path=CACHE_PATH, readings=readings)
