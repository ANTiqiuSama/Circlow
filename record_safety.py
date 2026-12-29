"""Local tray and menu-bar recovery points, independent of the executable.

Only local chart stores are eligible. Credentials, settings, sync data and
live quota snapshots must never be restored with historical statistics.
"""
from __future__ import annotations

import gzip
import json
import logging
import math
import os
import time
import zlib
from pathlib import Path
from threading import Lock

log = logging.getLogger("Circlow")
STORES = {"history.json": "series", "usage.json.gz": "hours",
          "usage_ledger.json": "totals", "weekly.json": "windows"}
_lock = Lock()


def _usable(data: dict, key: str) -> bool:
    """Partially readable stores can be salvaged by the reader, but they
    must not replace a good recovery point during a version change."""
    def number(value):
        return type(value) in (float, int) and math.isfinite(value)

    for rows in data[key].values():
        if key in ("series", "windows"):
            if not isinstance(rows, list):
                return False
            if key == "series" and not all(
                    isinstance(r, list) and len(r) == 3 and number(r[0]) and number(r[1])
                    and (r[2] is None or number(r[2])) for r in rows):
                return False
            if key == "windows" and not all(
                    isinstance(r, dict) and number(r.get("reset_at")) and number(r.get("used"))
                    for r in rows):
                return False
        else:
            if not isinstance(rows, dict):
                return False
            for stamp, value in rows.items():
                if not stamp.isdecimal():
                    return False
                if key == "hours":
                    if not isinstance(value, list) or len(value) != 2 or not all(map(number, value)):
                        return False
                elif not number(value):
                    return False
    return any(data[key].values()) or bool(data.get("raw"))


def _inspect(path: Path, key: str):
    """Distinguish missing/damaged content from a valid but unfamiliar schema."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return "missing", None
    try:
        data = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
    except (ValueError, EOFError, gzip.BadGzipFile, zlib.error, RecursionError):
        return "damaged", raw
    if not isinstance(data, dict) or not isinstance(data.get(key), dict):
        return "unknown", raw
    if path.suffix == ".gz" and data.get("version") != 1:
        return "unknown", raw
    try:
        if not _usable(data, key):
            return "incomplete", raw
    except OverflowError:
        return "incomplete", raw
    return "ok", raw


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def checkpoint(root: Path, *, startup_build: str | None = None) -> None:
    """Recover only before readers start. Keep latest and pre-upgrade copies.
    An unreadable file is left alone. A damaged one is preserved on recovery.
    """
    folder = root / "record-backups"
    marker = folder / "build.txt"
    with _lock:
        try:
            upgrade = startup_build is not None and (
                not marker.exists() or marker.read_text(encoding="utf-8") != startup_build)
        except (OSError, ValueError):
            upgrade = False
        complete = True
        for name, key in STORES.items():
            path, latest, prior = root / name, folder / "latest" / name, folder / "before-upgrade" / name
            try:
                state, raw = _inspect(path, key)
                if startup_build is not None and state in ("missing", "damaged"):
                    for candidate in (latest, prior):
                        status, backup = _inspect(candidate, key)
                        if status != "ok":
                            continue
                        if raw is not None:
                            _write(folder / "damaged" / f"{time.time_ns()}-{name}", raw)
                        _write(path, backup)
                        log.warning("restored %s from %s", name, candidate.parent.name)
                        raw, state = backup, "ok"
                        break
                if state != "ok":
                    continue
                if upgrade:
                    _write(prior, raw)
                _write(latest, raw)
            except OSError as error:
                complete = False
                log.warning("record checkpoint %s: %s", name, type(error).__name__)
        if upgrade and complete:
            try:
                _write(marker, startup_build.encode("utf-8"))
            except OSError:
                log.warning("could not write record backup build marker")
