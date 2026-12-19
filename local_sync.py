"""The tray's once-a-second local sync (a QuotaTray mixin): live state for
the refresh scheduler, and quota readings that arrive without a network
read: Claude Code's status line, Codex's session records, the MiMo ledger;
plus the weekly ledger's bookkeeping."""
from __future__ import annotations

import itertools
import logging

import accounts
import quota_sources
import refresh_scheduler
from quota_charts import weekly_series_name
from quota_sources import mimo_snapshot, mimo_tracker, parse_codex_session_limits
from tps_sources import performance_signature, save_performance

log = logging.getLogger("Circlow")
PERFORMANCE_SAVE_SECONDS = 60
ACCOUNT_CHECK_SECONDS = 5
SIGN_IN_RECENT = 30            # a sign-in this recent at the first look is read too


class LocalSync:
    """Needs from the tray: snapshots, scheduler, icons, tps_monitor,
    history, usage, weekly, last_samples, accept_snapshot(),
    announce_resets(), source_working(), active_sources()."""

    def feed_scheduler(self, performance: dict, now: float) -> None:
        """Live state for the refresh cadence: generating or a live agent of
        the source (active), and the pointer on its icon or panel (hover)."""
        moved = False
        icons = getattr(self, "icons", None) or {}
        pointed = {provider for provider, icon in icons.items()
                   if getattr(icon, "details_visible", False) or getattr(icon, "hover_open", False)}
        if pointed:
            # The panel charts every source in use, so those are being looked at too.
            pointed |= set(self.active_sources(now))
        for provider in pointed - quota_sources.WATCHED:
            quota_sources.HOVER_STARTED[provider] = now          # a new look: its first read is a real check
        quota_sources.WATCHED = frozenset(pointed)
        quota_sources.ACTIVE = frozenset(p for p in self.scheduler.providers if self.source_working(p))
        for provider in icons:
            if provider in self.scheduler.providers:
                moved |= self.scheduler.hover(provider, provider in pointed, now)
        for provider in self.scheduler.providers:
            data = performance["providers"].get(provider)
            if data is None:
                continue
            sample = data.get("last_sample_at")
            previous = self.last_samples.get(provider)
            finished = sample is not None and previous is not None and sample > previous
            if sample is not None:
                self.last_samples[provider] = sample
            elif provider not in self.last_samples:
                self.last_samples[provider] = None
            moved |= self.scheduler.activity(provider, self.source_working(provider), finished, now)
        if moved:
            self.wake.set()

    def save_performance_if_changed(self, performance: dict, now: float) -> None:
        signature = performance_signature(performance)
        if signature == self.saved_signature and now - self.saved_at < PERFORMANCE_SAVE_SECONDS:
            return
        save_performance(performance)
        self.saved_signature, self.saved_at = signature, now

    def follow_accounts(self, now: float) -> None:
        """A sign-in to another account is read at once, not at the next
        scheduled read (Gemini's shows only in its reads)."""
        if now - getattr(self, "accounts_checked_at", 0.0) < ACCOUNT_CHECK_SECONDS or self.scheduler is None:
            return
        self.accounts_checked_at = now
        seen = self.__dict__.setdefault("accounts_seen", {})
        for provider in accounts.FILES:
            if provider not in self.snapshots:
                continue
            account = accounts.key(provider)
            if account and provider in seen and seen[provider] != account:
                # Signed in (again, or to another account): also ends the
                # long wait of a source that was signed out.
                self.scheduler.request([provider], now, "账号已切换")
                self.wake.set()
            seen[provider] = account
        self.follow_sign_ins(now)

    def follow_sign_ins(self, now: float) -> None:
        """A lapsed login renewed (the same account) is read at once too.
        Looked for only while the source is signed out."""
        marks = self.__dict__.setdefault("sign_ins_seen", {})
        snapshot = self.snapshots.get("claude")
        if snapshot is None or not refresh_scheduler.signed_out(getattr(snapshot, "error", None)):
            marks.pop("claude", None)
            return
        stamp = accounts.signed_in_at("claude")
        if stamp is None:
            return
        before = marks.get("claude")
        marks["claude"] = stamp
        # Saved since it was last looked at, or just before the first look
        # (signed in while the failing read was under way).
        if stamp > (before if before is not None else now - SIGN_IN_RECENT):
            log.info("claude signed in again")
            self.scheduler.request(["claude"], now, "已重新登录")
            self.wake.set()

    def account_changed(self, provider: str, old, fresh) -> None:
        """Figures of the account before are no trend of this one's."""
        if not quota_sources.switched(fresh, old):
            return
        log.info("%s now shows another account", provider)
        if provider == "gemini":
            quota_sources.ACCOUNT_SINCE[provider] = fresh.updated_at or 0.0
        if self.history is not None:
            self.history.clear(provider)
            self.history.save(force=True)

    def update_claude_locally(self, now: float) -> None:
        import claude_status
        record = claude_status.latest(now)
        old = self.snapshots.get("claude")
        seen = record.get("observed_at", record["updated_at"]) if record else 0
        if record and old is not None and seen > max(old.updated_at or 0, getattr(self, "claude_rejected_seen", 0),
                                                     quota_sources.ACCOUNT_SINCE.get("claude", 0.0)):
            # The status line only, never /usage: this runs on the 1 s TPS loop.
            # A reading behind what is shown (another session's older figure,
            # or less than the last /usage check) is not taken.
            native = quota_sources.native_claude_quota(record)
            native.account = old.account
            if not old.stale and quota_sources.claude_newer(native, old) is old:
                return
            fresh = quota_sources.keep_last_good(native, old)
            if fresh.error:
                self.claude_rejected_seen = seen
                self.accept_snapshot("claude", fresh, "status line")
                log.info("claude local quota read held: %s", fresh.error)
                return
            if not self.accept_snapshot("claude", fresh, "status line"):
                return
            self.announce_resets("claude", old, fresh, now)
            log.info("quota claude from native status: left=%s second=%s reset=%s/%s", fresh.remaining_percent,
                     fresh.secondary_remaining_percent, fresh.resets_at, fresh.secondary_resets_at)

    def update_codex_locally(self, now: float) -> None:
        """Codex writes fresh rate limits into its session record after every
        response; use them at once instead of waiting for the next App Server
        read.  A recorded "usage limit" error triggers an immediate read."""
        monitor = self.tps_monitor
        record = getattr(monitor, "codex_rate_limits", None)
        current = self.snapshots.get("codex")
        if (record and current is not None and record[0] > (current.updated_at or 0)
                and record[0] > now - 6 * 3600 and record[0] != getattr(self, "codex_record_seen", None)):
            self.codex_record_seen = record[0]
            fresh = parse_codex_session_limits(record[1], record[0])
            if (fresh and current.window_minutes and fresh.window_minutes
                    and current.window_minutes != fresh.window_minutes and current.updated_at
                    and not current.stale and not current.error):
                if self.scheduler is not None and now >= getattr(self, "codex_shape_check", 0):
                    self.codex_shape_check = now + 60
                    self.scheduler.request(["codex"], now, "核对额度周期")
                    self.wake.set()
            elif fresh is not None and self.codex_record_is_ours(fresh, current):
                fresh.account = current.account
                # Session records carry no free-reset count (and older ones no balance).
                if not current.stale:
                    fresh.reset_credits = current.reset_credits
                    if fresh.credits_balance is None:
                        fresh.credits_balance = current.credits_balance
                if self.accept_snapshot("codex", fresh, "session record"):
                    self.announce_resets("codex", current, fresh, now)
                    log.info("codex quota from session record: %.0f%% left, reset %s", fresh.remaining_percent, fresh.resets_at)
                    self.update_ui()
        hit = getattr(monitor, "codex_limit_hit_at", 0.0)
        if hit and hit > getattr(self, "codex_limit_seen", 0.0):
            self.codex_limit_seen = hit
            if self.scheduler is not None:
                self.scheduler.request(["codex"], now + 3, "额度用尽")
                self.wake.set()
            log.info("codex usage-limit error recorded at %s; refreshing", hit)

    @staticmethod
    def codex_record_is_ours(fresh, current) -> bool:
        """After a switch, a session begun before it still records the other
        account's limits: those end their week at another time."""
        if "codex" not in quota_sources.ACCOUNT_SINCE:
            return True
        if (fresh.updated_at or 0.0) <= quota_sources.ACCOUNT_SINCE["codex"]:
            return False
        def weekly(item):
            return item.resets_at if getattr(item, "window_minutes", None) == 10080 else item.secondary_resets_at
        mine, theirs = weekly(current), weekly(fresh)
        return not mine or not theirs or abs(mine - theirs) <= 3600

    def update_mimo_locally(self, now: float) -> None:
        """Fold new local MiMo token records into the Credits view (no network)."""
        tracker = mimo_tracker()
        # Only the observations added since the last second; re-reading the
        # whole day of events every second was a full pass for nothing.
        events = self.tps_monitor.events
        total = getattr(self.tps_monitor, "added_total", None)
        if total is None:
            fresh = events
        else:
            count = min(len(events), max(0, total - self.mimo_ingested))
            fresh = list(itertools.islice(reversed(events), count))[::-1] if count else []
            self.mimo_ingested = total
        added = tracker.ledger.ingest(fresh) if fresh else 0
        tracker.ledger.save()
        if added or now - self.mimo_view_at >= 60:
            self.mimo_view_at = now
            fresh = mimo_snapshot(tracker.view(now))
            if fresh.remaining_percent is not None or self.snapshots["mimo"].remaining_percent is None:
                self.accept_snapshot("mimo", fresh, "ledger")

    def note_weeks(self) -> None:
        """Record any weekly window whose week just ended (WeeklyLedger)."""
        ledger = getattr(self, "weekly", None)
        if ledger is None:
            return
        for provider, (readings, _remaining, _resets_at) in self.weekly_windows().items():
            name = weekly_series_name(self.snapshots.get(provider))
            if name and ledger.note(name, provider, readings, getattr(self, "usage", None)):
                log.info("weekly window %s: a completed week recorded", name)
