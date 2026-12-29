from __future__ import annotations

import json
import ctypes
import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from quota_windows import binding_window

try:
    from winpty import PTY
except ImportError:
    PTY = None

try:
    import psutil
except ImportError:  # psutil is a hard requirement of the app; stay importable.
    psutil = None


ANSI_RE = re.compile(r"\x1b(?:\][^\x07]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~])")
# "Weekly limit: 56%" (old) or, from Grok 1.0.77, a panel with
# "Weekly limit (SuperGrok)" over a bar and "76%" on the next row.
GROK_WEEKLY_RE = re.compile(r"weekly\s+limit[^\d%\n]{0,400}?(\d+(?:\.\d+)?)\s*%", re.I)
# Grok's own billing service failing ("Couldn't load usage: Internal error:
# Billing service error ..."). Partial redraws can drop letters, so match
# the parts that survive.
GROK_FAILED_RE = re.compile(r"load\s*usage\s*:\s*internal\s+error|billing\s+service\s+error", re.I)
GROK_READY_RE = re.compile(r"minimal\s*·\s*/help|\d+(?:\.\d+)?[km]?\s*/\s*\d+(?:\.\d+)?[km]?\s*\(\d+%\)", re.I)
RESET_PATTERNS = (
    re.compile(r"next\s+reset\s*[:：]\s*(.+)", re.I),
    re.compile(r"resets?(?:\s+(?:at|in)\s*[:：]?|\s*[:：])\s*(.+)", re.I),
)


# Newer TUIs place each word with a cursor move instead of a space.
CURSOR_STEP_RE = re.compile(r"\x1b\[\d*[CG]")


def clean_terminal_text(text: str) -> str:
    return ANSI_RE.sub("", CURSOR_STEP_RE.sub(" ", text)).replace("\r", "\n")


TERMINAL_SIZE = (160, 40)       # columns, rows of the hidden terminals
CSI_RE = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])")
ESC_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\\\)?|[P^_X][^\x1b]*(?:\x1b\\\\)?|[ -/]*[0-~])")


def screen_text(text: str, size: tuple[int, int] = TERMINAL_SIZE) -> str:
    """What the terminal shows after `text`, lines scrolled off the top first.

    Newer Claude Code redraws only the cells that changed and steps over the
    rest, so a letter or a digit already on screen is missing from the stream
    ("Rese s 7:50pm"); on the screen it is still in its place."""
    columns, rows = size
    lines: list[list[str]] = [[]]
    top = row = col = 0                     # `row` counts from the first line kept

    def line(index: int) -> list[str]:
        while len(lines) <= index:
            lines.append([])
        return lines[index]

    def down() -> None:
        nonlocal row, top
        row += 1
        top = max(top, row - rows + 1)
        line(row)

    position, end = 0, len(text)
    while position < end:
        char = text[position]
        if char == "\x1b":
            match = CSI_RE.match(text, position)
            if match is None:
                other = ESC_RE.match(text, position)
                position = other.end() if other else position + 1
                continue
            position = match.end()
            params, final = match.groups()
            if params[:1] in ("?", ">", "<", "="):
                continue
            values = [int(part) if part.isdigit() else 0 for part in params.split(";")]
            step = max(1, values[0])
            if final == "A":
                row = max(top, row - step)
            elif final in "Be":
                row = min(top + rows - 1, row + step)
            elif final in "Ca":
                col = min(columns - 1, col + step)
            elif final == "D":
                col = max(0, min(col, columns - 1) - step)
            elif final in "G`":
                col = min(columns, step) - 1
            elif final == "d":
                row = top + min(rows, step) - 1
            elif final in "Hf":
                row = top + min(rows, step) - 1
                col = min(columns, max(1, values[1] if len(values) > 1 else 1)) - 1
            elif final == "K":
                cells = line(row)
                if values[0] == 0:
                    del cells[col:]
                elif values[0] == 1:
                    cells[:col + 1] = [" "] * min(len(cells), col + 1)
                else:
                    cells.clear()
            elif final == "J" and values[0] in (0, 2):
                if values[0] == 0:
                    del line(row)[col:]
                for index in range(row + 1 if values[0] == 0 else top, len(lines)):
                    lines[index].clear()
            elif final == "X":
                cells = line(row)
                for index in range(col, min(len(cells), col + step)):
                    cells[index] = " "
            continue
        position += 1
        if char == "\r":
            col = 0
        elif char == "\n":
            down()
        elif char == "\b":
            col = max(0, col - 1)
        elif char == "\t":
            col = min(columns - 1, (col // 8 + 1) * 8)
        elif char >= " " and char != "\x7f" and not unicodedata.combining(char):
            width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
            if col + width > columns:
                col = 0
                down()
            cells = line(row)
            if len(cells) < col + width:
                cells.extend(" " * (col + width - len(cells)))
            cells[col] = char
            if width == 2:
                cells[col + 1] = ""
            col += width
    return "\n".join("".join(cells).rstrip() for cells in lines)


def parse_reset(text: str) -> int | None:
    normalized = clean_terminal_text(text)
    for pattern in RESET_PATTERNS:
        match = pattern.search(normalized)
        if not match:
            continue
        # Panel rows are joined once cursor moves are stripped: stop at the
        # box edge or the padding after the date.
        value = re.split(r"\n|\s{2,}|│", match.group(1).strip(), maxsplit=1)[0].strip()
        for fmt in ("%B %d, %H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(value, fmt)
                if parsed.year == 1900:
                    # No year shown.  A date a little in the past is a reset
                    # that just passed (the CLI can lag behind the server);
                    # only one well in the past belongs to next year.
                    parsed = parsed.replace(year=datetime.now().year)
                    if parsed.timestamp() < time.time() - 3 * 86400:
                        parsed = parsed.replace(year=parsed.year + 1)
                    elif parsed.timestamp() > time.time() + 300 * 86400:
                        parsed = parsed.replace(year=parsed.year - 1)   # "December 30" read in early January
                return int(parsed.timestamp())
            except ValueError:
                continue
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return None


def _create_terminal():
    own_console = False
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        kernel32.GetStdHandle.argtypes = [ctypes.c_ulong]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        handles = [kernel32.GetStdHandle(value) for value in (-10, -11, -12)]
        if any(handle in (None, ctypes.c_void_p(-1).value) for handle in handles):
            if not kernel32.AllocConsole():
                raise RuntimeError("无法初始化隐藏的 CLI 额度读取终端")
            own_console = True
            user32 = ctypes.windll.user32
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.ShowWindow(kernel32.GetConsoleWindow(), 0)
    try:
        return PTY(*TERMINAL_SIZE, timeout=5000), own_console
    except BaseException:
        if own_console:
            ctypes.windll.kernel32.FreeConsole()
        raise


def _child_processes(pid: int, executable: str) -> list:
    """Descendants of our own temporary session only (verified by image name)."""
    if psutil is None or not pid:
        return []
    try:
        root = psutil.Process(pid)
        if root.name().lower() != os.path.basename(executable).lower():
            return []
        return root.children(recursive=True)
    except (psutil.Error, OSError, ValueError):
        return []


def _terminate(processes: list) -> None:
    if not processes:
        return
    for process in processes:
        try:
            process.terminate()
        except psutil.Error:
            pass
    try:
        _, alive = psutil.wait_procs(processes, timeout=2)
        for process in alive:
            process.kill()
    except psutil.Error:
        pass


@dataclass(frozen=True)
class UsageProbe:
    """How to drive one CLI's interactive `/usage` in a throwaway PTY."""
    name: str                                   # used in user-facing errors
    ready: re.Pattern                           # prompt is up; slash commands work
    found: re.Pattern                           # quota figures have appeared
    complete: Callable[[str], bool]             # figures are fully rendered
    missing: str                                # what the timeout says we lacked
    command: str = "/usage"
    ready_after: float = 4.0                    # send anyway after this long
    retry_every: float | None = 2.0             # None: only one command in this session
    settle: float = 1.2                         # max wait for `complete` after `found`
    # One-shot prompt replies: keystrokes, or a tuple of them typed one after another.
    answers: tuple[tuple[re.Pattern, str | tuple[str, ...]], ...] = ()
    cwd: Callable[[], str | None] = lambda: None
    failed: re.Pattern | None = None            # the CLI says it cannot load usage
    failure: str = ""                           # what that failure tells the user
    detail: str = ""                            # appended when `failed` caught a group ({} is the group)
    screen: bool = False                        # read the quota off the screen, not the output stream
    busy: re.Pattern | None = None              # still loading: the figures shown are the last ones it had
    busy_for: float = 8.0                       # max wait for `busy` to go after `found`
    warmup: float = 0.0                        # even a visible prompt can precede initialization
    env: Callable[[], dict[str, str] | None] = lambda: None

    def should_send(self, stream: str, shown: str, elapsed: float, since_request: float | None) -> bool:
        if since_request is not None and (self.retry_every is None or since_request < self.retry_every):
            return False
        if self.busy and self.busy.search(shown):
            return False
        return elapsed >= self.warmup and (elapsed >= self.ready_after or bool(self.ready.search(stream)))

    def shown(self, raw: str, stream: str) -> str:
        return screen_text(raw) if self.screen else stream

    def done(self, text: str, waited: float) -> bool:
        """Whether to read `text` now, `waited` seconds after its first figure."""
        if self.busy and self.busy.search(text):
            return waited >= self.busy_for
        return self.complete(text) or waited >= self.settle

    def check_failed(self, text: str) -> None:
        match = self.failed.search(text) if self.failed else None
        if match:
            caught = next((group for group in match.groups() if group), None)
            raise RuntimeError(self.failure + (self.detail.format(caught.strip()) if caught and self.detail else ""))


@dataclass
class _UsagePage:
    """Redraw state for one PTY. The two terminal backends see the same pages."""
    probe: UsageProbe
    first_at: float | None = None
    busy_at: float | None = None

    def settled(self, shown: str, now: float, requested: bool) -> bool:
        probe = self.probe
        claude = probe is CLAUDE_PROBE
        # A custom status line can contain a percentage before /usage opens.
        if not probe.found.search(shown) or (claude and (not requested or not CLAUDE_SECTION_RE.search(shown))):
            probe.check_failed(shown)
            return False
        if self.first_at is None:
            self.first_at = now
        waited = now - self.first_at
        if claude and probe.busy.search(shown):
            self.busy_at = now
        if not probe.done(shown, waited):
            return False
        if not claude:
            return True
        # The first complete frame can be cached. Wait for the spinner and
        # the final redraw (including any last-known age), or settle without it.
        if self.busy_at is None:
            return waited >= probe.settle
        return now - self.busy_at >= 0.3 or waited >= probe.busy_for


GROK_PROBE = UsageProbe(
    name="Grok",
    ready=GROK_READY_RE,
    found=GROK_WEEKLY_RE,
    complete=lambda text: parse_reset(text) is not None,
    missing="Weekly limit",
    failed=GROK_FAILED_RE,
    failure="Grok 官方额度服务出错，暂时读不到额度",
)


KEY_PAUSE = 0.3      # between the keystrokes of one reply, so the TUI sees each


def _type_reply(write: Callable[[str], Any], reply: str | tuple[str | float, ...]) -> None:
    """Type a reply: one string, or a tuple of keystrokes and pauses (numbers,
    in seconds). Keystrokes with no pause between them get KEY_PAUSE."""
    keys = (reply,) if isinstance(reply, str) else reply
    typed_last = False
    for key in keys:
        if isinstance(key, (int, float)):
            time.sleep(key)
            typed_last = False
            continue
        if typed_last:
            time.sleep(KEY_PAUSE)
        write(key)
        typed_last = True


def _spawn_target(executable: str, args: list[str]) -> tuple[str, str]:
    """npm installs CLIs as .cmd shims, which need cmd.exe to run in a PTY."""
    if executable.lower().endswith((".cmd", ".bat")):
        return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"), subprocess.list2cmdline(["/d", "/c", executable, *args])
    return executable, subprocess.list2cmdline(args)


def run_temporary_usage(executable: str, args: list[str], timeout: float = 25.0, probe: UsageProbe = GROK_PROBE) -> str:
    """Open a temporary PTY session, issue `/usage`, and return its visible text."""
    if os.name != "nt":
        return _run_posix_usage(executable, args, timeout, probe)
    if PTY is None:
        raise RuntimeError("缺少 pywinpty，无法读取 CLI /usage 临时窗口")

    # The native PTY constructor needs standard console handles even when
    # called by a windowed EXE. Create and release a hidden console as needed.
    terminal, own_console = _create_terminal()
    appname, cmdline = _spawn_target(executable, args)
    captured: list[str] = []
    deadline = time.monotonic() + timeout
    last_request_at = None
    page = _UsagePage(probe)
    answered: set[int] = set()
    try:
        cwd = probe.cwd()
        env = probe.env()
        if env is not None:
            # pywinpty's native spawn takes a NUL-separated Windows environment
            # block. Only this child gets the overrides, including via .cmd.
            block = "".join(f"{key}={value}\0" for key, value in sorted(env.items()))
            spawned = terminal.spawn(appname, cmdline, cwd, env=block)
        else:
            spawned = terminal.spawn(appname, cmdline, cwd) if cwd else terminal.spawn(appname, cmdline)
        if not spawned:
            raise RuntimeError(f"无法启动 {probe.name} 额度读取会话")
        started_at = time.monotonic()
        while time.monotonic() < deadline:
            captured.append(terminal.read(blocking=False))
            raw = "".join(captured)
            current = clean_terminal_text(raw)
            shown = probe.shown(raw, current)
            now = time.monotonic()
            for index, (pattern, reply) in enumerate(probe.answers):
                if last_request_at is None and index not in answered and pattern.search(current):
                    answered.add(index)
                    _type_reply(terminal.write, reply)
                    started_at = time.monotonic()
                    break
            if page.settled(shown, now, last_request_at is not None):
                return shown
            if page.first_at is None and probe.should_send(current, shown, now - started_at,
                                                           None if last_request_at is None else now - last_request_at):
                terminal.write(probe.command)
                time.sleep(0.1)
                terminal.write("\r")
                last_request_at = time.monotonic()
            if not terminal.isalive():
                raise RuntimeError(f"{probe.name} 会话中途退出，稍后重试")
            time.sleep(0.1)
        raise TimeoutError(f"{probe.name} 会话在 {timeout:g} 秒内未返回 {probe.missing}")
    finally:
        try:
            terminal.write("\x1b")
            terminal.write("\x03")
            terminal.write("\x03")
        except Exception:
            pass
        # CLIs can start helpers (MCP servers, node). Collect them first:
        # once the parent is gone Windows no longer links them to it.
        children = _child_processes(terminal.pid, appname)
        try:
            if terminal.isalive():
                os.kill(terminal.pid, signal.SIGTERM)
        except Exception:
            pass
        _terminate(children)
        if own_console:
            ctypes.windll.kernel32.FreeConsole()


def claude_probe_env() -> dict[str, str]:
    """Only the disposable Claude process and its own children get this."""
    return dict(os.environ, CLAUDE_CODE_SKIP_PROMPT_HISTORY="1")


def _run_posix_usage(executable: str, args: list[str], timeout: float, probe: UsageProbe) -> str:
    """macOS PTY counterpart; retain quota text only in memory for parsing."""
    import pexpect

    claude = probe is CLAUDE_PROBE
    ready_at = None
    child = pexpect.spawn(executable, args, encoding="utf-8", codec_errors="replace",
                          echo=False, timeout=0.1, dimensions=TERMINAL_SIZE[::-1], maxread=4096,
                          cwd=probe.cwd(), env=probe.env())
    captured: list[str] = []
    started = time.monotonic()
    deadline = started + timeout
    last_request_at = None
    page = _UsagePage(probe)
    answered: set[int] = set()
    private_group = None
    try:
        # Verify the forkpty session while its leader still exists. Never
        # signal the caller's group, even when a test double returns PID 0.
        pid = child.pid
        if isinstance(pid, int) and pid > 1 and os.name != "nt":
            try:
                if os.getpgid(pid) == os.getsid(pid) == pid and pid != os.getpgrp():
                    private_group = pid
            except OSError:
                pass
        while time.monotonic() < deadline:
            try:
                piece = child.read_nonblocking(4096, timeout=0.1)
                captured.append(piece)
                if sum(map(len, captured)) > 2_000_000:
                    raise ValueError(f"{probe.name} 输出超出 2 MB 上限")
            except pexpect.TIMEOUT:
                pass
            except pexpect.EOF:
                raise RuntimeError(f"{probe.name} 会话中途退出，稍后重试") from None
            raw = "".join(captured)
            current = clean_terminal_text(raw)
            shown = probe.shown(raw, current)
            now = time.monotonic()
            for index, (pattern, reply) in enumerate(probe.answers):
                if last_request_at is None and index not in answered and pattern.search(current):
                    answered.add(index)
                    _type_reply(child.send, reply)
                    started = time.monotonic()
                    ready_at = None
                    break
            if page.settled(shown, now, last_request_at is not None):
                return shown
            if claude:
                # A slow startup, a permission dialog or a lost keystroke
                # must never turn /usage/usage into a model request.
                if not probe.ready.search(shown) or probe.busy.search(shown):
                    ready_at = None
                elif ready_at is None:
                    ready_at = now
                elif last_request_at is None and now - ready_at >= 0.5:
                    _type_reply(child.send, (probe.command, 0.1, "\r"))
                    last_request_at = now
            elif page.first_at is None and probe.should_send(current, shown, now - started,
                                                             None if last_request_at is None else now - last_request_at):
                child.send(probe.command + "\r")
                last_request_at = now
            if not child.isalive():
                raise RuntimeError(f"{probe.name} 会话中途退出，稍后重试")
        raise TimeoutError(f"{probe.name} 会话在 {timeout:g} 秒内未返回 {probe.missing}")
    finally:
        # forkpty gives the child its own session. Its helpers can
        # outlive the leader, even on EOF or when the CLI is a shim.
        descendants = _child_processes(child.pid, executable)
        try:
            child.close(force=True)
        finally:
            try:
                if private_group is not None:
                    os.killpg(private_group, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            _terminate(descendants)


def parse_grok_usage(text: str) -> dict[str, Any]:
    clean = clean_terminal_text(text)
    match = GROK_WEEKLY_RE.search(clean)
    if not match:
        raise ValueError("Grok /usage 未找到 Weekly limit")
    used = max(0.0, min(100.0, float(match.group(1))))
    return {
        "used_percent": used,
        "remaining_percent": max(0.0, min(100.0, 100.0 - used)),
        "resets_at": parse_reset(clean),
        "window_minutes": 10080,
    }


# Grok 2 prints the plan's limit itself (`grok usage --json`), without
# opening a session: the 1.x reader (run_temporary_usage) started a whole
# Grok session for each read (Grok, its daemon and MCP servers, ~0.9 GB) and
# typed /usage, which Grok 2 queues as a chat message, and its welcome screen
# offered a browser sign-in on every read while signed out.
GROK_SIGNED_OUT = "未登录 Grok，可在设置 → 来源登录"
GROK_WINDOWS = {"weekly": 10080, "daily": 1440, "monthly": 43200}
GROK_TERMINAL_RE = re.compile(
    r"unrecognized subcommand|unexpected argument|wasn't expected|found argument|"
    r"run\s+/usage\s+inside\s+grok\s+instead",
    re.I,
)


def parse_grok_usage_json(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("status") != "ok":
        problem = payload.get("partialFailure") or payload.get("error") or payload.get("message")
        raise RuntimeError(f"Grok 额度服务未返回额度{f'：{problem}' if problem else ''}")
    used = max(0.0, min(100.0, float(payload["usedPercent"])))
    reset = None
    if payload.get("resetsAt"):
        reset = int(datetime.fromisoformat(str(payload["resetsAt"]).replace("Z", "+00:00")).timestamp())
    return {"used_percent": used, "remaining_percent": 100.0 - used, "resets_at": reset,
            "window_minutes": GROK_WINDOWS.get(str(payload.get("period") or "weekly"), 10080)}


def run_grok_usage(executable: str, timeout: float = 30.0) -> dict[str, Any] | None:
    """The plan's limit from `grok usage --json`; None when this CLI or plan
    requires the in-terminal /usage command."""
    import process_jail
    process = process_jail.run(
        [executable, "usage", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=agy_env())
    said = f"{process.stdout or ''}\n{process.stderr or ''}"
    if re.search(r"not\s+signed\s+in|not\s+logged\s+in", said, re.I):
        raise RuntimeError(GROK_SIGNED_OUT)
    try:
        payload = json.loads(process.stdout or "")
    except ValueError:
        if GROK_TERMINAL_RE.search(said):
            return None
        line = next((part.strip() for part in said.splitlines() if part.strip()), "")
        raise RuntimeError(line[:200] or f"grok 退出码 {process.returncode}") from None
    return parse_grok_usage_json(payload)


# Antigravity reports separate quota pools; the tray ring shows the first one
# present in this order. Matched against group name + bucket id/name.
AGY_POOLS = (
    ("argon", "Argon", ("argon",)),
    ("claude_gpt", "Claude/GPT", ("claude", "gpt", "anthropic", "openai")),
    ("gemini", "Gemini", ("gemini",)),
)


def _bucket_window(text: str) -> int | None:
    text = re.sub(r"[_-]+", " ", text.lower())
    for units, minutes in ((r"h(?:r|our)?s?", 60), (r"d(?:ay)?s?", 1440), (r"w(?:k|eek)?s?", 10080)):
        match = re.search(rf"\b(\d+)\s*{units}\b", text)
        if match:
            return int(match.group(1)) * minutes
    if "week" in text:
        return 10080
    if "day" in text or "daily" in text:
        return 1440
    if "month" in text:
        return 43200
    return None


def _bucket_reset(value) -> int | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return int(value / 1000 if value > 1e11 else value)
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()) or None


def _pool_of(text: str) -> tuple[str, str]:
    lower = text.lower()
    for key, label, words in AGY_POOLS:
        if any(word in lower for word in words):
            return key, label
    return "", ""


def parse_agy_pools(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Every quota pool in `agy /usage --output-format json`, in display
    priority (Argon, Claude/GPT, Gemini, then unrecognised groups). Each pool
    keeps all distinct windows. Its top-level figures still describe the
    binding window for the compact menus and tray ring."""
    data = payload.get("command", {}).get("data", {}) if isinstance(payload.get("command"), dict) else {}
    pools: dict[str, dict[Any, dict[str, Any]]] = {}
    for group in data.get("groups", []) or []:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or group.get("title") or group.get("id") or "")
        for bucket in group.get("buckets", []) or []:
            if not isinstance(bucket, dict) or bucket.get("remaining_fraction") is None:
                continue
            bucket_text = " ".join(str(bucket.get(name) or "") for name in ("id", "name", "display_name", "label", "title"))
            # A bucket naming its own model family wins over the group it sits in.
            key, label = _pool_of(bucket_text)
            if not key:
                key, label = _pool_of(group_name)
            if not key:
                key = label = group_name.removesuffix(" Models").strip() or str(bucket.get("id") or "其他")
            remaining = max(0.0, min(100.0, float(bucket["remaining_fraction"]) * 100.0))
            explicit = bucket.get("window_minutes")
            window = explicit if isinstance(explicit, int) and explicit > 0 else None
            window = window or _bucket_window(bucket_text + " " + str(bucket.get("window") or ""))
            entry = {"key": key, "label": label, "remaining_percent": remaining, "used_percent": 100.0 - remaining,
                     "resets_at": _bucket_reset(bucket.get("reset_time") or bucket.get("resets_at")),
                     "window_minutes": window, "bucket": str(bucket.get("id") or "")}
            windows = pools.setdefault(key, {})
            period = window or entry["bucket"]
            current = windows.get(period)
            if current is None or remaining < current["remaining_percent"]:
                windows[period] = entry
    order = {key: index for index, (key, _, _) in enumerate(AGY_POOLS)}
    result = []
    for key in sorted(pools, key=lambda key: order.get(key, len(order))):
        windows = sorted(pools[key].values(), key=lambda item: item["window_minutes"] or float("inf"))
        binding = binding_window({"windows": windows})
        result.append(dict(binding, windows=windows))
    return result


def parse_agy_usage_json(payload: dict[str, Any]) -> dict[str, Any]:
    pools = parse_agy_pools(payload)
    if not pools:
        raise ValueError("Agy /usage JSON 未找到额度池")
    first = pools[0]
    return {
        "used_percent": first["used_percent"],
        "remaining_percent": first["remaining_percent"],
        "resets_at": first["resets_at"],
        "window_minutes": first["window_minutes"] or 300,
        "pool": first["label"],
        "pools": pools,
    }


# agy writes a log for every run (cli-YYYYMMDD_HHMMSS.log, local start time)
# naming the Google account it signed in with; /usage itself does not say.
AGY_LOG_DIR = Path.home() / ".gemini" / "antigravity-cli" / "log"
AGY_ACCOUNT_RE = re.compile(r"applyAuthResult: email=([^,\s]+)")


def account_key(email: str) -> str:
    """A short stable fingerprint of an account, so the address itself is
    never stored or synced."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:12]


def mask_email(email: str) -> str:
    """The address as the settings window shows it, enough to tell accounts
    apart: abc•••yz@example.com."""
    name, at, domain = email.strip().partition("@")
    if not at:
        return ""
    return f"{name[:3]}•••{name[-2:]}@{domain}" if len(name) > 6 else f"{name[:1]}•••@{domain}"


def agy_account(started: float, finished: float, log_dir: Path | str | None = None) -> str | None:
    """The account (account_key) an `agy --print /usage` run between
    `started` and `finished` used, from that run's log. None when no log of
    a /usage run begun then names one, or the ones found disagree."""
    folder = Path(log_dir) if log_dir is not None else AGY_LOG_DIR
    first, last = ("cli-" + time.strftime("%Y%m%d_%H%M%S", time.localtime(moment)) for moment in (started - 2, finished + 1))
    try:
        names = [entry.name for entry in os.scandir(folder)
                 if entry.name.startswith("cli-") and entry.name.endswith(".log") and first <= entry.name[:19] <= last]
    except OSError:
        return None
    found = {account for account in (agy_account_in(folder / name) for name in names) if account}
    return found.pop() if len(found) == 1 else None


def agy_account_in(path: Path | str) -> str | None:
    """The account (account_key) named by one /usage run's log; None when
    the log is missing or is not of a /usage run."""
    email = agy_email_in(path)
    return account_key(email) if email else None


def agy_email_in(path: Path | str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read(1_000_000)
    except OSError:
        return None
    match = AGY_ACCOUNT_RE.search(text)
    return match.group(1) if match and "running slash command /usage" in text else None


# agy never removes the logs in AGY_LOG_DIR: a read every two minutes left
# ~1,000 a day (12,000 files, 190 MB in two weeks). Each read now sends its
# log to a temporary file of ours (--log-file), read for the account and
# deleted. An agy without the flag says so at once; it then keeps its folder.
_AGY_LOG_FLAG = {"known": True}

# An `agy --print` that cannot sign in silently (no network in a dark wake, a
# locked keychain) opens Google's sign-in page and waits for the code on its
# own stdin: nobody can answer it, so the page asked for a sign-in that was
# neither needed nor possible. It starts the opener found on PATH; a
# do-nothing one ahead of it keeps a background read from showing the page.
AGY_HOST = "oauth2.googleapis.com"
AGY_OPENERS = {"darwin": "open", "linux": "xdg-open"}
AGY_OFFLINE = "网络未连接"
AGY_SIGN_IN = "登录未成功；若持续，请在终端运行 agy 登录"
_AGY_OPENER_SCRIPT = "#!/bin/sh\n# Circlow: keeps background `agy` reads from opening a sign-in page.\nexit 0\n"


def agy_offline() -> bool:
    """Google's sign-in host has no address: agy could not sign in either.
    Behind a proxy the name may only resolve there, so it is not asked."""
    if urllib.request.getproxies():
        return False
    try:
        socket.getaddrinfo(AGY_HOST, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return True
    except OSError:
        pass
    return False


def agy_quiet_folder(folder: Path | str | None = None) -> Path | None:
    """The folder holding the do-nothing opener, made on first use."""
    name = AGY_OPENERS.get(sys.platform)
    if name is None:
        return None
    if folder is None:
        import app_identity
        folder = app_identity.data_dir() / "agy-quiet"
    target = Path(folder) / name
    try:
        if not (os.access(target, os.X_OK) and target.read_text(encoding="utf-8") == _AGY_OPENER_SCRIPT):
            target.parent.mkdir(parents=True, exist_ok=True)
            fresh = target.with_name(f"{name}.{os.getpid()}.tmp")
            fresh.write_text(_AGY_OPENER_SCRIPT, encoding="utf-8")
            fresh.chmod(0o755)
            os.replace(fresh, target)
    except (OSError, UnicodeDecodeError):
        return None
    return target.parent


def agy_env(folder: Path | str | None = None) -> dict[str, str]:
    """The environment of a background read: no self-update (one cut short by
    our time limit fails half-way; only "true" counts) and no sign-in page
    (Grok's reads run in it too)."""
    env = os.environ.copy()
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    quiet = agy_quiet_folder(folder)
    if quiet is not None:
        env["PATH"] = os.pathsep.join([str(quiet), env.get("PATH") or os.defpath])
    return env


def agy_wants_sign_in(log_file: Path | None) -> bool:
    """That read went on to ask for a sign-in (its log says so)."""
    if log_file is None:
        return False
    try:
        with open(log_file, encoding="utf-8", errors="replace") as handle:
            return "triggering interactive OAuth" in handle.read(1_000_000)
    except OSError:
        return False


def _agy_process(executable: str, env: dict, timeout: float, log_file: Path | None):
    import process_jail
    extra = ["--log-file", str(log_file)] if log_file is not None else []
    return process_jail.run(
        [executable, *extra, "--print", "/usage", "--output-format", "json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=env,
    )


def run_agy_usage(executable: str, timeout: float = 18.0, log_dir: Path | str | None = None) -> dict[str, Any]:
    if agy_offline():
        raise RuntimeError(AGY_OFFLINE)
    env = agy_env()
    started = time.time()
    log_file = None
    if _AGY_LOG_FLAG["known"]:
        handle, name = tempfile.mkstemp(prefix="agy-usage-", suffix=".log", dir=log_dir)
        os.close(handle)
        log_file = Path(name)
    try:
        process = _agy_process(executable, env, timeout, log_file)
        if (log_file is not None and process.returncode != 0
                and "not defined" in (process.stderr or "") and "log-file" in process.stderr):
            _AGY_LOG_FLAG["known"] = False
            log_file.unlink(missing_ok=True)
            log_file = None
            process = _agy_process(executable, env, timeout, None)
        if process.returncode != 0:
            if agy_wants_sign_in(log_file):
                raise RuntimeError(AGY_SIGN_IN)
            raise RuntimeError(process.stderr.strip() or f"agy 退出码 {process.returncode}")
        payload = json.loads(process.stdout)
        if payload.get("status") != "SUCCESS":
            raise RuntimeError(str(payload.get("response") or "agy /usage 未成功"))
        parsed = parse_agy_usage_json(payload)
        email = agy_email_in(log_file) if log_file is not None else None
        parsed["account"] = account_key(email) if email else (
            agy_account(started, time.time()) if log_file is None else None)
        parsed["account_name"] = mask_email(email or "")
        return parsed
    except subprocess.TimeoutExpired:
        if agy_wants_sign_in(log_file):
            raise RuntimeError(AGY_SIGN_IN) from None
        raise
    finally:
        if log_file is not None:
            try:
                log_file.unlink(missing_ok=True)
            except OSError:
                pass


# ----- Claude Code ---------------------------------------------------------------
#
# `/usage` in Claude Code (subscription plans) renders, per window:
#
#   Current session
#   █████████▌                                   19% used
#   Resets 5pm (Asia/Shanghai)
#
#   Current week (all models)
#   ███▌                                         7% used
#   Resets Oct 23, 3:30pm (Asia/Shanghai)
#
# plus model-specific weekly windows.  We read the session (5 h) window as the
# primary and "week (all models)" as the secondary window.

CLAUDE_SECTION_RE = re.compile(r"current\s+(session|week)\b[^\n]*", re.I)
CLAUDE_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(used|left|remaining)", re.I)
CLAUDE_RESET_RE = re.compile(r"resets?\s+(?:at\s+|on\s+)?([^\n]+)", re.I)
CLAUDE_READY_RE = re.compile(r"for\s+shortcuts|/help\s+for\s+help|bypass\s+permissions|accept\s+edits", re.I)
CLAUDE_TRUST_RE = re.compile(r"do\s+you\s+trust\s+the\s+files", re.I)
# The workspace dialog now opens on "No, exit": step down to "Yes" first.
CLAUDE_TRUST_NO_RE = re.compile(r"❯\s*no,\s*exit", re.I)
CLAUDE_TRUST_YES_RE = re.compile(r"❯\s*yes,\s*i\s+trust\s+this\s+folder", re.I)
# "The usage page is rate limited until 6:30pm."
CLAUDE_FAILED_RE = re.compile(r"usage\s+page\s+is\s+rate\s+limited(?:\s+until\s+([^.\n]+))?", re.I)
# The page opens on the figures of its last visit, then loads: "Refreshing
# usage…". When that fails it keeps them: "Showing last-known usage as of 55m
# ago (rate limited until 4:32pm)".
CLAUDE_UNFINISHED = "Claude 用量页一直没有刷新完"
CLAUDE_BUSY_RE = re.compile(r"refreshing\s+usage", re.I)
CLAUDE_SAVED_RE = re.compile(
    r"showing\s+last-known\s+usage(?:\s+as\s+of\s+(?P<when>[^(\n]+))?(?:\s*\((?P<why>[^)\n]*))?", re.I)
CLAUDE_TIME_RE = re.compile(
    r"^(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?"
    r"(?:(?P<month>[a-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s*(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?",
    re.I,
)
# A reset card the user has not spent, on the same page: "plus a limit reset
# to use by Dec 24 at clau.de/reset". A bare date runs to the end of that day
# in Pacific time (Anthropic's terms). Resets of one model or of the 5 hours
# alone are worded otherwise and not read.
CLAUDE_CARD_RE = re.compile(
    r"\b(?:limit|free|usage)\s+reset\s+to\s+use\s+by\s+([a-z]{3,9})\.?\s+(\d{1,2})\b"
    r"(?:,?\s+(?:at\s+)?(\d{1,2}(?::\d{2})?\s*[ap]m)\b)?", re.I)
CLAUDE_CARD_ZONE = "America/Los_Angeles"
CLAUDE_CARD_AHEAD = 60 * 86400          # further off: last year's date read as the next one
MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


def _zone(name: str | None):
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # tzdata missing or unknown name: fall back to local time
        return None


def parse_claude_reset(value: str, now: datetime | None = None, within: float | None = None) -> int | None:
    """'5pm (Asia/Shanghai)', 'Oct 23, 3:30pm (UTC)', '15:00' -> epoch seconds.

    A bare time already past means tomorrow, unless that is further off than
    `within` seconds (a window's length): then it is the reset that just
    happened, and the past moment is returned."""
    value = value.strip()
    zone_match = re.search(r"\(([A-Za-z]+(?:/[A-Za-z0-9_+\-]+)*)\)", value)
    zone = _zone(zone_match.group(1)) if zone_match else None
    body = value[:zone_match.start()].strip() if zone_match else value
    match = CLAUDE_TIME_RE.match(body)
    if not match:
        return None
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    ampm = (match["ampm"] or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    now = now or datetime.now(timezone.utc)
    current = now.astimezone(zone) if zone else now.astimezone()
    if match["month"]:
        month = MONTHS.get(match["month"][:3].lower())
        if not month:
            return None
        try:
            moment = current.replace(month=month, day=int(match["day"]), hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            return None
        if moment < current - timedelta(days=1):  # e.g. "Jan 2" seen on Dec 30
            moment = moment.replace(year=moment.year + 1)
    else:
        moment = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment <= current - timedelta(minutes=1) and (
                within is None or moment + timedelta(days=1) - current <= timedelta(seconds=within)):
            moment += timedelta(days=1)
    return int(moment.timestamp())


def parse_claude_card(text: str, now: datetime | None = None) -> float | None:
    """When the reset card named on the /usage page expires. None without the
    notice, which says nothing: the page also leaves it out while a card is held."""
    match = CLAUDE_CARD_RE.search(clean_terminal_text(text))
    if match is None or _zone(CLAUDE_CARD_ZONE) is None:
        return None
    now = now or datetime.now(timezone.utc)
    until = parse_claude_reset(f"{match[1]} {match[2]}, {match[3] or '11:59pm'} ({CLAUDE_CARD_ZONE})", now)
    return float(until) if until and 0 < until - now.timestamp() <= CLAUDE_CARD_AHEAD else None


def _claude_sections(text: str) -> dict[str, str]:
    clean = clean_terminal_text(text)
    matches = list(CLAUDE_SECTION_RE.finditer(clean))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(clean)
        heading = match.group(0).lower()
        if match.group(1).lower() == "session":
            name = "session"
        elif "all models" in heading or "(" not in heading:
            name = "week"
        else:
            name = "week:" + heading.split("(", 1)[1].split(")", 1)[0].strip()
        # The TUI redraws; the latest rendering of a section wins.
        sections[name] = clean[match.end():end]
    return sections


def _claude_window(body: str, now: datetime | None = None, minutes: int | None = None) -> tuple[float | None, int | None]:
    """(used %, reset) of one /usage section. A section whose reset has
    already passed still shows the window that ended (/usage trails the
    account for a few minutes after a reset): that window is over, so the
    reading is a fresh one, unused with no reset yet, as the status line
    reports it too."""
    percent = CLAUDE_PERCENT_RE.search(body)
    used = None
    if percent:
        value = max(0.0, min(100.0, float(percent.group(1))))
        used = value if percent.group(2).lower() == "used" else 100.0 - value
    match = CLAUDE_RESET_RE.search(body)
    now = now or datetime.now(timezone.utc)
    reset = parse_claude_reset(match.group(1), now, minutes * 60 + 600 if minutes else None) if match else None
    if used is not None and reset is not None and reset <= now.timestamp():
        return 0.0, None
    return used, reset


def claude_saved_age(text: str) -> tuple[float, str] | None:
    """(age in seconds, note for the user) when the page shows figures it had
    before instead of the account's now; None for a loaded page. The age is
    rounded up, so they never pass for newer than they are. Raises when the
    page does not say how old they are."""
    clean = clean_terminal_text(text)
    saved = CLAUDE_SAVED_RE.search(clean)
    if saved is None:
        if CLAUDE_BUSY_RE.search(clean):
            raise RuntimeError(CLAUDE_UNFINISHED)
        return None
    limited = re.search(r"rate\s+limited(?:\s+until\s+(.+))?", saved["why"] or "", re.I)
    note = ("Claude 用量页没能刷新" if limited is None else
            "Claude 用量页暂时限流" + (f"，{limited[1].strip()} 后恢复" if limited[1] else ""))
    when, units = saved["when"] or "", {"d": 86400, "h": 3600, "m": 60, "s": 1}
    parts = [(int(count), units[unit.lower()]) for count, unit in re.findall(r"(\d+)\s*([dhms])", when, re.I)]
    if parts:
        return float(sum(count * size for count, size in parts) + min(size for _count, size in parts)), note
    if re.search(r"just\s+now|moment", when, re.I):
        return 60.0, note
    raise RuntimeError(note)


def claude_usage_complete(text: str) -> bool:
    """Both windows with their figures, and the reset of one in use: its line
    is drawn after the figure. (An unused window may have no reset.)"""
    sections = _claude_sections(text)
    for name in ("session", "week"):
        body = sections.get(name, "")
        used, _reset = _claude_window(body)
        if used is None or (used > 0 and not CLAUDE_RESET_RE.search(body)):
            return False
    return True


def parse_claude_usage(text: str) -> dict[str, Any]:
    sections = _claude_sections(text)
    now = datetime.now(timezone.utc)
    session_used, session_reset = _claude_window(sections.get("session", ""), now, 300)
    week_used, week_reset = _claude_window(sections.get("week", ""), now)
    if session_used is None and week_used is None:
        raise ValueError("Claude /usage 未找到订阅额度（API Key 计费账号没有 5 小时/每周额度）")
    result: dict[str, Any] = {
        "used_percent": session_used,
        "remaining_percent": None if session_used is None else 100.0 - session_used,
        "resets_at": session_reset,
        "window_minutes": 300,
        "reset_card_until": parse_claude_card(text, now),
    }
    saved = claude_saved_age(text)
    if saved is not None:
        result["age_seconds"], result["age_note"] = saved
    if week_used is not None:
        result.update({
            "secondary_used_percent": week_used,
            "secondary_remaining_percent": 100.0 - week_used,
            "secondary_resets_at": week_reset,
            "secondary_window_minutes": 10080,
        })
    return result


def _claude_probe_dir() -> str:
    """An empty, app-owned folder: trusting it grants Claude Code nothing."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "Circlow", "claude-probe")
    os.makedirs(folder, exist_ok=True)
    return folder


CLAUDE_PROBE = UsageProbe(
    name="Claude Code",
    ready=CLAUDE_READY_RE,
    found=CLAUDE_PERCENT_RE,
    complete=claude_usage_complete,
    missing="订阅额度（Current session / Current week）",
    # The shortcuts hint can appear before Claude accepts /usage. Never
    # resend in the same terminal: /usage/usage can become a model request.
    warmup=6.0,
    ready_after=8.0,
    retry_every=None,
    env=claude_probe_env,
    settle=2.0,
    # The folder is the empty claude-probe one. Newer Claude Code redraws only
    # the ❯ marker after ↓, so "❯ Yes, I trust" never shows: confirm after a
    # pause. The dialog appears while Claude Code still queries the terminal
    # and drops keys sent at once, so wait before ↓ and let it move before ⏎.
    answers=((CLAUDE_TRUST_RE, "\r"), (CLAUDE_TRUST_NO_RE, (1.5, "\x1b[B", 0.6, "\r")), (CLAUDE_TRUST_YES_RE, "\r")),
    cwd=_claude_probe_dir,
    failed=CLAUDE_FAILED_RE,
    failure="Claude 用量页暂时限流",
    detail="，{} 后恢复",
    screen=True,
    busy=CLAUDE_BUSY_RE,
)
# No MCP servers, no IDE hookup: the session only needs to render /usage.
# With bypassPermissions as the user's default, Claude Code first asks whether
# to switch the default to auto mode, preselecting "Yes"; a probe must never
# answer that, so its own session runs with the plain default mode. (Windows
# may start Claude through a .cmd shim that mangles the JSON quoting.)
CLAUDE_ARGS = ["--strict-mcp-config"] + (
    # Keep OAuth, but don't run the user's SessionStart hooks, plugins or
    # status line in the temporary session (including session-env files).
    ["--safe-mode", "--settings", '{"permissions":{"defaultMode":"default"}}'] if os.name != "nt" else [])
