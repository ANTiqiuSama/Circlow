"""Local AA credential, separate from the leaderboard and device sync."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

import mimo_usage

SERVICE = "com.antiqiusama.circlow.aa"
ACCOUNT = "api-key"
LABEL = "环流 · Artificial Analysis API Key"


def save(path: Path, key: str) -> None:
    key = key.strip()
    if key and not re.fullmatch(r"[A-Za-z0-9_.-]{12,256}", key):
        raise ValueError("AA API Key 格式不正确")
    if sys.platform == "darwin":
        if key:
            mimo_usage._keychain_store(ACCOUNT, key.encode(), service=SERVICE, label=LABEL)
        else:
            mimo_usage._keychain_delete(ACCOUNT, service=SERVICE)
    elif os.name == "nt":
        if key:
            sealed = mimo_usage._protect(key.encode(), entropy_bytes=SERVICE.encode())
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(sealed)
            os.replace(tmp, path)
        else:
            path.unlink(missing_ok=True)
    else:
        raise OSError("当前平台请使用 CIRCLOW_AA_KEY")


def load(path: Path) -> str:
    if sys.platform == "darwin":
        data = mimo_usage._keychain_load(ACCOUNT, service=SERVICE)
        return (data or b"").decode()
    if os.name == "nt" and path.is_file():
        return mimo_usage._protect(path.read_bytes(), decrypt=True, entropy_bytes=SERVICE.encode()).decode()
    return ""
