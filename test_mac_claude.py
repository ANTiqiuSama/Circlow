"""Exercise the same PTY isolation as the packaged Mac engine, without a login."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

import cli_quota
import cli_usage
import process_jail


@unittest.skipIf(os.name == "nt", "POSIX PTY")
class ClaudePtyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"LOCALAPPDATA": temp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SKIP_PROMPT_HISTORY", None)

    def test_ready_once_even_if_the_page_never_loads(self):
        import pexpect
        clock = [0.0]
        sent = []
        with patch("pexpect.spawn") as spawn, patch("cli_usage.os.killpg") as kill_group, \
                patch("cli_usage.os.getpgid", return_value=222), patch("cli_usage.os.getsid", return_value=222), \
                patch("cli_usage._child_processes", return_value=[]), \
                patch("cli_usage.time.monotonic", side_effect=lambda: clock[0]), \
                patch("cli_usage.time.sleep"):
            child = spawn.return_value
            child.pid = 333    # this process does not own its session
            def read(*args, **kwargs):
                clock[0] += 0.1
                if 9 <= clock[0] < 9.1:
                    return "? for shortcuts"
                raise pexpect.TIMEOUT("loading")
            child.read_nonblocking.side_effect = read
            child.send.side_effect = lambda text: sent.append((text, clock[0]))
            with self.assertRaises(TimeoutError):
                cli_usage.run_temporary_usage("claude", [], timeout=21, probe=cli_usage.CLAUDE_PROBE)
            self.assertEqual([s for s, _ in sent], ["/usage", "\r"])
            self.assertGreater(sent[0][1], 9)
            child.close.assert_called_once_with(force=True)
            kill_group.assert_not_called()
            self.assertEqual(spawn.call_args.kwargs["env"]["CLAUDE_CODE_SKIP_PROMPT_HISTORY"], "1")
            self.assertNotIn("CLAUDE_CODE_SKIP_PROMPT_HISTORY", os.environ)

    def test_worker_and_auth_only_get_a_private_environment(self):
        def start(cmd, **kwargs):
            self.assertEqual(kwargs["env"]["CLAUDE_CODE_SKIP_PROMPT_HISTORY"], "1")
            Path(cmd[-2]).write_text(json.dumps({"quota": {}}))
            return subprocess.Popen([sys.executable, "-X", "utf8", "-c", "pass"])
        with patch.object(process_jail, "run", return_value=subprocess.CompletedProcess([], 0, "{}")) as auth, \
                patch.object(process_jail, "popen", side_effect=start):
            cli_quota.read_usage("claude")
            self.assertEqual(auth.call_args.kwargs["env"]["CLAUDE_CODE_SKIP_PROMPT_HISTORY"], "1")
            self.assertNotIn("CLAUDE_CODE_SKIP_PROMPT_HISTORY", os.environ)

    def test_timeout_reaps_a_real_pty_and_its_helper(self):
        marker = self.root / "pids"
        code = """
import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "import time; time.sleep(30)"])
Path(sys.argv[1]).write_text(f"{os.getpid()} {child.pid}")
time.sleep(30)
"""
        with self.assertRaises(TimeoutError):
            cli_usage.run_temporary_usage(sys.executable, ["-X", "utf8", "-c", code, str(marker)],
                                          timeout=1.0, probe=cli_usage.CLAUDE_PROBE)
        for pid in map(int, marker.read_text().split()):
            if psutil.pid_exists(pid):
                psutil.Process(pid).wait(timeout=3)

    def test_outer_timeout_reaps_an_independent_session(self):
        marker = self.root / "child"
        code = """
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "import time; time.sleep(30)"], start_new_session=True)
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(30)
"""
        worker = process_jail.popen([sys.executable, "-X", "utf8", "-c", code, str(marker)])
        try:
            for _ in range(100):
                if marker.exists():
                    break
                time.sleep(0.02)
            child = psutil.Process(int(marker.read_text()))
        finally:
            cli_quota.stop_worker(worker)
        child.wait(timeout=3)
