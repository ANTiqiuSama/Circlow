"""Append public reset forecasts to JSONL and score comparable observations offline.

All times are UTC Unix seconds. Run python reset_audit.py PATH for a JSON report.
The target is a tracker-reported reset in (observation, observation + horizon].
Neither an announcement deadline nor a change in personal quota is an outcome.
"""
from __future__ import annotations

import bisect
import json
import math
import re
from itertools import combinations
from pathlib import Path

DAY = 86400
SAME_EVENT = 600  # trackers can timestamp one reset several minutes apart


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 253402300799:
        return value
    return None


def _percent(row, hours):
    # Legacy forecasts with a signal may already include a commitment floor.
    value = row.get(f"raw_{hours}", None if row.get("signal") else row.get(f"prob_{hours}"))
    value = _number(value)
    return value if value is not None and value <= 100 else None


def _observation(data):
    """Whitelist only public fields. A cached reporter carries no live forecast."""
    if not isinstance(data, dict):
        return None
    at = _number(data.get("fetched_at"))
    if not at or not isinstance(data.get("readings"), list):
        return None
    latest = _number(data.get("last_reset_at"))
    latest = latest if latest and latest <= at else None
    readings = {}
    for row in data["readings"]:
        if not isinstance(row, dict):
            continue
        name = row.get("source")
        if not isinstance(name, str) or name == "mean" or not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", name):
            continue
        short, long = _percent(row, 24), _percent(row, 48)
        # Never attribute a combined or cached reset time to an individual site.
        reset = _number(row.get("last_reset_at"))
        reset = reset if reset and reset <= at else None
        if short is None and long is None and not reset:
            continue
        readings[name] = dict(source=name, raw_24=short, raw_48=long, last_reset_at=reset,
                              signal=bool(row.get("signal")))
    if not readings and not latest:
        return None
    signal = _number(data.get("signal_at"))
    deadline = _number(data.get("deadline"))
    if not signal or signal > at:
        signal = None
    if not signal or not deadline or deadline <= signal:
        deadline = None
    # One post can announce tomorrow's reset while the previous round is
    # still being reported. Mirror the tracker's ten-minute tolerance.
    again = bool(data.get("next_round") and deadline and deadline - signal > 3600)
    if signal and latest and latest >= signal and not (
            again and latest - signal < SAME_EVENT and deadline - latest > 3600):
        signal = deadline = None
    return dict(fetched_at=at, signal_at=signal, deadline=deadline, last_reset_at=latest,
                next_round=bool(signal and again), banked=bool(data.get("banked")),
                readings=list(readings.values()))


def record(path: Path, outlook) -> bool:
    """Called by the reader after a fetch. Unwritable history must not break the tray."""
    row = _observation(vars(outlook)) if hasattr(outlook, "__dict__") else None
    if not row:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(row, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        with path.open("a+b") as file:
            # Preserve the next sample even if a crash left a partial line.
            if file.tell():
                file.seek(-1, 2)
                if file.read(1) != b"\n":
                    payload = b"\n" + payload
            file.write(payload)
        return True
    except OSError:
        return False


def _load(path):
    by_time = {}
    try:
        with path.open("rb") as file:
            for line in file:
                try:
                    row = _observation(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                if row:
                    by_time[row["fetched_at"]] = row
    except FileNotFoundError:
        pass
    return [by_time[t] for t in sorted(by_time)]


def _events(rows):
    times = set()
    for row in rows:
        for entry in [row, *row["readings"]]:
            if entry["last_reset_at"]:
                times.add(entry["last_reset_at"])
    events = []
    for stamp in sorted(times):
        if not events or stamp - events[-1] > SAME_EVENT:
            events.append(stamp)
    return events


def _batches(rows):
    """One batch per original post or shared deadline, even if polling speeds up."""
    batches, posts, deadlines = {}, {}, {}
    for row in rows:
        post, due, at = row["signal_at"], row["deadline"], row["fetched_at"]
        if not post or at >= (due or post + DAY):
            continue
        batch = posts.get(post) or deadlines.get(due) or post
        posts[post] = batch
        if due:
            deadlines[due] = batch
        if any(r["signal"] for r in row["readings"]):
            row["batch"] = batch
            batches.setdefault(batch, dict(signal_at=post, observed_at=at, deadline=due,
                                           next_round=row["next_round"], banked=row["banked"], forecasts=[]))
    return batches


def _outcome(at, end, latest, sources, events, evidence):
    # Wait the full horizon for positive cases too, avoiding right-censoring bias.
    if latest < end:
        return "pending"
    index = bisect.bisect_right(events, at)
    if index < len(events) and events[index] <= end:
        return "hit"
    # Require a post-window reading from each site still reporting a pre-window
    # reset. A gap ending after a later reset can hide an intervening event.
    for name in sources:
        checks = evidence[name]
        i = bisect.bisect_left(checks, (end,))
        if i == len(checks) or checks[i][1] > at:
            return "unknown"
    return "miss"


def _score(rows, sources, sample, hours, events, evidence, batches):
    field = f"raw_{hours}"
    accepted = set()
    loss = {name: [] for name in (*sources, "mean")}
    pending = unknown = hits = 0
    for row in rows:
        at = row["fetched_at"]
        if sample == "daily_utc":
            # One early UTC observation, regardless of how often the app polled.
            if at % DAY >= 3600:
                continue
            key = at // DAY
        else:
            key = row.get("batch")
            if key not in batches:
                continue
        if key in accepted:
            continue
        values = {r["source"]: r[field] for r in row["readings"] if r[field] is not None}
        if not all(name in values for name in sources):
            continue
        accepted.add(key)
        start = at
        if sample == "announcement" and row["next_round"]:
            start = max(at, row["signal_at"] + SAME_EVENT)
        result = _outcome(start, at + hours * 3600, rows[-1]["fetched_at"], sources, events, evidence)
        predictions = {name: values[name] for name in sources}
        predictions["mean"] = math.fsum(predictions.values()) / len(sources)
        if sample == "announcement":
            batches[key]["forecasts"].append(dict(at=at, hours=hours, percent=predictions, outcome=result))
        if result == "pending":
            pending += 1
            continue
        if result == "unknown":
            unknown += 1
            continue
        hit = int(result == "hit")
        hits += hit
        for name, percent in predictions.items():
            loss[name].append((percent / 100 - hit) ** 2)
    return dict(sample=sample, hours=hours, sources=list(sources), matched=len(accepted),
                scored=len(loss["mean"]), hits=hits, pending=pending, unknown=unknown,
                brier={k: round(math.fsum(v) / len(v), 8) if v else None for k, v in loss.items()})


def report(path: Path) -> dict:
    """Paired Brier scores, lower is better. Never select or rank a winner."""
    rows = _load(path)
    events, batches = _events(rows), _batches(rows)
    evidence, names = {}, set()
    for row in rows:
        for site in row["readings"]:
            name = site["source"]
            checks = evidence.setdefault(name, [])
            if site["raw_24"] is not None or site["raw_48"] is not None:
                names.add(name)
            if site["last_reset_at"]:
                checks.append((row["fetched_at"], site["last_reset_at"]))
    groups = list(combinations(sorted(names), 2))
    if len(names) > 2:
        groups.append(tuple(sorted(names)))
    comparisons = [_score(rows, group, mode, h, events, evidence, batches)
                   for group in groups for mode in ("announcement", "daily_utc") for h in (24, 48)]
    return dict(observations=len(rows), first_at=rows[0]["fetched_at"] if rows else None,
                last_at=rows[-1]["fetched_at"] if rows else None, reset_events=events,
                announcements=list(batches.values()), comparisons=comparisons)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    print(json.dumps(report(parser.parse_args().path), indent=2, ensure_ascii=False))
