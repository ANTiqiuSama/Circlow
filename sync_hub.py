"""Multi-device sync through the hub on the Instabox box (sync_server.py).

Each device puts one payload of its own figures and reads everyone's back:
- quota readings, which belong to the account and not the device, so the
  newest reading from any device is taken (only ever newer than the one
  shown; a failed read elsewhere never replaces a good one here);
- this device's hourly output totals, which the others add to their usage
  insights as another device's work (a machine that changed its name is
  counted once: drop_twins);
- the weekly ledger, merged week by week;
- (Windows) the Codex models it is offered, for codex_upkeep on the Mac;
- Luma Center's hardware readings, when it runs here, for the status site.

Only numbers, model names and fan names leave the machine: no conversation text, paths or credentials.
The hub sits behind Instabox's gate for private ports ("Authorization:
Bearer <link token>") and checks its own token ("X-Sync-Token"). Settings
come from sync.json in the data folder, or CIRCLOW_SYNC_URL /
_SYNC_LINK_TOKEN / _SYNC_TOKEN / _SYNC_DEVICE. While the box is paused or
cooling down every call fails; the loop backs off and both sides go on
locally.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import quota_sources
from quota_sources import QuotaSnapshot

log = logging.getLogger("Circlow")
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Circlow"
CONFIG_PATH = DATA_DIR / "sync.json"
DEVICE_FILE = "sync-device.txt"     # beside sync.json on the Mac: the name it first synced under
SYNC_EVERY = 120          # seconds between rounds
HEARTBEAT = 600           # an unchanged payload is still sent this often
BACKOFF = (120, 300, 600)  # after 1, 2, 3+ failed rounds
TIMEOUT = 60              # a paused box can take ~45 s to wake on a request
COOLDOWN_MARGIN = 5       # seconds past the end of a cool-down before the first call
COOLDOWN_MAX = 6 * 3600   # a stated cool-down longer than this is not believed
USAGE_DAYS = 8
# Two records are one machine under two names when they hold the same output hour by hour: at least
# TWIN_HOURS settled hours in common, and TWIN_SHARE of those equal to the token.
TWIN_HOURS = 2
TWIN_SHARE = 0.8
# Live TPS: while any device is working, every LIVE_ACTIVE seconds; otherwise
# every LIVE_IDLE. A device not heard from for LIVE_FRESH seconds (by the
# hub's clock) no longer counts. A reply's speed is shown for SAMPLE_AGE
# seconds, as tps_sources does for local replies.
LIVE_ACTIVE = 3
LIVE_IDLE = 30
LIVE_FRESH = 90
LIVE_TIMEOUT = 15
SAMPLE_AGE = 300
SNAPSHOT_FIELDS = {field.name for field in dataclasses.fields(QuotaSnapshot)}
# Luma Center's status file (StatusExport.cs / StatusExport.swift): carried along when Luma wrote it
# within LUMA_FRESH seconds, so the status site can draw this machine. Larger files are not read.
LUMA_FRESH = 600
LUMA_MAX_BYTES = 256 * 1024
LUMA_FIELDS = ("schema", "platform", "written_at", "interval", "current", "minutes")


def luma_path() -> Path:
    """Next to Luma's own settings: %LOCALAPPDATA%/Luma Center on Windows, ~/Library/Application
    Support/Luma Center on the Mac (mac_menu points LOCALAPPDATA there)."""
    default = Path.home() / ("Library/Application Support" if sys.platform == "darwin" else "AppData/Local")
    return Path(os.environ.get("LOCALAPPDATA") or default) / "Luma Center" / "luma-status.json"


def luma_status(now: float, path: Path | None = None) -> dict | None:
    """Luma's newest readings and its last hour as minute means, when the file is fresh; else None.
    Only the known fields are passed on, and nothing is added to them."""
    path = path or luma_path()
    try:
        if path.stat().st_size > LUMA_MAX_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    written = data.get("written_at") if isinstance(data, dict) else None
    if not isinstance(written, (int, float)) or not -60 <= now - written <= LUMA_FRESH:
        return None
    return {key: data[key] for key in LUMA_FIELDS if key in data}


def load_config(path: Path = CONFIG_PATH) -> dict | None:
    """{"url", "link_token", "token", "device"}, or None when sync is not set up."""
    config: dict = {}
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        config = {}
    for key, name in (("url", "URL"), ("link_token", "LINK_TOKEN"), ("token", "TOKEN"), ("device", "DEVICE")):
        value = os.environ.get(f"CIRCLOW_SYNC_{name}")
        if value:
            config[key] = value
    if not config.get("url") or not config.get("token"):
        return None
    config["url"] = str(config["url"]).rstrip("/")
    config["device"] = device_id(config.get("device") or "") if config.get("device") or sys.platform != "darwin" \
        else kept_device_id(path.with_name(DEVICE_FILE))
    return config


def device_id(name: str = "") -> str:
    """A stable id the hub accepts: the configured name, else this computer's."""
    raw = name or f"{'mac' if sys.platform == 'darwin' else 'win'}-{socket.gethostname()}"
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", raw).strip("-.")[:64]
    return cleaned or "device"


def kept_device_id(path: Path) -> str:
    """The name this Mac first synced under. macOS changes the host name with
    the network ("MacBook-Pro.local", "MacBookPro"), and each one would be
    listed as another device, its output counted again."""
    try:
        kept = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        kept = ""
    if kept:
        return device_id(kept)
    device = device_id()
    try:
        path.write_text(device, encoding="utf-8")
    except OSError as error:
        log.warning("sync: device name not saved (%s)", type(error).__name__)
    return device


def device_label() -> str:
    kind = "Mac" if sys.platform == "darwin" else ("Windows" if sys.platform == "win32" else "Linux")
    return f"{kind} · {socket.gethostname()}"


class HubClient:
    def __init__(self, config: dict, opener: Callable = urllib.request.urlopen):
        self.config = config
        self.opener = opener

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT) -> dict:
        headers = {"X-Sync-Token": self.config["token"], "Accept": "application/json"}
        if self.config.get("link_token"):
            headers["Authorization"] = f"Bearer {self.config['link_token']}"
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.config["url"] + path, data=data, headers=headers, method=method)
        with self.opener(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")

    def put(self, device: str, payload: dict) -> None:
        self._call("PUT", f"/v1/devices/{device}", payload)

    def get_all(self) -> dict[str, dict]:
        return self._call("GET", "/v1/devices").get("devices", {})

    def put_live(self, device: str, payload: dict) -> None:
        self._call("PUT", f"/v1/live/{device}", payload, timeout=LIVE_TIMEOUT)

    def get_live(self) -> tuple[dict[str, dict], float]:
        """Every device's live TPS and the hub's clock."""
        answer = self._call("GET", "/v1/live", timeout=LIVE_TIMEOUT)
        return answer.get("live", {}), float(answer.get("now") or time.time())


def snapshot_payload(snapshots: dict[str, QuotaSnapshot | None]) -> dict[str, dict]:
    """The readings worth sharing: real ones, not failures or placeholders."""
    return {provider: snapshot.to_dict() for provider, snapshot in snapshots.items()
            if snapshot is not None and not snapshot.error and not snapshot.stale and not snapshot.held
            and snapshot.updated_at and snapshot.used_percent is not None}


def snapshot_from(fields: Any) -> QuotaSnapshot | None:
    """A QuotaSnapshot from another device's payload, or None when malformed."""
    if not isinstance(fields, dict):
        return None
    try:
        values = {key: value for key, value in fields.items() if key in SNAPSHOT_FIELDS}
        if fields.get("credits_unlimited") is True:
            values["credits_balance"] = float("inf")
        snapshot = QuotaSnapshot(**values)
    except TypeError:
        return None
    if not isinstance(snapshot.updated_at, (int, float)) or not snapshot.provider:
        return None
    return snapshot


def _claude_startup_sample(item: QuotaSnapshot, now: float) -> bool:
    """A startup placeholder has no trusted account or sample time of its own."""
    at = item.updated_at
    if (type(at) not in (int, float) or not now - quota_sources.CLAUDE_NATIVE_FRESH_SECONDS < at <= now
            or at < quota_sources.ACCOUNT_SINCE.get("claude", 0)
            or not item.account or item.account != quota_sources.accounts.key("claude")):
        return False

    def valid(used, left, reset, minutes):
        if not all(type(n) in (int, float) and 0 <= n <= 100 for n in (used, left)):
            return False
        if abs(used + left - 100) > 1e-6:
            return False
        if reset is None:
            return used == 0
        return type(reset) in (int, float) and now < reset <= at + minutes * 60 + 600

    if item.window_minutes != 300 or not valid(item.used_percent, item.remaining_percent, item.resets_at, 300):
        return False
    week = (item.secondary_used_percent, item.secondary_remaining_percent, item.secondary_resets_at)
    if item.secondary_window_minutes is None:
        return week == (None, None, None)
    return item.secondary_window_minutes == 10080 and valid(*week, 10080)


def _hour_cells(payload: Any) -> dict[tuple[str, int], tuple[int, int]]:
    """{(provider, hour): (tokens, replies)} of a payload's usage, without the
    empty and unreadable ones."""
    cells = {}
    usage = payload.get("usage") if isinstance(payload, dict) else None
    for provider, rows in (usage.items() if isinstance(usage, dict) else ()):
        for hour, value in (rows.items() if isinstance(rows, dict) else ()):
            try:
                cell = int(value[0]), int(value[1])
                if any(cell):
                    cells[str(provider), int(hour)] = cell
            except (TypeError, ValueError, IndexError, KeyError):
                continue
    return cells


def same_machine(newer: dict, older: dict) -> bool:
    """Whether two devices' payloads come from one machine that changed its
    name. Every device counts its own logs, so two machines never agree to the
    token hour after hour. The older record's last hour was still being
    counted when it was sent, so it is left out."""
    if not newer.get("platform") or newer.get("platform") != older.get("platform"):
        return False
    now, before = _hour_cells(newer), _hour_cells(older)
    if not before:
        return False
    last = max(hour for _provider, hour in before)
    shared = [cell for cell in now.keys() & before.keys() if cell[1] < last]
    equal = sum(now[cell] == before[cell] for cell in shared)
    return equal >= TWIN_HOURS and equal >= TWIN_SHARE * len(shared)


def drop_twins(devices: dict[str, dict], me: str, mine: dict) -> dict[str, dict]:
    """The hub's records with each machine listed once. The hub keeps a name
    for 30 days after its last use, so a renamed machine's old record would
    have its output added a second time. The newest record stays, and takes
    over the hours only the old one still has; `mine`, this device's own
    payload, needs none of them."""
    def received(item: tuple[str, Any]) -> float:
        value = item[1].get("received_at") if isinstance(item[1], dict) else None
        return float(value) if isinstance(value, (int, float)) else 0.0

    kept: dict[str, dict] = {}
    for device, record in sorted(devices.items(), key=received, reverse=True):
        payload = record.get("payload") if isinstance(record, dict) else None
        if device == me or not isinstance(payload, dict):
            kept[device] = record
            continue
        if same_machine(mine, payload):
            continue
        twin = next((name for name, other in kept.items() if name != me and isinstance(other, dict)
                     and isinstance(other.get("payload"), dict) and same_machine(other["payload"], payload)), None)
        if twin is None:
            kept[device] = record
            continue
        newest = kept[twin]["payload"]
        usage = {provider: dict(rows) for provider, rows in newest["usage"].items() if isinstance(rows, dict)}
        have = _hour_cells(newest)
        for (provider, hour), cell in _hour_cells(payload).items():
            if (provider, hour) not in have:
                usage.setdefault(provider, {})[str(hour)] = list(cell)
        kept[twin] = {**kept[twin], "payload": {**newest, "usage": usage}}
    return {device: kept[device] for device in devices if device in kept}


def merge_snapshots(payloads: dict[str, dict], me: str, current: dict[str, QuotaSnapshot | None],
                    accept: Callable[[str, QuotaSnapshot, str], bool]) -> list[tuple[str, QuotaSnapshot]]:
    """Offer every other device's readings that are newer than the one shown
    here (`current`, by updated_at) to `accept` (provider, snapshot, source);
    returns the ones it took. A reading this device passed on comes back no
    newer, so nothing bounces between devices."""
    taken = []
    initial = current.get("claude")
    loading = (initial is not None and initial.error == "正在读取…" and not initial.held
               and initial.used_percent is None and initial.remaining_percent is None
               and initial.secondary_used_percent is None and initial.secondary_remaining_percent is None)
    for device, record in payloads.items():
        if device == me or not isinstance(record, dict):
            continue
        payload = record.get("payload") or {}
        for provider, fields in (payload.get("snapshots") or {}).items():
            if provider not in current:
                continue
            snapshot = snapshot_from(fields)
            if snapshot is None or snapshot.error or snapshot.stale or snapshot.held or snapshot.provider != provider:
                continue
            shown = current.get(provider)
            # The loading timestamp is not a reading. Validate every candidate
            # in this first batch, but only bypass ordering until one is taken.
            startup = provider == "claude" and loading
            if startup and not _claude_startup_sample(snapshot, time.time()):
                continue
            if (shown is not None and not (startup and shown is initial)
                    and (snapshot.updated_at or 0) <= (shown.updated_at or 0)):
                continue
            if shown is not None and shown.account:
                if quota_sources.other_account(snapshot, shown):
                    continue      # the other device is signed in to another account
                if not snapshot.account:      # an older build: the same account, unless this device just left it
                    if provider in quota_sources.ACCOUNT_SINCE:
                        continue
                    snapshot = dataclasses.replace(snapshot, account=shown.account)
            if accept(provider, snapshot, f"sync:{device}"):
                taken.append((provider, snapshot))
                current[provider] = snapshot
    return taken


class SyncLoop:
    """One round every SYNC_EVERY seconds: put this device's payload (when it
    changed, or every HEARTBEAT), then read everyone's and hand them to
    `merge`. Failures back off; status() says how it is going."""

    def __init__(self, client: HubClient, device: str, collect: Callable[[float], dict],
                 merge: Callable[[dict[str, dict], float], None]):
        self.client, self.device = client, device
        self.collect, self.merge = collect, merge
        self.sent_signature = ""
        self.sent_at = 0.0
        self.failures = 0
        self.last_ok = 0.0
        self.last_error = ""
        self.devices: dict[str, str] = {}       # device -> label, from the last read
        self.next_at = 0.0
        self.cooling_until = 0.0                # the hub's machine is in its forced cool-down until then
        self.lock = threading.Lock()

    def tick(self, now: float) -> bool:
        """One round; True when it reached the hub."""
        if now < self.next_at:
            return False
        try:
            payload = self.collect(now)
            signature = json.dumps({key: value for key, value in payload.items() if key != "sent_at"}, sort_keys=True, default=str)
            if signature != self.sent_signature or now - self.sent_at >= HEARTBEAT:
                self.client.put(self.device, payload)
                self.sent_signature, self.sent_at = signature, now
            payloads = drop_twins(self.client.get_all(), self.device, payload)
            self.merge(payloads, now)
        except (OSError, ValueError, urllib.error.URLError) as error:
            until = cooldown_end(error, now)
            with self.lock:
                self.failures += 1
                news = until is not None and abs(until - self.cooling_until) > 60
                self.cooling_until = until or 0.0
                self.last_error = "服务器冷却中" if until else _reason(error)
                # A cooling machine answers nothing until it is back: wait for that, not the back-off.
                self.next_at = until + COOLDOWN_MARGIN if until else now + BACKOFF[min(self.failures, len(BACKOFF)) - 1]
            if until:
                if news:
                    log.info("sync: hub machine cooling down until %s; next try then",
                             time.strftime("%H:%M:%S", time.localtime(until)))
            elif self.failures in (1, 4) or self.failures % 20 == 0:
                log.info("sync: hub unreachable (%s); next try in %.0f s", self.last_error, self.next_at - now)
            return False
        with self.lock:
            if self.failures:
                log.info("sync: hub reachable again after %d failed rounds", self.failures)
            self.failures, self.last_error, self.last_ok, self.cooling_until = 0, "", now, 0.0
            self.devices = {device: str(((record.get("payload") or {}).get("label")) or device)
                            for device, record in payloads.items() if isinstance(record, dict)}
            self.next_at = now + SYNC_EVERY
        return True

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick(time.time())
            except Exception:
                log.exception("sync round failed")
            stop.wait(10)

    def status(self, now: float | None = None) -> str:
        now = now or time.time()
        with self.lock:
            others = [label for device, label in self.devices.items() if device != self.device]
            if self.failures:
                if self.cooling_until > now:
                    when = time.strftime("%H:%M", time.localtime(self.cooling_until))
                    return f"同步服务器冷却中，{when} 恢复后自动续上"
                return f"暂时连不上同步服务器（{self.last_error}），{max(0, round((self.next_at - now) / 60))} 分钟后重试"
            if not self.last_ok:
                return "正在连接同步服务器"
            when = time.strftime("%H:%M", time.localtime(self.last_ok))
            return f"{when} 已同步" + (f"；另有 {len(others)} 台设备：{'、'.join(others)}" if others else "；暂无其他设备")


# ----- live TPS: the same figure on every device -----------------------------------------

def live_payload(performance: dict, now: float, label: str = "") -> dict:
    """This device's own TPS per source, for the hub's live channel. Ages, not
    timestamps, so the devices' clocks never have to agree."""
    providers = {}
    for provider, data in (performance.get("providers") or {}).items():
        sample = data.get("last_sample_at")
        age = round(now - sample, 2) if sample else None
        active = int(data.get("active_sessions") or 0)
        tokens = int(data.get("output_tokens_60") or 0)
        if active or tokens or (age is not None and age <= SAMPLE_AGE):
            providers[provider] = {"active": active, "tps": data.get("display_tps"), "age": age,
                                   "model": data.get("display_model"), "tokens_60": tokens}
    return {"label": label or device_label(), "providers": providers}


def combine(performance: dict, live: dict[str, dict], hub_now: float, me: str, now: float) -> dict:
    """`performance` (this device's, from TpsMonitor.poll) with the other
    devices' live TPS folded in, so every device shows the same figures:

    - the TPS shown is the total: the speeds of every device generating right
      now (working, with a reply in the last SAMPLE_AGE seconds) add up; with
      none generating, the most recent reply's, on whichever device it ran;
    - the 60 s output and the number of working sessions add up;
    - each source keeps this device's own figure as local_tps / local_active
      / local_output_tps_60, and names the other working devices in `devices`.

    Every device applies the same rule to the same numbers, so they agree up
    to one live round (LIVE_ACTIVE seconds)."""
    others = []
    for device, record in (live or {}).items():
        if device == me or not isinstance(record, dict):
            continue
        late = hub_now - float(record.get("received_at") or 0)
        payload = record.get("payload") or {}
        if -5 <= late <= LIVE_FRESH:                  # a few seconds of jitter between hub reads
            others.append((str(payload.get("label") or device), max(0.0, late), payload.get("providers") or {}))
    merged = dict(performance)
    providers = {}
    total = 0
    for provider, data in (performance.get("providers") or {}).items():
        row = dict(data)
        local_tps, local_active, local_tokens = data.get("display_tps"), int(data.get("active_sessions") or 0), int(data.get("output_tokens_60") or 0)
        sample = data.get("last_sample_at")
        best = (now - sample, local_tps, data.get("display_model")) if sample and local_tps is not None else None
        running = [best] if best is not None and local_active and best[0] <= SAMPLE_AGE else []
        active, tokens, devices = local_active, local_tokens, []
        for label, late, rows in others:
            remote = rows.get(provider)
            if not isinstance(remote, dict):
                continue
            try:
                remote_active, remote_tokens = int(remote.get("active") or 0), int(remote.get("tokens_60") or 0)
                remote_tps = None if remote.get("tps") is None else float(remote["tps"])
                age = None if remote.get("age") is None else float(remote["age"]) + late
            except (TypeError, ValueError):
                continue
            active += remote_active
            tokens += remote_tokens
            if remote_tps is not None and age is not None and age <= SAMPLE_AGE:
                if best is None or age < best[0]:
                    best = (age, remote_tps, remote.get("model"))
                if remote_active:
                    running.append((age, remote_tps, remote.get("model")))
            if remote_active or remote_tokens or (remote_tps is not None and age is not None and age <= SAMPLE_AGE):
                devices.append({"label": label, "tps": remote_tps, "active": remote_active})
        row.update(local_tps=local_tps, local_active=local_active, local_output_tps_60=data.get("output_tps_60", 0.0),
                   devices=devices, active_sessions=active, output_tokens_60=tokens, output_tps_60=round(tokens / 60, 2))
        if running:
            # Several devices generating at once: their speeds add up.
            age, _tps, model = min(running, key=lambda item: item[0])
            tps = round(sum(item[1] for item in running), 1)
            row.update(display_tps=tps, generation_tps=tps, display_model=model or data.get("display_model"),
                       last_sample_at=now - age)
        elif best is not None:
            age, tps, model = best
            row.update(display_tps=tps, generation_tps=tps, display_model=model or data.get("display_model"),
                       last_sample_at=now - age)
        providers[provider] = row
        total += tokens
    merged["providers"] = providers
    merged["local_total_output_tps_60"] = performance.get("total_output_tps_60", 0.0)
    merged["total_output_tps_60"] = round(total / 60, 2)
    merged["devices_seen"] = len(others)
    return merged


class LiveLoop:
    """Swaps live TPS with the other devices: every LIVE_ACTIVE seconds while
    any of them (or this one) is working, every LIVE_IDLE otherwise. view()
    gives the last read, adjusted to the hub's clock now."""

    def __init__(self, client: HubClient, device: str, collect: Callable[[float], dict]):
        self.client, self.device, self.collect = client, device, collect
        self.live: dict[str, dict] = {}
        self.hub_now = 0.0
        self.read_at = 0.0
        self.failures = 0
        self.next_at = 0.0
        self.cooling_until = 0.0
        self.lock = threading.Lock()
        self.woken = threading.Event()        # wake(): run() stops waiting

    def busy(self, payload: dict) -> bool:
        if any(row.get("active") for row in (payload.get("providers") or {}).values()):
            return True
        with self.lock:
            late = self.hub_now
            return any(device != self.device and late - float(record.get("received_at") or 0) <= LIVE_FRESH
                       and any(row.get("active") for row in ((record.get("payload") or {}).get("providers") or {}).values()
                               if isinstance(row, dict))
                       for device, record in self.live.items() if isinstance(record, dict))

    def tick(self, now: float) -> bool:
        if now < self.next_at:
            return False
        try:
            payload = self.collect(now)
            self.client.put_live(self.device, payload)
            live, hub_now = self.client.get_live()
        except (OSError, ValueError, urllib.error.URLError) as error:
            until = cooldown_end(error, now)
            self.failures += 1
            self.cooling_until = until or 0.0
            self.next_at = until + COOLDOWN_MARGIN if until else now + BACKOFF[min(self.failures, len(BACKOFF)) - 1]
            return False
        with self.lock:
            self.live, self.hub_now, self.read_at = live, hub_now, now
        self.failures, self.cooling_until = 0, 0.0
        self.next_at = now + (LIVE_ACTIVE if self.busy(payload) else LIVE_IDLE)
        return True

    def wake(self) -> None:
        """This device started working: swap at once rather than at the idle
        pace, unless the hub's machine is cooling down and cannot answer."""
        if time.time() >= self.cooling_until:
            self.next_at = 0.0
            self.woken.set()

    def view(self, now: float) -> tuple[dict[str, dict], float]:
        with self.lock:
            if not self.read_at:
                return {}, now
            return self.live, self.hub_now + (now - self.read_at)

    def run(self, stop: threading.Event) -> None:
        """Sleeps until the next round is due (wake() cuts that short), not
        in half-second steps: an idle device wakes once a round."""
        while not stop.is_set():
            try:
                self.tick(time.time())
            except Exception:
                log.exception("live TPS round failed")
            self.woken.wait(min(LIVE_IDLE, max(0.5, self.next_at - time.time())))
            self.woken.clear()


def cooldown_end(error: Exception, now: float) -> float | None:
    """When the hub's machine is back, if `error` is Instabox's answer for a
    machine in its forced cool-down: HTTP 409 with {"error": {"code":
    "machine_cooldown", "retryAfterSeconds": N, "message": "machine is cooling
    down until <ISO time>"}}. None for any other failure, or when the answer
    names no believable time. Reads the error's body, which can be read once."""
    if not isinstance(error, urllib.error.HTTPError) or error.code != 409:
        return None
    try:
        detail = json.loads(error.read().decode("utf-8", "replace")).get("error")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(detail, dict) or detail.get("code") != "machine_cooldown":
        return None
    seconds = detail.get("retryAfterSeconds")
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 < seconds <= COOLDOWN_MAX:
        return now + float(seconds)                    # relative: the two clocks need not agree
    stated = re.search(r"until (\S+)", str(detail.get("message") or ""))
    if stated:
        try:
            until = datetime.fromisoformat(stated.group(1).rstrip(".,").replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
        if 0 < until - now <= COOLDOWN_MAX:
            return until
    return None


def _reason(error: Exception) -> str:
    if isinstance(error, urllib.error.HTTPError):
        return {401: "令牌无效", 502: "服务器上的同步服务未运行", 503: "服务器暂停或冷却中"}.get(error.code, f"HTTP {error.code}")
    if isinstance(error, (TimeoutError, socket.timeout)) or "timed out" in str(error):
        return "连接超时，服务器可能在冷却"
    return type(error).__name__
