"""Local Codex credit dates and estimates. The account API supplies only a total."""
from __future__ import annotations

import json
import logging
import math
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from local_files import replace_settings

log = logging.getLogger("Circlow")
DAY = 86400
STAGES = (0, 1, 3, 7)


def parse_dates(text: str) -> list[str]:
    fields = text.replace("，", " ").replace(",", " ").split()
    try:
        if any(len(item) != 10 or item[4] != "-" or item[7] != "-" for item in fields):
            raise ValueError
        return sorted({date.fromisoformat(item).isoformat() for item in fields})
    except ValueError:
        raise ValueError("请按 YYYY-MM-DD 填写到期日，多个日期用逗号分隔") from None


def number(value: float) -> str:
    if math.isinf(value):
        return "无限"
    return "<0.01" if 0 < value < .01 else f"{value:,.2f}".rstrip("0").rstrip(".")


def due_stages(dates, sent, now):
    """Catch up after sleep without sending every missed stage at once."""
    local = datetime.fromtimestamp(now)
    result = {}
    for stamp in dates:
        days = (date.fromisoformat(stamp) - local.date()).days
        if days < 0:
            continue
        # Before 9 am only catch up on notices missed on earlier days.
        stage = next((s for s in STAGES if s >= days + (local.hour < 9)), None)
        if stage is not None and stage < sent.get(stamp, 99):
            result[stamp] = stage
    return result


def _balance(snapshot, now):
    if not snapshot or snapshot.provider != "codex" or snapshot.error or snapshot.stale or snapshot.held:
        return None
    value = snapshot.credits_balance
    if not snapshot.updated_at or not -60 <= now - snapshot.updated_at <= 3600:
        return None
    return value if isinstance(value, (float, int)) and not isinstance(value, bool) and value >= 0 else None


@dataclass(frozen=True)
class CreditView:
    balance: float | None
    dates: tuple[str, ...]
    days: int | None
    horizon: float
    pace: float | None
    span: float
    editable: bool
    broken: bool
    peak: float

    @property
    def fraction(self):
        if self.balance is None or not self.peak or not math.isfinite(self.balance):
            return None
        return min(1.0, self.balance / self.peak)

    @property
    def meter_note(self):
        if self.balance is None:
            return "待读取"
        if self.dates:
            return self.due.split(" · ")[0]
        return f"本机峰值 {number(self.peak)}"

    @property
    def reminder(self):
        if not self.days or not self.balance or not math.isfinite(self.balance):
            return ""
        if len(self.dates) > 1:
            return f"最近一笔还剩 {self.days} 天 · 已登记 {len(self.dates)} 个到期日"
        target = math.ceil(self.balance / self.horizon)
        return f"还有 {self.days} 天 · 用完总余额需日均 {target:,} 积分"

    @property
    def value(self):
        return "待读取" if self.balance is None else number(self.balance)

    @property
    def due(self):
        if self.days is None:
            return "未登记到期日"
        when = "今天到期" if not self.days else "明天到期" if self.days == 1 else f"还有 {self.days} 天"
        return f"{self.dates[0][5:].replace('-', '/')} 到期 · {when}" if self.days > 1 else when

    @property
    def urgent(self):
        return self.days is not None and self.days <= max(STAGES) and self.balance not in (0, math.inf)

    @property
    def summary(self):
        if self.broken:
            return "本机积分记录读取失败，提醒已暂停，原文件已保留"
        if not self.editable:
            return "登录并识别账号后可登记到期日"
        if not self.dates:
            return "未登记到期日。可按赠送邮件设置提醒。"
        prefix = "最近到期日" if len(self.dates) > 1 else "到期日"
        when = "今天" if not self.days else "明天" if self.days == 1 else f"还有 {self.days} 天"
        return f"{prefix}  {self.dates[0]}  ·  {when}"

    @property
    def projection(self):
        if self.balance is None:
            return "等待新的余额读数"
        if self.balance == 0 or math.isinf(self.balance):
            return ""
        if not self.editable:
            return ""
        if self.pace is None:
            trend = "积累 24 小时记录后估算日均用量"
        elif self.pace == 0:
            trend = f"近 {self.span:.1f} 天余额未下降"
        else:
            trend = f"近 {self.span:.1f} 天日均净减 {number(self.pace)} 积分"
            life = self.balance / self.pace
            if self.days is None or life <= self.horizon:
                eta = f"{life:.1f} 天" if life >= 1 else f"{math.ceil(life * 24)} 小时"
                return trend + f"，按此速度约 {eta}用完"
            if self.horizon:
                trend += f"，到期前预计总余额 {number(self.balance - self.horizon * self.pace)}"
        if len(self.dates) > 1:
            return trend + "。已登记多笔到期日，无法拆分各笔余额。"
        if self.horizon:
            return trend + f"。到期日前用完总余额需日均 {math.ceil(self.balance / self.horizon):,} 积分。"
        return trend


class CreditWatch:
    """One writer per device. Keep reminders and balances out of synced quota data."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.accounts = {}
        self.broken = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, row in data.items():
                dates = parse_dates(" ".join(row["dates"]))
                samples = [[float(t), float(b)] for t, b in row["samples"]]
                if not all(math.isfinite(t) and math.isfinite(b) and t > 0 and b >= 0 for t, b in samples):
                    raise ValueError
                sent = dict(row["sent"])
                if (any(stage not in STAGES for stage in sent.values())
                        or any(a[0] >= b[0] or a[1] < b[1] for a, b in zip(samples, samples[1:]))):
                    raise ValueError
                peak = float(row.get("peak", samples[0][1] if samples else 0))
                if not math.isfinite(peak) or peak < 0:
                    raise ValueError
                self.accounts[key] = dict(dates=dates, samples=samples, sent=sent, peak=peak,
                                          ask=bool(row.get("ask")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            self.broken = True
            log.warning("Cannot read Codex credit history; preserving the file")

    def _save(self):
        if self.broken:
            raise OSError("积分记录无法读取，已保留原文件")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.accounts, allow_nan=False), encoding="utf-8")
        replace_settings(temp, self.path)

    def _row(self, key):
        return self.accounts.setdefault(key, dict(dates=[], samples=[], sent={}, ask=False, peak=0))

    def configure(self, key, text, now):
        if not key:
            raise ValueError("请先刷新 Codex 账号")
        dates = parse_dates(text)
        today = date.fromtimestamp(now).isoformat()
        if dates and dates[0] < today:
            raise ValueError("请填写今天或之后的到期日")
        with self.lock:
            row = self._row(key)
            before = row.copy()
            row.update(dates=dates, ask=False, sent={d: row["sent"][d] for d in dates if d in row["sent"]})
            try:
                self._save()
            except OSError:
                row.update(before)
                raise

    def view(self, snapshot, now):
        key = snapshot.account
        value = _balance(snapshot, now)
        today = date.fromtimestamp(now)
        with self.lock:
            row = self.accounts.get(key, {})
            dates = tuple(d for d in row.get("dates", ()) if d >= today.isoformat())
            samples = row.get("samples", [])
            due = date.fromisoformat(dates[0]) if dates else None
            days = (due - today).days if due else None
            # The notice has no cutoff hour. Plan to finish before the date starts.
            horizon = (datetime.combine(due, time.min).timestamp() - now) / DAY if days else 0
            pace, span = None, 0
            if (samples and value == samples[-1][1] and now - samples[-1][0] < 3600
                    and samples[-1][0] - samples[0][0] >= DAY):
                span = (samples[-1][0] - samples[0][0]) / DAY
                pace = (samples[0][1] - value) / span
            peak = max(row.get("peak", 0), value if value and math.isfinite(value) else 0)
            return CreditView(value, dates, days, horizon, pace, span, bool(key) and not self.broken, self.broken, peak)

    def _record(self, row, snapshot, value):
        at = snapshot.updated_at
        samples = row["samples"]
        if samples and at <= samples[-1][0]:
            return False
        if samples:
            last, prior = samples[-1]
            if value == prior and at - last < 1800:
                return False
            # Never interpret an expiry, top-up or unexplained step as usage.
            # Use the local day on either side of an imprecise grant cutoff.
            start, end = date.fromtimestamp(last), date.fromtimestamp(at)
            cutoff = any(start - timedelta(days=1) <= date.fromisoformat(d) <= end + timedelta(days=1)
                         for d in row["dates"])
            depleted = 0 in (snapshot.remaining_percent, snapshot.secondary_remaining_percent)
            if value > prior:
                row["ask"] = True
            if value > prior or (value < prior and (cutoff or not depleted or at - last > 3600)):
                samples = []
        elif value and not row["dates"]:
            row["ask"] = True
        # Keep the scale stable as the rate estimator's seven-day window moves.
        row["peak"] = max(row["peak"], value)
        row["samples"] = [s for s in samples if at - s[0] <= 7 * DAY] + [[at, value]]
        return True

    def tick(self, snapshot, now, notify):
        """Called once per minute, including when the balance hasn't moved."""
        if self.broken or not snapshot or not snapshot.account or snapshot.provider != "codex":
            return
        with self.lock:
            row = self._row(snapshot.account)
            amount = _balance(snapshot, now)
            dirty = amount is not None and math.isfinite(amount) and self._record(row, snapshot, amount)
            view = self.view(snapshot, now)
            known_empty = amount is None and row["samples"] and row["samples"][-1][1] == 0
            if amount not in (0, math.inf) and not known_empty:
                due = due_stages(view.dates, row["sent"], now)
                if due:
                    dates = "、".join(d[5:].replace("-", "/") for d in due)
                    first = (date.fromisoformat(min(due)) - date.fromtimestamp(now)).days
                    when = "今天" if not first else "明天" if first == 1 else f"{first} 天后"
                    title = f"Codex 有积分{when}到期 · {dates}"
                    body = f"已登记到期日 {dates}。当前总余额 {view.value}，到期金额以账户为准。请提前安排使用。"
                    if notify(title, body):
                        row["sent"].update(due)
                        row["ask"] = False
                        dirty = True
                elif row["ask"] and amount is not None and datetime.fromtimestamp(now).hour >= 9:
                    if notify("请核对 Codex 积分有效期",
                              f"总余额 {view.value}。若有赠送积分，请按邮件在「额度详情」登记到期日。"):
                        row["ask"] = False
                        dirty = True
            if dirty:
                self._save()
