# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the public commands from a different cwd, without desktop or tool access."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tidyfiles import __main__


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.src = self.root / "输入 文件"
        self.src.mkdir()
        self.out = self.root / "整理 结果"
        self.task = {"version": 1, "sources": [self.src.name], "destination": self.out.name, "flat": True}
        self.env = dict(os.environ, PATH="", ProgramFiles=str(self.root), PYTHONIOENCODING="ascii",
                        PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                        APPDATA=str(self.root), XDG_DATA_HOME=str(self.root))
        for name in ("DISPLAY", "WAYLAND_DISPLAY"):
            self.env.pop(name, None)
        self.command = [sys.executable, "-m", "tidyfiles"]

    def invoke(self, *args, data=b"", code=0, env=None, stdin=None):
        result = subprocess.run(
            [*self.command, *args], env=env or self.env, cwd=self.root,
            input=data if stdin is None else None, stdin=stdin, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, code, result)
        self.assertNotIn(b"Traceback", result.stderr)
        return result

    def request(self, *flags, code=0):
        response = self.invoke("run", "--config", "-", "--json", *flags, code=code,
                               data=json.dumps(self.task, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(response.stderr, b"")
        self.assertEqual(response.stdout.count(b"\n"), 1)
        return json.loads(response.stdout.decode("utf-8"))

    def test_no_gui_hints_and_unavailable_tk(self):
        (self.root / "tkinter.py").write_text(
            "raise ModuleNotFoundError('missing Tk', name='tkinter')", encoding="ascii")
        for env in (self.env, dict(self.env, DISPLAY=":42")):
            response = self.invoke(code=1, env=env)
            self.assertFalse(response.stdout)
            message = response.stderr.decode("utf-8")
            self.assertIn("capabilities --json", message)
            self.assertIn("run --config -", message)

    def test_graphical_session_still_dispatches_to_desktop(self):
        with patch.dict(os.environ, DISPLAY=":42"), patch.object(sys, "argv", ["tidyfiles"]), \
                patch.dict(sys.modules, {"tidyfiles.gui": unittest.mock.Mock()}):
            gui = sys.modules["tidyfiles.gui"]
            gui.main.return_value = 0
            self.assertEqual(__main__.main(), 0)
            gui.main.assert_called_once_with()

    def test_typescript_ts_rule_matches_cli_type_listing_and_capabilities(self):
        response = self.invoke("--list-types")
        listed = {}
        for line in response.stdout.decode("utf-8").splitlines():
            parts = line.split()
            if parts and parts[0] in {"videos", "code"}:
                listed[parts[0]] = {part.rstrip(",") for part in parts[2:]}
        self.assertIn("ts", listed["code"])
        self.assertNotIn("ts", listed["videos"])
        self.assertTrue({"m2ts", "mts"} <= listed["videos"])
        info = json.loads(self.invoke("capabilities", "--json").stdout.decode("utf-8"))
        self.assertEqual(set(info["types"]["code"]["extensions"]), listed["code"])
        self.assertEqual(set(info["types"]["videos"]["extensions"]), listed["videos"])
        self.assertIn("TypeScript", info["classification"])
        self.assertIn(".ts", info["classification"])

    def test_no_optional_imports_relative_paths_retry_and_confirmation(self):
        for module in ("tkinter", "PIL", "cv2", "ffmpeg"):
            (self.root / f"{module}.py").write_text("raise AssertionError('optional import')", encoding="ascii")
        info = json.loads(self.invoke("capabilities", "--json").stdout.decode("utf-8"))
        self.assertIn("organize", info["operations"])
        self.assertEqual(info["exit_codes"]["cancelled"], 130)
        self.assertFalse(info["backends"]["bsdtar"]["available"])
        self.invoke("--list-types")
        source = self.src / "你好.txt"
        source.write_text("原件", encoding="utf-8")
        config = self.root / "配置" / "任务.json"
        config.parent.mkdir()
        config.write_text(json.dumps(self.task, ensure_ascii=False), encoding="utf-8-sig")
        plan = self.request()
        saved = self.invoke("run", "--preview", "--config", str(config.relative_to(self.root)))
        self.assertEqual(json.loads(saved.stdout)["plan_id"], plan["plan_id"])
        self.assertEqual(plan["mode"], "preview")
        self.assertFalse(self.out.exists())
        result = self.request("--execute", "--confirm", plan["plan_id"])
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual(self.request("--execute")["summary"]["skipped_sources"], 1)
        self.task["delete_source"] = True
        self.assertEqual(self.request("--execute", code=2)["error"]["code"], "confirmation_required")
        skipped = self.request()
        self.assertEqual(skipped["summary"]["will_delete"], 0)
        self.request("--execute", "--confirm", skipped["plan_id"])
        self.assertEqual((self.out / source.name).read_bytes(), source.read_bytes())
        self.assertFalse((self.root / "TidyFiles").exists())

    def test_missing_extractor_fails_fast_and_partial_execution_retains_archive(self):
        archive = self.src / "不可读.7z"
        archive.write_bytes(b"synthetic")
        self.task.update(extract=True, delete_source=True)
        plan = self.request(code=1)
        self.assertEqual(plan["issues"][0]["code"], "archive_error")
        self.assertEqual(plan["summary"]["will_delete"], 0)
        self.assertFalse(self.out.exists())
        self.request("--execute", "--confirm", plan["plan_id"], code=1)
        self.assertFalse(self.out.exists())
        source = self.src / "可读.txt"
        source.write_bytes(b"test")
        preview = self.request(code=3)
        self.assertEqual(self.request("--execute", "--confirm", plan["plan_id"], code=2)["error"]["code"],
                         "stale_plan")
        self.assertTrue(source.exists())
        result = self.request("--execute", "--confirm", preview["plan_id"], code=3)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual(archive.read_bytes(), b"synthetic")
        self.assertEqual((self.out / source.name).read_bytes(), b"test")

    def test_long_archive_names_have_a_byte_budget_and_reliable_counts(self):
        with zipfile.ZipFile(self.src / "长路径.zip", "w") as archive:
            for i in range(500):
                archive.writestr("目录 文件/" * 30 + f"{i}.txt", b"sample")
        self.task["extract"] = True
        summary = self.request()
        self.assertNotIn("details", summary)
        preview = self.request("--details", "--limit", "1000")
        self.assertEqual(summary["plan_id"], preview["plan_id"])
        self.assertEqual(preview["summary"]["will_write"], 500)
        self.assertTrue(preview["truncated"])
        self.assertGreater(len(preview["details"]), 0)
        data = json.dumps(preview["details"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertLessEqual(len(data), 256 * 1024)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "POSIX terminal and named pipe")
    def test_no_prompt_on_terminal_or_fifo_config(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.mkfifo(self.root / "fifo")
        for path in ("-", "fifo"):
            result = self.invoke("run", "--config", path, "--execute", stdin=slave, code=2)
            self.assertEqual(json.loads(result.stdout)["error"]["code"], "invalid_config")
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Unix signals")
    def test_sigint_interrupts_incomplete_stdin_even_when_writer_stays_open(self):
        import select

        # Synchronize with the actual read without timing sleeps or signalling the parent group.
        child = """
import sys
from types import SimpleNamespace
from tidyfiles.__main__ import main
def read():
    print('reading', file=sys.stderr, flush=True)
    return sys.__stdin__.buffer.read()
sys.stdin = SimpleNamespace(isatty=lambda: False, buffer=SimpleNamespace(read=read))
raise SystemExit(main())
"""
        with subprocess.Popen(
            [sys.executable, "-c", child, "run", "--config", "-", "--execute"], cwd=self.root,
            env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as proc:
            try:
                self.assertTrue(select.select([proc.stderr], [], [], 10)[0])
                self.assertEqual(proc.stderr.readline(), b"reading\n")
                proc.send_signal(signal.SIGINT)
                self.assertEqual(proc.wait(timeout=5), 130)
                self.assertEqual(json.load(proc.stdout)["status"], "cancelled")
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "case-sensitive Linux filesystem")
    def test_case_sensitive_names_links_and_non_regular_files(self):
        (self.src / "A.txt").write_bytes(b"upper")
        (self.src / "a.txt").write_bytes(b"lower")
        outside = self.root / "outside"
        outside.mkdir()
        other = outside / "outside.txt"
        other.write_bytes(b"untouched")
        (self.src / "link").symlink_to(outside, target_is_directory=True)
        (self.src / "file.txt").symlink_to(other)
        os.mkfifo(self.src / "pipe")
        preview = self.request("--details", code=3)
        self.assertEqual(preview["summary"]["will_write"], 2)
        self.assertEqual(preview["summary"]["errors"], 2)
        result = self.request("--execute", "--confirm", preview["plan_id"], code=3)
        self.assertEqual(result["summary"]["written"], 2)
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()},
                         {"A.txt": b"upper", "a.txt": b"lower"})
        self.assertEqual(other.read_bytes(), b"untouched")
        (self.out / "sub").symlink_to(outside, target_is_directory=True)
        self.task.update(subfolder="sub")
        self.assertEqual(self.request(code=1)["summary"]["will_write"], 0)
        self.assertEqual(self.request("--execute", code=1)["summary"]["written"], 0)
        self.assertEqual(list(outside.iterdir()), [other])

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0, "unprivileged Linux user")
    def test_permission_error_keeps_source(self):
        source = self.src / "私有.txt"
        source.write_bytes(b"original")
        source.chmod(0)
        self.addCleanup(source.chmod, 0o600)
        self.task["delete_source"] = True
        preview = self.request()
        result = self.request("--execute", "--confirm", preview["plan_id"], code=1)
        self.assertEqual(result["issues"][0]["code"], "transfer_failed")
        self.assertEqual(result["summary"]["deleted"], 0)
        self.assertTrue(source.exists())
        self.assertFalse((self.out / source.name).exists())
