import time
import shutil
import os
from datetime import datetime
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cli_usage
import cli_quota
import json
import subprocess
import tempfile
import quota_sources
import sys
import psutil
from cli_usage import parse_agy_usage_json, parse_grok_usage, parse_reset, run_temporary_usage

# Avoid Store/venv application aliases in real process-lifecycle fixtures.
PYTHON_EXE = psutil.Process().exe()


class JsonRpcLifecycleTests(unittest.TestCase):
    def test_repeated_reads_reap_launcher_descendants_and_reader_threads(self):
        self._check_tree_cleanup(timeout=False, repeats=3)

    def test_timeout_reaps_launcher_descendants_without_stopping_other_clients(self):
        self._check_tree_cleanup(timeout=True, repeats=1)

    def _check_tree_cleanup(self, timeout, repeats):
        # A real launcher -> intermediate -> server chain reproduces Windows
        # cmd -> Node -> Codex, including the inherited stdout pipe.
        worker = '''import json, os, subprocess, sys, time
if len(sys.argv) > 1:
    child = subprocess.Popen([sys.executable, "-u", __file__, *sys.argv[2:]])
    child.wait()
else:
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "hang":
            time.sleep(60)
        else:
            print(json.dumps({"id": request["id"], "result": {"pid": os.getpid()}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "rpc_worker.py"
            script.write_text(worker, encoding="utf-8")
            unrelated = subprocess.Popen([PYTHON_EXE, "-c", "import time; time.sleep(60)"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                for _ in range(repeats):
                    rpc = quota_sources._JsonRpcProcess([PYTHON_EXE, "-u", str(script), "launcher", "intermediate"])
                    owned = []
                    try:
                        leaf_pid = rpc.request("ping", None)["pid"]
                        owned = psutil.Process(rpc.process.pid).children(recursive=True)
                        self.assertGreaterEqual(len(owned), 2)
                        self.assertIn(leaf_pid, [child.pid for child in owned])
                        if timeout:
                            with self.assertRaises(TimeoutError):
                                rpc.request("hang", None, timeout=0.05)
                    finally:
                        rpc.close()
                    _, alive = psutil.wait_procs(owned, timeout=3)
                    self.assertEqual(alive, [])
                    self.assertIsNotNone(rpc.process.poll())
                    self.assertFalse(rpc._reader.is_alive())
                    self.assertTrue(rpc.process.stdin.closed)
                    self.assertTrue(rpc.process.stdout.closed)
                    self.assertIsNone(unrelated.poll())
            finally:
                unrelated.kill()
                unrelated.wait(timeout=3)


class GrokIsolationTests(unittest.TestCase):
    def test_grok_2_prints_its_limit_without_a_session(self):
        out = json.dumps({"status": "ok", "plan": "Premium", "period": "weekly", "usedPercent": 1.56,
                          "resetsAt": "2026-12-08T03:02:55Z", "payAsYouGo": {"mode": "unlimited", "usedCents": 0}})
        done = subprocess.CompletedProcess([], 0, out, "")
        with patch.object(cli_quota.process_jail, "run", return_value=done) as run, \
                patch.object(cli_quota, "read_usage", side_effect=AssertionError("no session")):
            snapshot = quota_sources.get_grok_quota()
        self.assertEqual(run.call_args.args[0][1:], ["usage", "--json"])
        self.assertEqual(run.call_args.kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")
        self.assertEqual((snapshot.used_percent, snapshot.resets_at, snapshot.window_minutes, snapshot.error),
                         (1.56, 1796698975, 10080, None))

    def test_signed_out_grok_says_so_and_is_not_read_again_until_a_sign_in(self):
        from refresh_scheduler import RefreshScheduler
        said = subprocess.CompletedProcess([], 1, "", "Error: Not signed in. To authenticate without a browser, run:\n"
                                                     "  grok login --device-code\n")
        with patch.object(cli_quota.process_jail, "run", return_value=said), \
                patch.object(cli_quota, "read_usage", side_effect=AssertionError("no session")):
            snapshot = quota_sources.get_grok_quota()
        self.assertEqual(snapshot.error, cli_usage.GROK_SIGNED_OUT)
        scheduler = RefreshScheduler(["grok"], 100)
        scheduler.completed("grok", snapshot, 100)
        self.assertEqual((scheduler.due["grok"], scheduler.reason["grok"]), (100 + 6 * 3600, "未登录"))
        self.assertFalse(scheduler.hover("grok", True, 200))            # looking at it does not read it either
        scheduler.request(["grok"], 300, "账号已切换")                     # a sign-in does
        self.assertEqual(scheduler.due["grok"], 300)

    def test_grok_falls_back_when_the_cli_requires_terminal_usage(self):
        quota = {"used_percent": 30.0, "remaining_percent": 70.0, "resets_at": 5, "window_minutes": 10080}
        errors = ("error: unrecognized subcommand 'usage'\n",
                  "Error: `grok usage` can't show your plan's usage here yet. Run /usage inside grok instead.\n")
        for error in errors:
            with self.subTest(error=error), \
                    patch.object(cli_quota.process_jail, "run",
                                 return_value=subprocess.CompletedProcess([], 1, "", error)), \
                    patch.object(cli_quota, "read_usage", return_value=quota) as session:
                snapshot = quota_sources.get_grok_quota()
                self.assertEqual(snapshot.remaining_percent, 70.0)
                self.assertFalse(snapshot.stale)
                self.assertIsNone(snapshot.error)
                session.assert_called_once()

    def test_grok_reports_billing_errors_without_starting_a_session(self):
        broken = subprocess.CompletedProcess([], 1, "{\"status\": \"error\", \"partialFailure\": \"billing\"}", "")
        with patch.object(cli_quota.process_jail, "run", return_value=broken), \
                patch.object(cli_quota, "read_usage", side_effect=AssertionError("not for a working Grok 2")):
            self.assertIn("billing", quota_sources.get_grok_quota().error)

    def test_native_startup_hang_is_bounded_and_preserves_last_good_quota(self):
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("worker", 35)
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"LOCALAPPDATA": folder}), \
                patch.object(cli_usage, "run_grok_usage", return_value=None), \
                patch.object(cli_quota, "no_quota_reason") as claude_status, \
                patch.object(cli_quota.process_jail, "popen", return_value=process), \
                patch.object(cli_quota, "stop_worker") as stop:
            snapshot = quota_sources.get_grok_quota()
            self.assertIn("35 秒", snapshot.error)
            self.assertIn("隐藏终端初始化", snapshot.error)
            process.wait.assert_called_once_with(timeout=35)
            stop.assert_called_once_with(process)
            claude_status.assert_not_called()
            old = quota_sources.QuotaSnapshot("grok", "Grok", 10080, 30, 70, 2_000_000, 1_000_000, False, None)
            kept = quota_sources.keep_last_good(snapshot, old)
            self.assertEqual(kept.remaining_percent, 70)
            self.assertTrue(kept.stale)

    def test_repeated_frozen_reads_get_fresh_workers_and_transfer_cli_reset(self):
        commands = []
        def start(command, **kwargs):
            commands.append(command)
            self.assertEqual(command[1], "--grok-quota-worker")
            Path(command[-1]).write_text(json.dumps({"quota": {"remaining_percent": 70},
                "cli": {"next_reset": "Next reset: October 27, 11:02"}}), encoding="utf-8")
            return Mock()
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"LOCALAPPDATA": folder}), \
                patch.object(cli_quota.sys, "frozen", True, create=True), \
                patch.object(cli_quota.process_jail, "popen", side_effect=start):
            for _ in range(2):
                raw = {}
                self.assertEqual(cli_quota.read_usage("grok.exe", "grok", raw)["remaining_percent"], 70)
                self.assertEqual(raw["next_reset"], "Next reset: October 27, 11:02")
            self.assertNotEqual(commands[0][-1], commands[1][-1])
            self.assertEqual(list((Path(folder) / "Circlow/work").iterdir()), [])

    def test_grok_worker_exports_only_quota_lines_without_identity(self):
        text = "private@example.test\nWeekly limit: 30%\nNext reset: October 27, 11:02\nSECRET-TOKEN"
        with tempfile.TemporaryDirectory() as folder, patch.object(cli_quota, "run_temporary_usage", return_value=text):
            destination = Path(folder) / "result.json"
            self.assertEqual(cli_quota.worker("grok.exe", str(destination), "grok"), 0)
            result = destination.read_text(encoding="utf-8")
            self.assertNotIn("private@", result)
            self.assertNotIn("SECRET-TOKEN", result)
            parsed = json.loads(result)
            self.assertEqual(parsed["quota"]["remaining_percent"], 70)
            self.assertEqual(parsed["cli"]["next_reset"], "Next reset: October 27, 11:02")

    def test_timeout_cleanup_targets_only_the_owned_worker_tree(self):
        process = Mock(pid=1234)
        children = [Mock(), Mock()]
        with patch.object(cli_quota.psutil, "Process") as lookup:
            lookup.return_value.children.return_value = children
            cli_quota.stop_worker(process)
        lookup.assert_called_once_with(1234)
        lookup.return_value.children.assert_called_once_with(recursive=True)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)
        for child in children:
            child.kill.assert_called_once_with()


class QuotaTests(unittest.TestCase):
    def test_claude_repaint_after_restart_does_not_announce_an_old_reset(self):
        from dataclasses import replace
        now = time.time()
        cached = quota_sources.QuotaSnapshot("claude", "Claude", 300, 23, 77, int(now + 3600),
                                             now - 120, False, None, 10080, 79, 21, int(now + 7200),
                                             changed_at=now - 180, secondary_changed_at=now - 120)
        old = quota_sources.decode_snapshots({"providers": [cached.to_dict()]})["claude"]
        self.assertEqual(old.changed_at, cached.changed_at)
        idle = replace(cached, used_percent=1, remaining_percent=99, updated_at=now, changed_at=now - 9000)
        with patch.dict(quota_sources._CLAUDE_PROBE, {}, clear=True):
            held = quota_sources.keep_last_good(idle, old)
            self.assertTrue(held.held)
            self.assertEqual(held.remaining_percent, 77)
            self.assertTrue(quota_sources._CLAUDE_PROBE["verify"])
            real = replace(cached, used_percent=1, remaining_percent=99, updated_at=now, changed_at=now)
            self.assertFalse(quota_sources.keep_last_good(real, old).held)

    def test_claude_same_window_drop_is_held_as_stale_not_a_reset(self):
        now = time.time()
        reset, week = int(now + 3600), int(now + 7200)
        old = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 80, 20, reset, now - 60, False, None,
                                           10080, 83, 17, week)
        false = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 30, 70, reset, now, False, None,
                                             10080, 71, 29, week)
        held = quota_sources.keep_last_good(false, old)
        self.assertEqual((held.remaining_percent, held.secondary_remaining_percent), (20, 17))
        self.assertTrue(held.stale)
        self.assertIn("异常回升", held.error)
        recovered = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 81, 19, reset, now + 60, False, None,
                                                 10080, 84, 16, week)
        self.assertIs(quota_sources.keep_last_good(recovered, old), recovered)
        full_same_reset = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 3, 97, reset, now + 60,
                                                       False, None, 10080, 84, 16, week)
        self.assertIs(quota_sources.keep_last_good(full_same_reset, old), full_same_reset)
        changed_reset = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 0, 100, reset + 5 * 3600, now + 60,
                                                     False, None, 10080, 84, 16, week)
        self.assertIs(quota_sources.keep_last_good(changed_reset, old), changed_reset)

    def test_gemini_refresh_replaces_old_argon_pools_and_failure_does_not_reuse_them(self):
        def read(groups):
            parsed = parse_agy_usage_json({"command": {"data": {"groups": groups}}})
            with patch.object(quota_sources, "run_agy_usage", return_value=parsed):
                return quota_sources.get_gemini_quota()
        argon = {"name": "Argon", "buckets": [{"id": "argon-weekly", "remaining_fraction": .5}]}
        gemini = {"name": "Gemini Models", "buckets": [{"id": "gemini-5h", "remaining_fraction": .8}]}
        third = {"name": "Claude Models", "buckets": [{"id": "3p-5h", "remaining_fraction": .6}]}
        old = read([argon, gemini, third])
        fresh = quota_sources.keep_last_good(read([gemini, third]), old)
        self.assertEqual([p["key"] for p in fresh.pools], ["claude_gpt", "gemini"])
        self.assertEqual(fresh.remaining_percent, 60)
        failed = quota_sources.keep_last_good(quota_sources.placeholder("gemini", "读取失败"), old)
        self.assertIsNone(failed.pools)
        self.assertIsNone(failed.remaining_percent)
        weekly = read([{"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "remaining_fraction": .8}]}])
        self.assertIn("每周", weekly.label)

    def test_agy_account_comes_from_the_log_of_that_usage_run(self):
        started = datetime(2026, 11, 21, 0, 22, 4).timestamp()
        usage = "I1121 applyAuthResult: email={}, authMethod=consumer\nI1121 Print mode: running slash command /usage\n"
        with tempfile.TemporaryDirectory() as folder:
            def log(name, text):
                Path(folder, name).write_text(text, encoding="utf-8")
            log("cli-20261121_002204.log", usage.format("Second@Example.com"))      # this run
            log("cli-20261121_002205.log", "I1121 applyAuthResult: email=main@example.com\n")   # a session, no /usage
            log("cli-20261121_000011.log", usage.format("main@example.com"))         # an earlier run
            log("cli-20261121_003000.log", usage.format("main@example.com"))         # a later one
            log("cli.log", usage.format("main@example.com"))
            self.assertEqual(cli_usage.agy_account(started, started + 3, folder), cli_usage.account_key("second@example.com"))
            log("cli-20261121_002206.log", usage.format("main@example.com"))         # two runs disagree
            self.assertIsNone(cli_usage.agy_account(started, started + 3, folder))
            self.assertIsNone(cli_usage.agy_account(started + 600, started + 603, folder))
            self.assertIsNone(cli_usage.agy_account(started, started + 3, Path(folder, "missing")))
        self.assertNotIn("example", cli_usage.account_key("main@example.com"))

    AGY_OK = json.dumps({"status": "SUCCESS", "command": {"data": {"groups": [
        {"name": "Gemini Models", "buckets": [{"id": "gemini-5h", "remaining_fraction": .5}]}]}}})

    def test_agy_usage_logs_to_a_temporary_file_that_is_removed(self):
        # agy's own log folder grew by ~1,000 files a day; each read now
        # names its log itself, takes the account from it and deletes it.
        seen = []

        def agy(_exe, _env, _timeout, log_file):
            seen.append(log_file)
            log_file.write_text("I1122 applyAuthResult: email=Second@Example.com, authMethod=consumer\n"
                                "I1122 Print mode: running slash command /usage\n", encoding="utf-8")
            return subprocess.CompletedProcess([], 0, self.AGY_OK, "")
        with tempfile.TemporaryDirectory() as folder, patch.object(cli_usage, "_agy_process", side_effect=agy), \
                patch.object(cli_usage, "agy_account", side_effect=AssertionError("agy's folder is not searched")), \
                patch.object(cli_usage, "agy_offline", return_value=False), patch.object(cli_usage, "agy_env", return_value={}):
            parsed = cli_usage.run_agy_usage("agy", log_dir=folder)
            self.assertEqual(parsed["account"], cli_usage.account_key("second@example.com"))
            self.assertEqual(parsed["remaining_percent"], 50.0)
            self.assertEqual(Path(seen[0]).parent, Path(folder))
            self.assertEqual(os.listdir(folder), [])

    def test_an_agy_without_log_file_falls_back_to_its_own_folder(self):
        calls = []

        def agy(_exe, _env, _timeout, log_file):
            calls.append(log_file)
            if log_file is not None:
                return subprocess.CompletedProcess([], 2, "", "flags provided but not defined: -log-file\nUsage of agy:")
            return subprocess.CompletedProcess([], 0, self.AGY_OK, "")
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(cli_usage, "_agy_process", side_effect=agy), \
                    patch.object(cli_usage, "agy_account", return_value="fromfolder"), \
                    patch.object(cli_usage, "agy_offline", return_value=False), patch.object(cli_usage, "agy_env", return_value={}):
                self.assertEqual(cli_usage.run_agy_usage("agy", log_dir=folder)["account"], "fromfolder")
                self.assertEqual(os.listdir(folder), [])
                self.assertEqual(cli_usage.run_agy_usage("agy", log_dir=folder)["account"], "fromfolder")
            self.assertEqual(calls[1:], [None, None])     # asked once; later reads go straight to the old way
        finally:
            cli_usage._AGY_LOG_FLAG["known"] = True

    def test_a_background_agy_read_cannot_open_a_sign_in_page_or_update_itself(self):
        # Silent sign-in fails without a network (a dark wake): agy then opened
        # Google's page and waited for a code that nobody could give it.
        with tempfile.TemporaryDirectory() as folder, patch.object(cli_usage.sys, "platform", "darwin"), \
                patch.dict(os.environ, {"PATH": "/usr/bin"}):
            env = cli_usage.agy_env(folder)
            self.assertEqual(env["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")      # agy ignores "1"
            self.assertEqual(env["PATH"].split(os.pathsep), [folder, "/usr/bin"])
            self.assertNotIn("SSH_CONNECTION", env)     # would move agy off the keychain
            opener = Path(folder, "open")
            if os.name == "posix":
                self.assertEqual(subprocess.run([str(opener), "https://accounts.google.com"], timeout=5).returncode, 0)
            opener.write_text("something else", encoding="utf-8")
            cli_usage.agy_env(folder)
            self.assertEqual(opener.read_text(encoding="utf-8"), cli_usage._AGY_OPENER_SCRIPT)
            self.assertEqual(os.listdir(folder), ["open"])
        with patch.object(cli_usage.sys, "platform", "win32"), patch.dict(os.environ, {"PATH": "C:\\Windows"}):
            self.assertEqual(cli_usage.agy_env()["PATH"], "C:\\Windows")

    def test_agy_is_not_started_without_a_network(self):
        with patch.object(cli_usage, "agy_offline", return_value=True), \
                patch.object(cli_usage, "_agy_process", side_effect=AssertionError("agy must not run")):
            with self.assertRaisesRegex(RuntimeError, cli_usage.AGY_OFFLINE):
                cli_usage.run_agy_usage("agy")
        lookup = patch.object(cli_usage.socket, "getaddrinfo", side_effect=cli_usage.socket.gaierror(8, "no name"))
        with lookup, patch.object(cli_usage.urllib.request, "getproxies", return_value={}):
            self.assertTrue(cli_usage.agy_offline())
        with lookup, patch.object(cli_usage.urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:1"}):
            self.assertFalse(cli_usage.agy_offline())       # the proxy looks the name up

    def test_an_agy_waiting_for_a_sign_in_says_so_instead_of_timing_out(self):
        def agy(text):
            def run(_exe, _env, timeout, log_file):
                log_file.write_text(text, encoding="utf-8")
                raise subprocess.TimeoutExpired(["agy"], timeout)
            return run
        with tempfile.TemporaryDirectory() as folder, patch.object(cli_usage, "agy_offline", return_value=False), \
                patch.object(cli_usage, "agy_env", return_value={}):
            with patch.object(cli_usage, "_agy_process", side_effect=agy("I1124 Print mode: triggering interactive OAuth\n")):
                with self.assertRaises(RuntimeError) as caught:
                    cli_usage.run_agy_usage("agy", log_dir=folder)
            self.assertEqual(str(caught.exception), cli_usage.AGY_SIGN_IN)
            with patch.object(cli_usage, "_agy_process", side_effect=agy("I1124 Print mode: silent auth succeeded\n")), \
                    self.assertRaises(subprocess.TimeoutExpired):
                cli_usage.run_agy_usage("agy", log_dir=folder)
            self.assertEqual(os.listdir(folder), [])
        self.assertLessEqual(len(cli_usage.AGY_SIGN_IN), 24)        # the panel shows it whole

    def test_a_sign_in_to_another_gemini_account_is_followed_at_once(self):
        def read(left, at, account):
            pools = [{"key": "argon", "label": "Argon", "remaining_percent": left, "used_percent": 100 - left}]
            return quota_sources.QuotaSnapshot("gemini", "Gemini · Argon", 10080, 100 - left, left, 5000, at,
                                               False, None, pools=pools, account=account)
        mine = read(47.0, 1000.0, "mine")
        moved = quota_sources.keep_last_good(read(100.0, 1060.0, "other"), mine)
        self.assertEqual((moved.remaining_percent, moved.account, moved.stale, moved.error), (100.0, "other", False, None))
        unknown = quota_sources.keep_last_good(read(44.0, 1100.0, None), mine)
        self.assertEqual((unknown.remaining_percent, unknown.account), (44.0, "mine"))
        failed = quota_sources.keep_last_good(quota_sources.placeholder("gemini", "读取失败：TimeoutExpired"), mine)
        self.assertEqual((failed.remaining_percent, failed.stale, failed.held, failed.account), (47.0, True, False, "mine"))
        self.assertIn("Timeout", failed.error)

    def test_a_sign_in_to_another_account_drops_the_figures_of_the_one_before(self):
        def read(provider, used, at, account, error=None):
            return quota_sources.QuotaSnapshot(provider, provider, 300, None if error else used, None if error else 100 - used,
                                               9000, at, False, error, account=account)
        with patch.dict(quota_sources.ACCOUNT_SINCE, clear=True), \
                patch.object(quota_sources.accounts, "key", side_effect=lambda provider: {"codex": "new", "claude": "new"}.get(provider)), \
                patch.object(quota_sources, "_reader", side_effect=lambda provider: lambda: {
                    "codex": read("codex", 0, 1, None, "读取失败：OSError: x"), "claude": read("claude", 1, 9, None),
                    "grok": read("grok", 2, 9, None, "坏了")}[provider]):
            old = {"codex": read("codex", 60, 5, "old"), "claude": read("claude", 60, 5, "old"), "grok": read("grok", 60, 5, "old")}
            quota_sources._CLAUDE_PROBE.update(snapshot=old["claude"], at=5.0)
            got = quota_sources.collect(("codex", "claude", "grok"), old)
            self.assertEqual(quota_sources._CLAUDE_PROBE, {})                      # the old account's /usage is gone
            self.assertEqual(set(quota_sources.ACCOUNT_SINCE), {"codex", "claude"})
        self.assertEqual((got["codex"].used_percent, got["codex"].account), (None, "new"))     # failed: not the old account's
        self.assertEqual((got["claude"].used_percent, got["claude"].account, got["claude"].held), (1, "new", False))
        self.assertEqual((got["grok"].used_percent, got["grok"].account, got["grok"].stale), (60, "old", True))   # signed out

    @patch("accounts.claude_usage", new=lambda: None)
    def test_claude_status_line_from_before_the_switch_is_not_read(self):
        import claude_status
        now = time.time()
        report = {"updated_at": now, "observed_at": now - 60,
                  "rate_limits": {"five_hour": {"used_percentage": 80, "resets_at": now + 900}}}
        probe = quota_sources.QuotaSnapshot("claude", "Claude Code", 300, 3, 97, now + 9000, now, False, None)
        with patch.object(claude_status, "latest", return_value=report), patch.dict(quota_sources._CLAUDE_PROBE, clear=True), \
                patch.object(quota_sources, "_claude_probe", return_value=probe), \
                patch.dict(quota_sources.ACCOUNT_SINCE, {"claude": now - 5}, clear=True):
            self.assertEqual(quota_sources.get_claude_quota().used_percent, 3)

    def test_a_reading_set_aside_keeps_the_usual_pace(self):
        from refresh_scheduler import RefreshScheduler
        held = quota_sources.QuotaSnapshot("gemini", "Gemini", 10080, 53, 47, 5000, 100, True, "核对中", held=True, account="mine")
        scheduler, plain = RefreshScheduler(("gemini",), 0), RefreshScheduler(("gemini",), 0)
        fine = quota_sources.QuotaSnapshot("gemini", "Gemini", 10080, 53, 47, 5000, 100, False, None)
        for moment in (100, 200, 300):
            for each, snapshot in ((scheduler, held), (plain, fine)):
                each.take_due(moment)
                each.completed("gemini", snapshot, moment)
            self.assertEqual(scheduler.due["gemini"], plain.due["gemini"])
            self.assertEqual(scheduler.failures["gemini"], 0)

    def test_the_snapshot_cache_is_written_only_when_a_reading_changed(self):
        snapshot = quota_sources.QuotaSnapshot("codex", "Codex", 300, 10, 90, 5000, 100.0, False, None)
        with tempfile.TemporaryDirectory() as folder, patch.object(quota_sources, "CACHE_PATH", Path(folder, "state.json")), \
                patch.dict(quota_sources._SAVED_CACHE, clear=True):
            quota_sources.save_cached_snapshots({"codex": snapshot})
            # NTFS file times have 100 ns resolution.
            stamp = 1_000_000_000
            os.utime(quota_sources.CACHE_PATH, ns=(stamp, stamp))
            unchanged = quota_sources.CACHE_PATH.stat().st_mtime_ns
            quota_sources.save_cached_snapshots({"codex": snapshot})
            self.assertEqual(quota_sources.CACHE_PATH.stat().st_mtime_ns, unchanged)
            quota_sources.save_cached_snapshots({"codex": quota_sources.replace(snapshot, updated_at=200.0)})
            self.assertNotEqual(quota_sources.CACHE_PATH.stat().st_mtime_ns, unchanged)
            self.assertEqual(quota_sources.load_cached_snapshots()["codex"].updated_at, 200.0)

    def test_cached_gemini_account_survives_a_restart(self):
        snapshot = quota_sources.QuotaSnapshot("gemini", "Gemini", 10080, 53, 47, 5000, 100.0, False, None, account="mine")
        with tempfile.TemporaryDirectory() as folder, patch.object(quota_sources, "CACHE_PATH", Path(folder, "state.json")):
            quota_sources.save_cached_snapshots({"gemini": snapshot})
            self.assertEqual(quota_sources.load_cached_snapshots()["gemini"].account, "mine")

    def sample(self, remaining=40.0, stale=False, error=None):
        return quota_sources.QuotaSnapshot(
            "sample", "Sample", 300, 100 - remaining, remaining, int(time.time()) + 100,
            time.time(), stale, error,
        )

    def test_unknown_does_not_invent_values(self):
        value = quota_sources._unknown("sample", "Sample", 300, "not available")
        self.assertIsNone(value.used_percent)
        self.assertIsNone(value.remaining_percent)
        self.assertIn("not available", value.error)

    def test_gemini_label_and_window(self):
        gemini = {"name": "Gemini Models", "buckets": [{"id": "gemini-5h", "remaining_fraction": 0.9}]}
        argon = {"name": "Argon", "buckets": [{"id": "argon-weekly", "remaining_fraction": 0.75}]}
        claude = {"name": "Claude/GPT Models", "buckets": [{"id": "claude-gpt-5h", "remaining_fraction": 0.8}]}
        for groups, minutes, label, keys in (
            ([gemini], 300, "5 小时", ["gemini"]),
            ([gemini, claude, argon], 10080, "Argon", ["argon", "claude_gpt", "gemini"]),
        ):
            with self.subTest(pools=keys):
                parsed = parse_agy_usage_json({"status": "SUCCESS", "command": {"data": {"groups": groups}}})
                with patch.object(quota_sources, "run_agy_usage", return_value=parsed):
                    value = quota_sources.get_gemini_quota()
                self.assertIsNone(value.error)
                self.assertEqual(value.window_minutes, minutes)
                self.assertIn(label, value.label)
                self.assertEqual([pool["key"] for pool in value.pools], keys)
                self.assertEqual(value.remaining_percent, 90 if len(keys) == 1 else 75)

    def test_failure_preserves_old_value_and_marks_stale(self):
        old = self.sample(42)
        original_codex = quota_sources.get_codex_quota
        quota_sources.get_codex_quota = lambda: quota_sources._unknown(
            "codex", "Codex", None, "read failed"
        )
        try:
            # Only Codex: collect_all would also start the real Grok/Claude CLIs.
            result = quota_sources.collect(["codex"], {"codex": old})["codex"]
        finally:
            quota_sources.get_codex_quota = original_codex
        self.assertEqual(result.remaining_percent, 42)
        self.assertTrue(result.stale)
        self.assertIsNotNone(result.error)

    def test_dump_snapshot_redacts_account_identity(self):
        text = quota_sources.dump_snapshot({"sample": self.sample()})
        self.assertIn("Sample", text)
        self.assertNotIn("accountId", text)
        self.assertNotIn("token", text.lower())

    def test_cli_usage_parser_reads_grok_percentage_and_reset(self):
        text = "Weekly limit: 56%\nNext reset: September 28, 11:53"
        parsed = parse_grok_usage(text)
        self.assertEqual(parsed["used_percent"], 56.0)
        self.assertEqual(parsed["remaining_percent"], 44.0)
        self.assertIsNotNone(parsed["resets_at"])

    def test_cli_usage_parser_reads_grok_panel_layout(self):
        # Grok 1.0.77 draws /usage as a panel: title, bar + percent, reset row,
        # each placed with a cursor move instead of a newline.
        box = "\x1b[38;2;88;88;88m│"
        text = (f"\x1b[14;31H{box}  \x1b[1mWeekly limit (SuperGrok)\x1b[22m          {box}"
                f"\x1b[16;31H{box}  ███████████████████████░░░░░░░  76%          {box}"
                f"\x1b[17;31H{box}  Resets: November 10, 11:02          {box}"
                f"\x1b[18;31H{box}  Loading session usage   {box}")
        parsed = parse_grok_usage(text)
        self.assertEqual(parsed["used_percent"], 76.0)
        self.assertEqual(parsed["remaining_percent"], 24.0)
        reset = datetime.fromtimestamp(parsed["resets_at"])
        self.assertEqual((reset.month, reset.day, reset.hour, reset.minute), (11, 10, 11, 2))

    @unittest.skipUnless(os.name == "nt", "Windows pywinpty behavior")
    def test_grok_waits_for_slow_session_and_retries_unavailable_usage(self):
        clock = [0.0]
        queries = []
        terminal = Mock()
        terminal.spawn.return_value = True
        terminal.isalive.return_value = True
        terminal.pid = 123

        def read(blocking=False):
            self.assertFalse(blocking)
            if queries and queries[-1] >= 6:
                return "Weekly limit: 17%\nNext reset: October 5, 11:53"
            if queries:
                return "Session usage is unavailable until the session starts."
            return "Signing in… starting your session."

        def write(text):
            if text == "/usage":
                queries.append(clock[0])

        terminal.read.side_effect = read
        terminal.write.side_effect = write
        with patch.object(cli_usage, "_create_terminal", return_value=(terminal, False)), patch.object(
            cli_usage.time, "monotonic", side_effect=lambda: clock[0]
        ), patch.object(cli_usage.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), patch.object(cli_usage.os, "kill") as kill:
            text = run_temporary_usage("grok.exe", ["--minimal"], timeout=10)
        self.assertEqual(len(queries), 2)
        self.assertGreaterEqual(queries[0], 4)
        self.assertEqual(parse_grok_usage(text)["remaining_percent"], 83)
        kill.assert_called_once_with(123, cli_usage.signal.SIGTERM)

    @unittest.skipUnless(os.name == "nt", "Windows pywinpty behavior")
    def test_grok_timeout_does_not_use_context_percent_or_leak_terminal_output(self):
        clock = [0.0]
        terminal = Mock()
        terminal.spawn.return_value = True
        terminal.isalive.return_value = True
        terminal.pid = 123
        terminal.read.return_value = "minimal · /help 2.2K /256K (1%) identity-must-stay-private"
        with patch.object(cli_usage, "_create_terminal", return_value=(terminal, False)), patch.object(
            cli_usage.time, "monotonic", side_effect=lambda: clock[0]
        ), patch.object(cli_usage.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), patch.object(cli_usage.os, "kill") as kill:
            with self.assertRaisesRegex(TimeoutError, "Weekly limit") as caught:
                run_temporary_usage("grok.exe", ["--minimal"], timeout=1)
        self.assertNotIn("identity", str(caught.exception))
        kill.assert_called_once_with(123, cli_usage.signal.SIGTERM)

    @unittest.skipUnless(os.name == "nt", "Windows console initialization")
    def test_grok_initializes_hidden_console_only_when_standard_handles_are_missing(self):
        kernel32 = Mock()
        kernel32.GetStdHandle.return_value = None
        kernel32.GetConsoleWindow.return_value = 456
        kernel32.AllocConsole.return_value = 1
        user32 = Mock()
        with patch.object(cli_usage.ctypes.windll, "kernel32", kernel32), patch.object(
            cli_usage.ctypes.windll, "user32", user32
        ), patch.object(cli_usage, "PTY", return_value=Mock()):
            _, owned = cli_usage._create_terminal()
            self.assertTrue(owned)
            kernel32.AllocConsole.assert_called_once()
            user32.ShowWindow.assert_called_once_with(456, 0)
            kernel32.reset_mock()
            kernel32.GetStdHandle.return_value = 123
            _, owned = cli_usage._create_terminal()
            self.assertFalse(owned)
            kernel32.AllocConsole.assert_not_called()

    def test_grok_ignores_session_context_and_handles_terminal_escape_sequences(self):
        text = "2.2K /256K (1%)\nWeekly \x1b[32mlimit:\x1b[0m 17%\nNext reset: October 5, 11:53"
        self.assertEqual(parse_grok_usage(text)["remaining_percent"], 83)
        with self.assertRaises(ValueError):
            parse_grok_usage("2.2K /256K (1%)")

    def test_cli_reset_parser_reads_next_reset_line(self):
        text = "5-hour limit: 25% used\nNext reset: 2026-09-23 14:00"
        self.assertIsNotNone(parse_reset(text))

    def test_agy_usage_json_reads_gemini_five_hour_bucket(self):
        payload = {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "remaining_fraction": 0.88},
                                {
                                    "id": "gemini-5h",
                                    "remaining_fraction": 0.625,
                                    "reset_time": "2026-09-23T06:00:00Z",
                                },
                            ],
                        }
                    ]
                }
            },
        }
        parsed = parse_agy_usage_json(payload)
        self.assertEqual(parsed["window_minutes"], 300)
        self.assertEqual(parsed["remaining_percent"], 62.5)
        self.assertEqual(parsed["used_percent"], 37.5)
        self.assertEqual(parsed["resets_at"], 1790143200)
        self.assertEqual([(item["window_minutes"], item["remaining_percent"]) for item in parsed["pools"][0]["windows"]],
                         [(300, 62.5), (10080, 88.0)])

    def test_agy_keeps_both_windows_in_each_pool_in_the_cache_and_details(self):
        from forecast import QuotaHistory, pool_window_series
        from quota_charts import detail_windows
        payload = {"command": {"data": {"groups": [
            {"name": name, "buckets": [
                {"id": f"{key}-5h", "remaining_fraction": .6},
                {"id": f"{key}-7-day", "remaining_fraction": .9, "reset_time": "1970-01-01T00:00:00Z"},
            ]} for name, key in (("Gemini Models", "gemini"), ("Claude and GPT models", "3p"))
        ]}}}
        parsed = parse_agy_usage_json(payload)
        quota = quota_sources.QuotaSnapshot("gemini", "Gemini", 300, 40, 60, None, time.time(), False, None,
                                           pools=parsed["pools"])
        cache = quota_sources.decode_snapshots({"providers": [quota.to_dict()]})["gemini"]
        self.assertEqual([(label, value) for label, value, *_ in detail_windows(cache)], [
            ("Claude/GPT · 5 小时", 60), ("Claude/GPT · 7 天", 90), ("Gemini · 5 小时", 60), ("Gemini · 7 天", 90),
        ])
        with tempfile.TemporaryDirectory() as folder:
            history = QuotaHistory(Path(folder) / "history.json")
            self.assertTrue(history.record(quota))
            for pool in quota.pools:
                for window in pool["windows"]:
                    samples = history.samples(pool_window_series("gemini", pool, window))
                    self.assertEqual([sample.used for sample in samples], [window["used_percent"]])

    def test_agy_three_pools_ring_prefers_argon_then_claude_gpt_then_gemini(self):
        def payload(*groups):
            return {"status": "SUCCESS", "command": {"data": {"groups": list(groups)}}}
        gemini = {"name": "Gemini Models", "buckets": [{"id": "gemini-5h", "remaining_fraction": 0.9, "reset_time": "2026-09-23T06:00:00Z"},
                                                        {"id": "gemini-weekly", "remaining_fraction": 0.7}]}
        claude = {"name": "Claude and GPT Models", "buckets": [{"id": "claude-gpt-5h", "remaining_fraction": 0.4}]}
        argon = {"name": "Argon", "buckets": [{"id": "argon-5h", "remaining_fraction": 0.25, "reset_time": "2026-09-23T07:00:00Z"}]}
        parsed = parse_agy_usage_json(payload(gemini, claude, argon))
        self.assertEqual([pool["key"] for pool in parsed["pools"]], ["argon", "claude_gpt", "gemini"])
        self.assertEqual((parsed["pool"], parsed["remaining_percent"], parsed["window_minutes"]), ("Argon", 25.0, 300))
        self.assertEqual(parsed["pools"][2]["remaining_percent"], 70.0)          # binding weekly bucket
        self.assertEqual(parsed["pools"][2]["window_minutes"], 10080)
        parsed = parse_agy_usage_json(payload(gemini, claude))
        self.assertEqual((parsed["pool"], parsed["remaining_percent"]), ("Claude/GPT", 40.0))
        # Buckets for several families inside one group are split by their own ids.
        mixed = {"name": "Models", "buckets": [{"id": "gemini-5h", "remaining_fraction": 0.5}, {"id": "gpt-oss-5h", "remaining_fraction": 0.6}]}
        self.assertEqual([p["key"] for p in parse_agy_usage_json(payload(mixed))["pools"]], ["claude_gpt", "gemini"])
        with self.assertRaises(ValueError):
            parse_agy_usage_json(payload())

    def test_cached_snapshots_are_marked_stale(self):
        original = quota_sources.CACHE_PATH
        folder = tempfile.mkdtemp()                # never the real data folder
        temporary = Path(folder) / "state-test.json"
        quota_sources.CACHE_PATH = temporary
        try:
            quota_sources.save_cached_snapshots({"sample": self.sample(42)})
            loaded = quota_sources.load_cached_snapshots()["sample"]
            self.assertEqual(loaded.remaining_percent, 42)
            self.assertTrue(loaded.stale)
        finally:
            quota_sources.CACHE_PATH = original
            shutil.rmtree(folder, ignore_errors=True)
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
