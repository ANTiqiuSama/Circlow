"""Keeping Codex current across devices, with the checking done on Windows.

Windows (ModelWatch): every CHECK_EVERY it asks its own Codex for the model
catalog (`codex debug models`, which refreshes it from the backend; the
cached catalog when that fails) and shares the cloud model names through the
device sync (sync_hub), as `codex_models`. Only model names leave the machine.

macOS (MacUpkeep): checks nothing on its own. When a synced device lists a
model this Mac's Codex does not have yet, its app (ChatGPT.app, bundle
com.openai.codex, which carries the `codex` CLI) is updated once Codex has
been idle for IDLE_MINUTES (judged by the local router's log, which sees
every request of the app and the CLI): when Sparkle already downloaded the
update, quitting the app installs it; otherwise the newest build from the
public appcast is downloaded, checked (signature valid, same Team ID as the
installed app, newer version) and swapped in. Afterwards the local bridge
(the router on 127.0.0.1:11235 that `codex-model on` sets up) is checked,
and when the default model is an astra and a newer astra has appeared, the
default follows it. Every step that changes something posts a notice.
"""
from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("Circlow")

CHECK_EVERY = 6 * 3600           # Windows: how often the catalog is asked for
CHECK_RETRY = 30 * 60            # … and again this soon after a failed ask
IDLE_MINUTES = 30                # Mac: Codex idle this long before its app is restarted
HIDDEN = {"hide"}

APP = Path("/Applications/ChatGPT.app")
BUNDLE = "com.openai.codex"
APPCAST = "https://persistent.oaistatic.com/codex-app-prod/appcast.xml"
ROUTER = ("127.0.0.1", 11235)
ROUTER_URL = "http://127.0.0.1:11235/v1"
ROUTER_LABEL = "com.codex-local.router"


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def version_key(text: str | None) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text or ""))


def catalog_slugs(doc: dict, local: str | None = None) -> list[str]:
    """The cloud models a catalog lists for the picker (hidden ones and the local bridge model left out)."""
    out = []
    for model in (doc or {}).get("models") or []:
        slug = model.get("slug") if isinstance(model, dict) else None
        if slug and model.get("visibility") not in HIDDEN and slug != local and slug not in out:
            out.append(str(slug))
    return out


def newest_astra(slugs) -> str | None:
    astras = [slug for slug in slugs if "astra" in slug]
    return max(astras, key=version_key) if astras else None


def local_slug(home: Path) -> str | None:
    try:
        return json.loads((home / "local-mlx" / "models.json").read_text(encoding="utf-8"))["models"][0]["slug"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def cached_slugs(home: Path) -> list[str] | None:
    try:
        doc = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return catalog_slugs(doc, local_slug(home))


# ----- Windows: the checking side ------------------------------------------------------------

class ModelWatch:
    """The cloud models this device's Codex offers, asked for every CHECK_EVERY
    on a worker thread; `models()` never blocks."""

    def __init__(self, ask: Callable[[], list[str] | None] | None = None, home: Path | None = None):
        self.home = home or codex_home()
        self.ask = ask or self.ask_codex
        self.lock = threading.Lock()
        self.slugs: list[str] = []
        self.checked_at = 0.0
        self.next_at = 0.0
        self.running = False

    def ask_codex(self) -> list[str] | None:
        import process_jail
        import providers
        exe = providers.find_codex()
        if exe:
            try:
                result = process_jail.run([str(exe), "debug", "models"], capture_output=True, text=True,
                                          encoding="utf-8", errors="replace", timeout=90,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                slugs = catalog_slugs(json.loads(result.stdout), local_slug(self.home))
                if slugs:
                    return slugs
            except (OSError, ValueError, subprocess.TimeoutExpired):
                log.info("codex upkeep: `codex debug models` failed; using the cached catalog", exc_info=True)
        return cached_slugs(self.home)

    def _check(self) -> None:
        try:
            slugs = self.ask()
        except Exception:
            log.exception("codex upkeep: model check failed")
            slugs = None
        with self.lock:
            now = time.time()
            if slugs:
                if slugs != self.slugs:
                    log.info("codex upkeep: Codex offers %s", ", ".join(slugs))
                self.slugs, self.checked_at = slugs, now
            self.next_at = now + (CHECK_EVERY if slugs else CHECK_RETRY)
            self.running = False

    def models(self, now: float) -> dict | None:
        """{"models": [...], "checked_at": t} for the sync payload, or None before the first answer."""
        with self.lock:
            if not self.running and now >= self.next_at:
                self.running = True
                threading.Thread(target=self._check, name="codex-model-watch", daemon=True).start()
            return {"models": list(self.slugs), "checked_at": self.checked_at} if self.slugs else None


# ----- macOS: the updating side --------------------------------------------------------------

def _run(cmd, timeout=120, **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(cmd, 99, "", str(error))


def app_version(app: Path = APP) -> str | None:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as handle:
            return plistlib.load(handle).get("CFBundleShortVersionString")
    except (OSError, ValueError):
        return None


def team_id(app: Path) -> str | None:
    found = re.search(r"TeamIdentifier=(\w+)", _run(["codesign", "-dv", "--verbose=2", str(app)], 60).stderr)
    return found.group(1) if found else None


def parse_appcast(xml: str) -> tuple[str, str] | None:
    """(version, zip url) of the newest full build in a Sparkle appcast."""
    best = None
    for item in re.findall(r"<item>(.*?)</item>", xml, re.S):
        version = re.search(r"<sparkle:shortVersionString>([^<]+)<", item)
        url = re.search(r'<enclosure url="([^"]+\.zip)"', item)
        if version and url and (best is None or version_key(version.group(1)) > version_key(best[0])):
            best = (version.group(1), url.group(1))
    return best


def router_log_idle_minutes(path: Path, now: float) -> float | None:
    """Minutes since the last model request through the router (all of Codex's traffic goes through it)."""
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, path.stat().st_size - 400_000))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    year = time.localtime(now).tm_year
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            return None
        # Never fall back to an older, idle record past a partial or unfamiliar entry.
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry.get("method"):
            return None
        if entry["method"] == "GET" and entry["path"].startswith("/models"):
            continue
        if entry["method"] != "POST" or not entry["path"].startswith("/responses"):
            return None
        try:
            when = time.mktime(time.strptime(f"{year}-{entry['t']}", "%Y-%m-%d %H:%M:%S"))
            if when > now + 86400:
                when = time.mktime(time.strptime(f"{year - 1}-{entry['t']}", "%Y-%m-%d %H:%M:%S"))
        except (KeyError, ValueError, TypeError, OverflowError):
            return None
        return max(0.0, (now - when) / 60)
    return None


def _split_top(text: str) -> tuple[str, str]:
    """(the top-level keys, the rest from the first [table] on)."""
    found = re.search(r"(?m)^\s*\[", text)
    cut = found.start() if found else len(text)
    return text[:cut], text[cut:]


def set_default_model(config: Path, model: str, backups: Path | None = None) -> bool:
    """Replace the top-level `model = …` line of Codex's config.toml (backed up first)."""
    text = config.read_text(encoding="utf-8")
    head, rest = _split_top(text)
    new_head, count = re.subn(r'(?m)^model\s*=\s*"[^"\n]*"[ \t]*$', f'model = "{model}"', head)
    if not count or new_head == head:
        return False
    if backups is not None and backups.is_dir():
        shutil.copy2(config, backups / f"config-{time.strftime('%Y%m%d-%H%M%S')}-circlow.toml")
    config.write_text(new_head + rest, encoding="utf-8")
    return True


def config_value(config: Path, key: str) -> str | None:
    try:
        head = _split_top(config.read_text(encoding="utf-8"))[0]
    except OSError:
        return None
    found = re.search(rf'(?m)^{re.escape(key)}\s*=\s*"([^"\n]*)"', head)
    return found.group(1) if found else None


class MacUpkeep:
    """Reacts to the models the other devices report (`on_sync`, once per sync
    round); does nothing while no new model is reported."""

    def __init__(self, state_path: Path, notify: Callable[[str, str], None], home: Path | None = None,
                 app: Path = APP, run: Callable = _run):
        self.state_path, self.notify, self.app, self.run = state_path, notify, app, run
        self.home = home or codex_home()
        self.lock = threading.RLock()
        self.active = lambda: False
        self.manual = False
        self.busy = False
        self.status = ""
        self.state = self.load()

    # -- state --
    def load(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, *, required: bool = False) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            if required:
                raise
            log.warning("codex upkeep: state not saved", exc_info=True)

    # -- the sync hook --
    def configure(self, changes: dict, now: float) -> None:
        with self.lock:
            previous, status = self.state.copy(), self.status
            for key in ("discover", "auto_update", "follow_model"):
                if isinstance(changes.get(key), bool):
                    self.state[key] = changes[key]
            if changes.get("snooze"):
                self.state["snooze_until"] = now + 3600
                self.status = "已推迟一小时"
            try:
                self.save(required=True)
            except OSError:
                self.state, self.status = previous, status
                raise

    def on_sync(self, payloads: dict, me: str, now: float) -> None:
        with self.lock:
            if self.state.get("follow_model", False):
                self.follow_astra(set(cached_slugs(self.home) or []))
            if self.state.get("discover", True):
                self._sync_models(payloads, me, now)

    def _sync_models(self, payloads: dict, me: str, now: float) -> None:
        reported, source = {}, ""
        for device, record in (payloads or {}).items():
            if device == me or not isinstance(record, dict):
                continue
            payload = record.get("payload") or {}
            found = payload.get("codex_models")
            if isinstance(found, dict) and isinstance(found.get("models"), list):
                for slug in found["models"]:
                    if isinstance(slug, str) and slug not in reported:
                        reported[slug] = str(payload.get("label") or device)
        mine = set(cached_slugs(self.home) or [])
        handled = set(self.state.get("handled", []))
        new = [slug for slug in reported if slug not in mine and slug not in handled]
        if not new:
            pending = self.state.get("pending", {})
            if not self.busy and pending.get("models") and set(pending["models"]) <= mine:
                self.state.pop("pending", None)
                self.save()
            elif pending.get("models"):
                # A transient loss of the reporting device must not cancel a scheduled retry.
                self.maybe_update(now)
            return
        pending = self.state.setdefault("pending", {"models": [], "since": now})
        added = [slug for slug in new if slug not in pending["models"]]
        if added:
            pending["models"] += added
            source = reported[added[0]]
            log.info("codex upkeep: %s reports %s, not offered here yet", source, ", ".join(added))
            self.notify("Codex 有新模型", f"{source} 发现 {'、'.join(added)}。可在设置中查看更新")
            self.save()
        self.maybe_update(now)

    def can_restart(self, now: float) -> bool:
        if not self.state.get("auto_update") or not self.state.get("discover", True):
            self.status = "有可用更新，等待手动确认"
            return False
        if now < self.state.get("snooze_until", 0):
            self.status = "已推迟一小时"
            return False
        idle = router_log_idle_minutes(self.home / "local-mlx" / "router.log", now)
        if idle is None:
            self.status = "无法确认空闲状态，请手动更新"
            return False
        if idle < IDLE_MINUTES or self.active():
            self.status = f"待更新，等 Codex 空闲 {IDLE_MINUTES} 分钟"
            return False
        return True

    def maybe_update(self, now: float, force: bool = False) -> bool:
        with self.lock:
            pending = self.state.get("pending")
            if not pending or self.busy:
                return False
            if not force and (pending.get("retry_at", 0) > now or not self.can_restart(now)):
                return False
            self.busy, self.manual = True, force
            threading.Thread(target=self.update, args=(list(pending["models"]),), name="codex-update", daemon=True).start()
            return True

    def update_now(self) -> str:
        with self.lock:
            if self.busy:
                return "正在更新 Codex"
            self.state.setdefault("pending", {"models": [], "since": time.time()})
            self.maybe_update(time.time(), force=True)
            return "开始更新 Codex"

    def retry(self) -> None:
        with self.lock:
            pending = self.state.get("pending")
            if pending is None:
                return
            attempt = min(7, pending.get("attempt", 0) + 1)
            delay = min(3600, 60 * 2 ** (attempt - 1))
            pending.update(attempt=attempt, retry_at=time.time() + delay)
            self.status += "，可手动重试"
            self.save()

    # -- the update --
    def update(self, models: list[str]) -> None:
        try:
            before = app_version(self.app)
            self.status = "正在更新 Codex…"
            ok, text = self.install_update(before)
            after = app_version(self.app)
            log.info("codex upkeep: update %s → %s: %s", before, after, text)
            if after and after != before:
                self.notify("Codex 已更新", f"{before} → {after}")
            elif not ok:
                self.notify("Codex 未能更新", text)
            self.status = text
            if not ok:
                self.retry()
                return
            for extra in (self.update_daemon(), self.check_bridge()):
                if extra:
                    self.status += "；" + extra
            with self.lock:
                self.state["handled"] = sorted(set(self.state.get("handled", [])) | set(models))
                pending = self.state.get("pending", {})
                remaining = [m for m in pending.get("models", []) if m not in models]
                if remaining:
                    self.state["pending"] = {"models": remaining, "since": time.time()}
                else:
                    self.state.pop("pending", None)
                self.state["updated_at"] = time.time()
                self.save()
        except Exception:
            log.exception("codex upkeep: update failed")
            self.status = "更新出错，见日志"
            self.retry()
        finally:
            with self.lock:
                self.busy = self.manual = False

    def staged(self) -> bool:
        folder = Path.home() / "Library" / "Caches" / BUNDLE / "org.sparkle-project.Sparkle" / "PersistentDownloads"
        try:
            return any(not name.startswith(".") for name in os.listdir(folder))
        except OSError:
            return False

    def app_running(self) -> bool:
        return self.run(["pgrep", "-f", str(self.app / "Contents" / "MacOS") + "/"], 10).returncode == 0

    def quit_app(self) -> bool:
        if not self.manual and not self.can_restart(time.time()):
            return False
        if not self.app_running():
            return True
        self.run(["osascript", "-e", f'tell application id "{BUNDLE}" to quit'], 60)
        for _ in range(90):
            if not self.app_running():
                return True
            time.sleep(1)
        return False

    def install_update(self, before: str | None) -> tuple[bool, str]:
        cast = self.run(["curl", "-sfL", "--max-time", "30", APPCAST], 40)
        latest = parse_appcast(cast.stdout) if cast.returncode == 0 else None
        was_running = self.app_running()
        if self.staged():
            if not self.quit_app():
                return False, "Codex 没有退出，稍后再试"
            for _ in range(180):                         # Sparkle installs on termination
                time.sleep(1)
                if app_version(self.app) != before:
                    break
            time.sleep(3)
            if app_version(self.app) != before:
                self.run(["open", "-g", "-b", BUNDLE], 30)
                return True, f"已更新到 {app_version(self.app)}"
        if latest is None:
            if was_running and not self.app_running():
                self.run(["open", "-g", "-b", BUNDLE], 30)
            return False, "读不到更新源"
        version, url = latest
        if version_key(version) <= version_key(before):
            if was_running and not self.app_running():
                self.run(["open", "-g", "-b", BUNDLE], 30)
            return True, f"已是最新（{before}）"
        return self.swap_in(url, version, was_running)

    def swap_in(self, url: str, version: str, reopen: bool) -> tuple[bool, str]:
        work = self.state_path.parent / "codex-update"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        try:
            archive = work / "ChatGPT.zip"
            self.status = f"正在下载 Codex {version}…"
            if self.run(["curl", "-sfL", "--max-time", "1800", "-o", str(archive), url], 1900).returncode != 0:
                return False, "下载失败"
            unpacked = work / "unpacked"
            if self.run(["ditto", "-x", "-k", str(archive), str(unpacked)], 600).returncode != 0:
                return False, "解压失败"
            archive.unlink(missing_ok=True)
            new = next(unpacked.glob("*.app"), None)
            if new is None or app_version(new) != version:
                return False, "下载的包不对"
            if self.run(["codesign", "--verify", "--deep", "--strict", str(new)], 600).returncode != 0:
                return False, "签名校验失败"
            want = team_id(self.app)
            if not want or team_id(new) != want:
                return False, "开发者签名与现有 App 不一致"
            if not self.quit_app():
                return False, "Codex 没有退出，稍后再试"
            old = work / "old.app"
            os.rename(self.app, old)
            try:
                os.rename(new, self.app)
            except OSError:
                os.rename(old, self.app)
                raise
            if reopen:
                self.run(["open", "-g", "-b", BUNDLE], 30)
            return True, f"已更新到 {version}"
        except OSError as error:
            return False, f"替换失败：{error}"
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # -- after an update --
    def update_daemon(self) -> str:
        """Codex's managed app-server daemon keeps its own copy of the CLI and is not updated with the
        app; an old one keeps refreshing the model catalog with its old client version, which hides the
        newer models. Bring it up to at least the app's CLI."""
        cli = str(self.app / "Contents" / "Resources" / "codex-cli" / "bin" / "codex")
        try:
            info = json.loads(self.run([cli, "app-server", "daemon", "version"], 60).stdout or "{}")
        except ValueError:
            return ""
        running = info.get("appServerVersion") or info.get("managedCodexVersion")
        if info.get("status") != "running" or not running or \
                version_key(running)[:3] >= version_key(info.get("cliVersion"))[:3]:
            return ""
        result = self.run([cli, "app-server", "daemon", "update"], 600)
        log.info("codex upkeep: app-server daemon %s updated (rc %s)", running, result.returncode)
        return "后台服务已更新" if result.returncode == 0 else "后台服务未能更新"

    def check_bridge(self) -> str:
        """Bring the router back when the config still points at it; '' when all is well."""
        config = self.home / "config.toml"
        url = config_value(config, "openai_base_url")
        if url is None:
            helper = Path.home() / ".local" / "bin" / "codex-model"
            if (self.home / "local-mlx" / "router.py").exists() and helper.exists():
                self.run([str(helper), "on"], 180)
                return "桥接配置已恢复" if config_value(config, "openai_base_url") == ROUTER_URL else "桥接配置丢失"
            return ""
        if url != ROUTER_URL or self.router_up():
            return ""
        self.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{ROUTER_LABEL}"], 30)
        time.sleep(3)
        if self.router_up():
            return "桥接已重启"
        self.notify("Codex 桥接", "路由 127.0.0.1:11235 起不来，Codex 会连不上；运行 codex-model on")
        return "桥接起不来"

    def router_up(self) -> bool:
        try:
            with socket.create_connection(ROUTER, timeout=2):
                return True
        except OSError:
            return False

    def follow_astra(self, mine: set[str]) -> None:
        """When the default model is an astra and this Codex offers a newer one, make that the default."""
        config = self.home / "config.toml"
        current = config_value(config, "model")
        best = newest_astra(mine)
        if not current or "astra" not in current or not best or version_key(best) <= version_key(current):
            return
        try:
            if set_default_model(config, best, self.home / "local-mlx" / "backups"):
                log.info("codex upkeep: default model %s → %s", current, best)
                self.notify("Codex 默认模型", f"{current} → {best}")
        except OSError:
            log.warning("codex upkeep: default model not changed", exc_info=True)

    # -- the settings page --
    def view(self) -> dict:
        rows = []
        version = app_version(self.app)
        if version:
            rows.append({"label": "Codex App", "value": version})
        model = config_value(self.home / "config.toml", "model")
        if model:
            rows.append({"label": "默认模型", "value": model})
        url = config_value(self.home / "config.toml", "openai_base_url")
        if url == ROUTER_URL:
            up = self.router_up()
            rows.append({"label": "本地桥接", "value": "正常" if up else "未运行", "warn": not up})
        pending = self.state.get("pending")
        if self.busy or pending or self.status:
            rows.append({"label": "更新", "value": self.status or "待更新", "warn": bool(pending) and not self.busy})
        return {"rows": rows, "busy": self.busy, "pending": bool(pending),
                "discover": self.state.get("discover", True), "auto_update": self.state.get("auto_update", False),
                "follow_model": self.state.get("follow_model", False),
                "note": "自动更新需确认空闲 30 分钟。无法确认时只提示。手动更新可能会重启 Codex。"}
