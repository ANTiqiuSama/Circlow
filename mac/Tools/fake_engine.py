#!/usr/bin/env python3
"""A fake circlow-engine for developing the Swift app without real quotas.

Speaks mac/PROTOCOL.md on stdin/stdout (UTF-8 JSON lines) with made-up data
that covers every field, shaped like the real engine's output: `settings`
carries only the section of the page the app asked for, and empty strings,
nulls and empty lists/dicts are dropped (False and 0 are kept).

    CIRCLOW_ENGINE_CMD="python3 mac/Tools/fake_engine.py" mac/.build/debug/Circlow

Env: FAKE_RESTART=1 makes `set_sources` answer `restart` like the real engine.
Exits when stdin closes. Standard library only.
"""

from __future__ import annotations

import base64
import json
import math
import os
import random
import struct
import sys
import threading
import time
import zlib

OUT_LOCK = threading.Lock()
WAKE = threading.Event()

COLORS = {"codex": "#74d9ec", "claude": "#e5a48d", "gemini": "#c0adf2", "grok": "#b9c9dd", "mimo": "#f5a369"}
NAMES = {"codex": "Codex", "claude": "Claude Code", "gemini": "Gemini", "grok": "Grok", "mimo": "Xiaomi MiMo"}
KEYS = ["codex", "claude", "gemini", "grok"]


def send(obj: dict) -> None:
    line = json.dumps(clean(obj), ensure_ascii=False, separators=(",", ":"))
    with OUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def clean(value):
    """Drops empty strings, None and empty containers, like the real engine."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            v = clean(v)
            if v is None or v == "" or v == [] or v == {}:
                continue
            out[k] = v
        return out
    if isinstance(value, list):
        return [clean(v) for v in value if not (v is None or v == "" or v == [] or v == {})]
    return value


# ---------------------------------------------------------------- icons

def png(width: int, height: int, alpha) -> bytes:
    """A black RGBA PNG whose alpha comes from alpha(x, y) in 0..1."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            a = max(0, min(255, int(round(alpha(x, y) * 255))))
            rows += bytes((0, 0, 0, a))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


def ring_alpha(fraction: float, cx: float, cy: float, inner: float, outer: float, bar: tuple | None = None):
    """A ring filled clockwise from the top for `fraction`, faint elsewhere,
    plus an optional vertical bar (x0, x1, fill fraction). 4x4 supersampled."""

    def sample(px: float, py: float) -> float:
        dx, dy = px - cx, py - cy
        r = math.hypot(dx, dy)
        if inner <= r <= outer:
            angle = (math.atan2(dx, -dy) / (2 * math.pi)) % 1.0
            return 1.0 if angle <= fraction else 0.28
        if bar:
            x0, x1, f = bar
            top = cy - outer + (1 - f) * (2 * outer)
            if x0 <= px <= x1 and cy - outer <= py <= cy + outer:
                return 1.0 if py >= top else 0.28
        return 0.0

    def alpha(x: int, y: int) -> float:
        total = 0.0
        for i in range(4):
            for j in range(4):
                total += sample(x + (i + 0.5) / 4, y + (j + 0.5) / 4)
        return total / 16

    return alpha


def icon_message(key: str, fraction: float, wide: bool = False) -> dict:
    if wide:
        data = png(44, 32, ring_alpha(fraction, 16, 16, 9, 14, bar=(34, 40, 0.55)))
    else:
        data = png(32, 32, ring_alpha(fraction, 16, 16, 9, 14))
    return {"type": "icon", "key": key, "png": base64.b64encode(data).decode("ascii"), "scale": 2}


# ---------------------------------------------------------------- state

class Fake:
    def __init__(self) -> None:
        self.start = time.time()
        self.panel: str | None = None
        self.menu_open: str | None = None
        self.settings_open = False
        self.page = "overview"
        self.detail: str | None = None
        self.range = 30
        self.visible = {k: True for k in KEYS}
        self.visible["grok"] = True
        self.enabled = {"codex": True, "claude": True, "gemini": True, "grok": True, "mimo": False}
        self.startup = True
        self.herdr = True
        self.summary = {"enabled": False, "url": "", "model": "", "key_set": False}
        self.iq_key_set = False
        self.iq_read = False
        self.mimo = {"logged_in": False, "login_running": False, "result": "",
                     "manual": {"total": "60B", "end": "2026-12-31", "used": "", "name": ""}}
        self.notice = ""
        self.notice_until = 0.0
        self.bubbles = {
            "codex": [
                {"key": "c1", "title": "重构设置页", "doing": "编辑 settings_view.py", "detail": "CodexQuotaTray / 重构设置页",
                 "live": True, "count": 1, "focus": True},
                {"key": "c2", "title": "修复 TPS 统计", "doing": "2 路并行 · 运行测试", "detail": "tps_sources.py",
                 "live": True, "count": 2, "focus": True},
                {"key": "c3", "title": "整理 README", "doing": "等你确认", "detail": "README.md",
                 "live": False, "waiting": "等你确认", "count": 1, "focus": False},
            ],
            "claude": [
                {"key": "k1", "title": "写 SwiftUI 前端", "doing": "已完成 · 15 分", "detail": "mac/Sources",
                 "live": False, "waiting": "done", "count": 1, "focus": False},
            ],
            "gemini": [],
            "grok": [],
        }

    # helpers ------------------------------------------------------------

    def t(self) -> float:
        return time.time() - self.start

    def remaining(self, key: str) -> dict:
        t = self.t()
        base = {"codex": (62, 80), "claude": (35, 71), "gemini": (0, 99), "grok": (77, 77)}[key]
        five = max(0.0, base[0] - t / 30)
        return {"five": five, "week": base[1]}

    def say(self, notice: str) -> None:
        self.notice = notice
        self.notice_until = time.time() + 3

    # items --------------------------------------------------------------

    def items(self) -> list:
        out = []
        for key in KEYS:
            r = self.remaining(key)
            lines = [f"5 小时 剩余 {r['five']:.0f}% · 2 小时后重置", f"每周 剩余 {r['week']:.0f}% · 周四 09:00 重置"]
            if key == "gemini":
                lines = ["Claude/GPT · 5 小时 · 剩余 100% · 重置时间未知", "Gemini · 5 小时 · 已用完 · 3小时23分钟后重置"]
            out.append({
                "key": key,
                "name": NAMES[key],
                "color": COLORS[key],
                "visible": self.visible[key],
                "panel": key != "grok" or True,
                "tip": f"{NAMES[key]} · 剩余 {r['five']:.0f}%" if key == "codex" else "",
                "menu": {
                    "summary": f"{NAMES[key]} · 剩余 {r['five']:.0f}%",
                    "lines": lines,
                    "speed": "最近 TPS 41.2" if key == "codex" else "",
                    "updated": time.strftime("更新 %m-%d %H:%M") + " · 30 秒后刷新",
                    "error": "读取失败：网络超时（30 秒后重试）" if key == "grok" else "",
                    "sync": "已同步 Windows · 2 分钟前" if key == "claude" else "",
                },
            })
        return out

    # panel --------------------------------------------------------------

    def chart(self, key: str) -> dict:
        now = time.time()
        start, end = now - 3 * 3600, now + 1800
        r = self.remaining(key)
        five = [[start + i * 900, min(100.0, r["five"] + (12 - i) * 3.0)] for i in range(13)]
        five.append([now, r["five"]])
        series = [{"label": "5 小时", "color": COLORS[key], "idle": False, "points": five,
                   "forecast": [[now, r["five"]], [end, max(0.0, r["five"] - 25)]]}]
        if key == "codex":
            series.append({"label": "每周", "color": "#64b28e", "idle": True,
                           "points": [[start - 3600, 86.0], [now, r["week"]]]})
        if key == "claude":
            series = [{"label": "Claude · 5 小时", "color": COLORS[key], "idle": True, "points": [[now - 60, r["five"]]]}]
        return {"start": start, "end": end, "now": now, "series": series}

    def panel_model(self, key: str) -> dict:
        r = self.remaining(key)
        bubbles = [dict(b, color=COLORS[key]) for b in self.bubbles.get(key, [])]
        model = {
            "provider": key,
            "title": NAMES[key],
            "color": COLORS[key],
            "status": "2 个在工作" if key == "codex" else ("额度已用完" if key == "gemini" else "空闲"),
            "tone": "live" if key == "codex" else ("blocked" if key == "gemini" else "idle"),
            "tone_color": "#74d9ec" if key == "codex" else ("#ffcb80" if key == "gemini" else "#a7bacf"),
            "tokens": "1.2B · $97.3" if key == "codex" else ("28.5M · $5.64" if key == "claude" else ""),
            "banner": "Codex 全局重置预测：今晚 22:00 前后" if key == "codex" else "",
            "banner_alert": "可能重置" if key == "codex" else "",
            "intel": [{"name": "GPT-5.5", "score": "71", "color": "#9fd6a8", "running": True},
                      {"name": "GPT-5.5 mini", "score": "58", "color": "#e5c07b", "running": False}] if key == "codex" else [],
            "intel_note": "未设置" if key == "claude" else "",
            "columns": [],
            "tps": None,
            "extra": None,
            "forecast": "",
            "forecast_tone": "",
            "forecast_color": "",
            "hints": [],
            "bubbles": bubbles,
            "chart": self.chart(key),
        }
        if key == "codex":
            model["columns"] = [
                {"label": "2 小时 10 分", "value": f"{r['five']:.0f}", "unit": "%", "fraction": r["five"] / 100,
                 "reset_at": time.time() + 2.2 * 3600, "window_seconds": 18000,
                 "color": "#74d9ec", "tone": "active"},
                {"label": "6 天 22 小时", "value": f"{r['week']:.0f}", "unit": "%", "fraction": r["week"] / 100,
                 "reset_at": time.time() + 4 * 86400, "window_seconds": 604800,
                 "color": "#64b28e"},
                {"label": "购买额度", "value": "58.9", "unit": "K", "fraction": 0.4, "note": "按量付费",
                 "color": "#7ec9a6", "tone": "paid"},
            ]
            model["tps"] = {"label": "TPS", "value": "41.2", "unit": "tok/s", "note": "本机 5.1", "delay": ""}
            model["forecast"] = "按当前速度可用到重置"
            model["forecast_tone"] = "ok"
            model["forecast_color"] = "#9fd6a8"
            model["hints"] = [
                {"kind": "wait", "text": "「整理 README」在等你确认", "color": "#ffcb80"},
                {"kind": "info", "text": "5 小时窗口 2 小时后重置；每周窗口周四 09:00 重置，这条提示很长用来测试两行截断的效果是否正常。",
                 "color": "#74d9ec"},
            ]
        elif key == "claude":
            model["columns"] = [
                {"label": "5 小时", "value": f"{r['five']:.0f}", "unit": "%", "fraction": r["five"] / 100, "color": COLORS[key]},
                {"label": "每周", "value": f"{r['week']:.0f}", "unit": "%", "fraction": r["week"] / 100, "color": "#d9917a"},
            ]
            model["tps"] = {"label": "TPS", "value": "139.0", "unit": "tok/s", "delay": "首字 1.1 秒"}
        elif key == "gemini":
            model["columns"] = [
                {"label": "Claude/GPT · 5 小时", "value": "100", "unit": "%", "fraction": 1.0, "color": "#94a2f0"},
                {"label": "Gemini · 5 小时", "value": "0", "unit": "%", "fraction": 0.0, "note": "3小时23分钟后恢复",
                 "color": "#a4b0f5", "tone": "blocked"},
                {"label": "Gemini · 7 天", "value": "99", "unit": "%", "fraction": 0.99, "color": "#a4b0f5"},
            ]
            model["forecast"] = "Gemini 5 小时额度已用完，3小时23分钟后恢复"
            model["forecast_tone"] = "warn"
            model["forecast_color"] = "#e5a84b"
        elif key == "grok":
            model["columns"] = [
                {"label": "每周", "value": f"{r['week']:.0f}", "unit": "%", "fraction": r["week"] / 100, "color": COLORS[key]},
            ]
            model["extra"] = {"label": "Grok 4", "name": "AA 智能 · Grok 4", "glyph": "scores", "value": "71", "unit": "", "note": ""}
        return model

    # settings -----------------------------------------------------------

    def overview(self) -> dict:
        now = time.time()
        buckets = 30
        step = self.range * 60 / buckets
        start = now - buckets * step
        rnd = random.Random(int(now // 5))
        series = []
        for key in KEYS:
            values = []
            for i in range(buckets):
                if key == "codex":
                    values.append(int(800 + 600 * math.sin(i / 3) + rnd.random() * 300))
                elif key == "claude":
                    values.append(int(rnd.random() * 400) if i > 18 else 0)
                else:
                    values.append(0)
            series.append({"key": key, "name": NAMES[key], "color": COLORS[key], "values": values})
        days = []
        for i in range(14):
            day = now - (13 - i) * 86400
            label = "今天" if i == 13 else ("昨天" if i == 12 else time.strftime("%m/%d", time.localtime(day)))
            vals = {"codex": int(2e8 + 1e8 * math.sin(i)), "claude": int(3e7 * (i % 3)), "gemini": 0, "grok": int(1e6 * (i % 2))}
            total = sum(vals.values())
            days.append({"date": time.strftime("%m/%d", time.localtime(day)), "label": label,
                         "total": f"{total / 1e6:.1f}M", "values": vals})
        sources = []
        for key in KEYS:
            r = self.remaining(key)
            rows = [{"label": "5 小时", "value": f"{r['five']:.0f}%", "fraction": r["five"] / 100, "warn": r["five"] < 10,
                     "reset_at": time.time() + 2.2 * 3600, "window_seconds": 18000},
                    {"label": "每周", "value": f"{r['week']:.0f}%", "fraction": r["week"] / 100, "warn": False,
                     "reset_at": time.time() + 4 * 86400, "window_seconds": 604800}]
            if key == "gemini":
                rows = [{"label": "Claude/GPT · 5 小时", "value": "100%", "fraction": 1.0, "warn": False},
                        {"label": "Claude/GPT · 7 天", "value": "100%", "fraction": 1.0, "warn": False},
                        {"label": "Gemini · 5 小时", "value": "0%", "fraction": 0.0, "warn": True},
                        {"label": "Gemini · 7 天", "value": "99%", "fraction": 0.99, "warn": False}]
            sources.append({"key": key, "name": NAMES[key], "color": COLORS[key], "working": key == "codex",
                            "note": {"codex": "使用中", "gemini": "Gemini 已用完", "grok": "读取失败"}.get(key, ""),
                            "warn": key in ("gemini", "grok"), "rows": rows})
        total_out = sum(sum(s["values"]) for s in series)
        return {
            "metrics": [
                {"title": "正在使用", "value": "Codex", "caption": f"近 30 分钟输出 {total_out / 1000:.0f}K tokens",
                 "color": COLORS["codex"], "key": "codex"},
                {"title": "近 30 分钟输出", "value": f"{total_out / 1000:.0f}K", "caption": "tokens · 本机", "color": "#e9f1fa"},
                {"title": "今日花费", "value": "$97.3", "caption": "Codex $90.1 · Claude $7.2", "color": "#e9f1fa"},
                {"title": "额度状态", "value": "Gemini 已用完", "caption": "Gemini · 5 小时 · 3小时23分钟后恢复",
                 "color": "#ffcb80", "key": "gemini"},
            ],
            "hidden": "菜单栏暂时隐藏了 1 个额度已用完的来源",
            "sources": sources,
            "activity": {
                "range": self.range,
                "ranges": [[30, "30 分钟"], [120, "2 小时"], [360, "6 小时"], [1440, "24 小时"], [10080, "7 天"]],
                "step": step, "start": start, "end": now, "series": series,
                "total": f"近 {self.range} 分钟 {total_out / 1000:.0f}K tokens",
            },
            "daily": {
                "note": "今日 1.2B · 昨日 0.9B · 近 7 天 6.3B",
                "days": days,
                "series": [{"key": k, "name": NAMES[k], "color": COLORS[k]} for k in KEYS],
            },
        }

    def detail_model(self, key: str) -> dict:
        r = self.remaining(key)
        return {
            "key": key, "name": NAMES[key], "color": COLORS[key],
            "status": time.strftime("更新于 %m/%d %H:%M"), "status_color": "#a7bacf",
            "options": [[k, NAMES[k]] for k in KEYS],
            "windows": [
                {"title": "5 小时", "value": f"{r['five']:.0f}%", "fraction": r["five"] / 100,
                 "reset": "3 小时 10 分后重置 · 18:59", "warn": r["five"] < 10},
                {"title": "每周", "value": f"{r['week']:.0f}%", "fraction": r["week"] / 100,
                 "reset": "6 天 22 小时后重置 · 12/09 13:59", "warn": False},
            ],
            "forecast": "按当前速度，5 小时额度约 1 小时 40 分后用完" if key == "codex" else "",
            "forecast_color": "#e5a84b",
            "metrics": [
                {"title": "今日输出 · 本机", "value": "14.5K tokens"},
                {"title": "今日回复 · 本机", "value": "31 次"},
                {"title": "最近 60 秒输出速率", "value": "41 tok/s", "caption": "本机 5.1"},
            ],
            "groups": [
                {"title": "用量", "rows": [
                    {"label": "今天", "value": "28.5M tokens（输出 14.5K） · 约 $5.64 · 31 次回复", "warn": False},
                    {"label": "最忙时段", "value": "14:00–16:00", "warn": False},
                    {"label": "TPS", "value": "等待完整流式计数", "warn": True},
                ]},
                {"title": "读取", "rows": [
                    {"label": "自动刷新", "value": "30 秒后 · 使用中", "warn": False},
                    {"label": "账号", "value": "user@example.com · Plus", "warn": False},
                ]},
            ],
        }

    def sources_model(self) -> dict:
        mimo = dict(self.mimo)
        mimo["can_login"] = True
        mimo["head"] = "已登录 · 套餐 60B" if mimo["logged_in"] else "尚未配置：登录控制台，或手动填写套餐"
        mimo["plan"] = "Token Plan Pro · 60B · 2026-12-31 到期 · 已用 12.4B" if mimo["logged_in"] else ""
        return {
            "env_note": "CIRCLOW_PROVIDERS 环境变量覆盖了这里的开关（当前：codex,claude,gemini,grok）",
            "switches": [{"key": k, "name": NAMES[k], "color": COLORS[k], "enabled": self.enabled[k],
                          "state": "默认开启" if k != "mimo" else "未检测到，默认关闭"} for k in ["codex", "claude", "gemini", "grok", "mimo"]],
            "menu_bar": [{"key": k, "name": NAMES[k], "on": self.visible[k],
                          "note": "额度已用完，18:59 重置后恢复显示" if k == "gemini" else "在菜单栏显示图标"} for k in KEYS],
            "mimo": mimo,
            "health": [
                {"name": "Codex", "value": "已接入 · 52 个会话", "warn": False},
                {"name": "Claude Code", "value": "已接入 · 13 个会话", "warn": False},
                {"name": "Grok CLI", "value": "读取失败 · 网络超时", "warn": True},
                {"name": "herdr", "value": "已接入", "warn": False},
            ],
        }

    def iq_model(self) -> dict:
        models = []
        if self.iq_read:
            models = [{"rank": "1", "name": "GPT-5.5", "vendor": "OpenAI", "score": "71"},
                      {"rank": "2", "name": "Claude Opus 5", "vendor": "Anthropic", "score": "70"},
                      {"rank": "3", "name": "Grok 4", "vendor": "xAI", "score": "68"},
                      {"rank": "4", "name": "Gemini 3 Pro", "vendor": "Google", "score": "66"}]
        return {
            "key_set": self.iq_key_set,
            "info": "上次读取：" + ("刚刚" if self.iq_read else "尚未读取") + " · 今日已用 3 / 10 次（00:00 UTC 重置）",
            "pick": "空闲时横条：GPT-5.5 · 71",
            "models": models,
            "empty": "填写 API Key 后点“立即读取”，这里会列出所有模型的分数。",
        }

    def tasks_model(self) -> dict:
        return {
            "herdr": self.herdr,
            "herdr_text": "状态：已接入 · 2 个窗格。同一窗格的会话合并为一个气泡。" if self.herdr else "状态：未开启",
            "summary": dict(self.summary, env_note="CIRCLOW_SUMMARY_URL 已设置，优先使用环境变量" if self.summary["enabled"] else ""),
            "agents": [
                {"name": "重构设置页", "detail": "编辑 settings_view.py · Codex · CodexQuotaTray", "color": COLORS["codex"],
                 "live": True, "rate": "41 tok/s"},
                {"name": "一个名字非常非常长的任务，用来测试截断是否正常工作而不会把右边的速率挤掉或者重叠在一起",
                 "detail": "刚完成 · Claude Code · scratch", "color": COLORS["claude"], "live": False},
            ],
        }

    def general_model(self) -> dict:
        return {
            "startup": self.startup,
            "cadence": [{"key": k, "name": NAMES[k], "color": COLORS[k], "idle": "2 分钟", "active": "30 秒", "hover": "5 秒",
                         "next": "下次刷新约 10 分钟后（空闲）" if k == "grok" else "30 秒后"} for k in KEYS],
            "cadence_note": "点开面板或菜单时最快，正在使用其次，静默最慢；读取失败按 30 秒、1、2、5 分钟退避。",
            "sync": "未开启（没有 sync.json）",
        }

    def settings_model(self) -> dict:
        out = {"page": self.page, "notice": self.notice if time.time() < self.notice_until else ""}
        if self.page == "overview":
            out["overview"] = self.overview()
        elif self.page == "detail":
            out["detail"] = self.detail_model(self.detail if self.detail in KEYS else "codex")
        elif self.page == "sources":
            out["sources"] = self.sources_model()
        elif self.page == "iq":
            out["iq"] = self.iq_model()
        elif self.page == "tasks":
            out["tasks"] = self.tasks_model()
        elif self.page == "general":
            out["general"] = self.general_model()
        return out

    def state(self) -> dict:
        return {
            "type": "state",
            "now": time.time(),
            "items": self.items(),
            "panel": self.panel_model(self.panel) if self.panel in KEYS else None,
            "settings": self.settings_model() if self.settings_open else None,
        }

    # commands -----------------------------------------------------------

    def handle(self, cmd: dict) -> None:
        name = cmd.get("cmd")
        reply = {"ok": True, "text": "好"}
        if name == "panel":
            self.panel = cmd.get("provider")
        elif name == "menu":
            self.menu_open = cmd.get("provider") if cmd.get("open") else None
        elif name == "settings":
            self.settings_open = bool(cmd.get("open"))
            self.page = cmd.get("page") or "overview"
            self.detail = cmd.get("detail")
            if isinstance(cmd.get("range"), int):
                self.range = cmd["range"]
        elif name == "set_menu_bar":
            keys = cmd.get("keys") or []
            for k in KEYS:
                self.visible[k] = k in keys
            self.say("✓ 已自动保存")
        elif name == "set_sources":
            self.enabled.update({k: bool(v) for k, v in (cmd.get("changes") or {}).items()})
            if os.environ.get("FAKE_RESTART") == "1":
                send({"type": "restart"})
            else:
                self.say("✓ 已保存（真实引擎会重启 App）")
        elif name == "set_startup":
            self.startup = bool(cmd.get("on"))
            self.say("✓ 已自动保存")
        elif name == "set_herdr":
            self.herdr = bool(cmd.get("on"))
            self.say("✓ 已自动保存")
        elif name == "set_summary":
            self.summary.update(enabled=bool(cmd.get("enabled")), url=cmd.get("url") or "", model=cmd.get("model") or "")
            if cmd.get("key"):
                self.summary["key_set"] = True
            self.say("✓ 已自动保存")
        elif name == "test_summary":
            ok = bool(self.summary["url"])
            reply = {"ok": ok, "text": "连接成功 · 0.8 秒" if ok else "未填写 URL"}
        elif name == "set_iq_key":
            self.iq_key_set = bool(cmd.get("key"))
            self.say("✓ API Key 已保存")
        elif name == "refresh_iq":
            self.iq_read = self.iq_key_set
            self.say("✓ 已读取" if self.iq_read else "请先填写 API Key")
        elif name == "mimo_login":
            self.mimo["login_running"] = True

            def finish():
                time.sleep(3)
                self.mimo.update(login_running=False, logged_in=True, result="登录成功")
                WAKE.set()
            threading.Thread(target=finish, daemon=True).start()
        elif name == "mimo_logout":
            self.mimo.update(logged_in=False, result="已退出登录")
        elif name == "save_mimo_manual":
            self.mimo["manual"] = {k: cmd.get(k) or "" for k in ("total", "end", "used", "name")}
            self.say("✓ 手动套餐已保存")
        elif name == "test_notify":
            send({"type": "notify", "title": "环流 · 测试通知", "body": "通知工作正常：额度重置和全局重置预测会这样提醒你。"})
        elif name == "open_session":
            self.say(f"打开会话 {cmd.get('key')}")
        elif name == "merge":
            self.merge(cmd.get("first"), cmd.get("second"))
        elif name == "split":
            self.split(cmd.get("key"))
        elif name == "quit":
            send({"type": "quit"})
            sys.stdout.flush()
            os._exit(0)
        if "id" in cmd:
            send({"type": "result", "id": cmd["id"], **reply})
        WAKE.set()

    def merge(self, first, second) -> None:
        for bubbles in self.bubbles.values():
            a = next((b for b in bubbles if b["key"] == first), None)
            b = next((b for b in bubbles if b["key"] == second), None)
            if a and b and a is not b:
                b["count"] = b.get("count", 1) + a.get("count", 1)
                b["live"] = b.get("live") or a.get("live")
                bubbles.remove(a)
                self.say("✓ 已合并")
                return

    def split(self, key) -> None:
        for bubbles in self.bubbles.values():
            for index, b in enumerate(bubbles):
                if b["key"] == key and b.get("count", 1) > 1:
                    parts = [dict(b, key=f"{key}.{n}", count=1, title=f"{b['title']} · {n + 1}") for n in range(b["count"])]
                    bubbles[index:index + 1] = parts
                    self.say("✓ 已拆开")
                    return


def read_commands(fake: Fake) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        if isinstance(cmd, dict):
            fake.handle(cmd)
    os._exit(0)  # stdin closed: the app quit


def main() -> int:
    fake = Fake()
    send({"type": "hello", "version": 1, "pid": os.getpid()})
    send(icon_message("codex", 0.62, wide=True))
    send(icon_message("claude", 0.35))
    send(icon_message("gemini", 0.0))
    # grok gets no icon: the app shows its placeholder.
    threading.Thread(target=read_commands, args=(fake,), daemon=True).start()
    while True:
        send(fake.state())
        WAKE.wait(1.0)
        WAKE.clear()
        time.sleep(0.05)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, KeyboardInterrupt):
        os._exit(0)
