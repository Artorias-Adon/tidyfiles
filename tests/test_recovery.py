# SPDX-License-Identifier: GPL-3.0-or-later
"""Recovery, tamper resistance and headless protocol on synthetic trees only."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tidyfiles import agent, archives, history, paths
from tidyfiles.organizer import Organizer, _publish
from tidyfiles.tasks import task_from_options, task_options


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.src, self.dst = self.root / "输入", self.root / "输出"
        self.src.mkdir()
        self.task = dict(version=1, sources=[str(self.src)], destination=str(self.dst), flat=True)
        self.queue = dict(version=1, operation="queue", tasks=[self.task])
        self.key = "01" * 16
        env = patch.dict(os.environ, HOME=str(self.root), APPDATA=str(self.root),
                         XDG_DATA_HOME=str(self.root), PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, task, *flags, code=0, script=None):
        cmd = [sys.executable, "-c", script] if script else [sys.executable, "-m", "tidyfiles"]
        cmd += ["run", "--config", "-", "--json", "--details", *flags]
        result = subprocess.run(cmd, cwd=self.root, input=json.dumps(task).encode(),
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, code, result)
        if code == 73:
            return
        self.assertEqual(result.stdout.count(b"\n"), 1, result)
        if "--progress" in flags:
            self.events = [json.loads(line) for line in result.stderr.splitlines()]
        else:
            self.assertFalse(result.stderr, result)
        return json.loads(result.stdout)

    def record(self, name, key=None):
        return dict(version=1, operation=name, run_id=key or self.key)

    def execute(self, task, code=0):
        plan = self.cli(task, code=code)
        return self.cli(task, "--execute", "--confirm", plan["plan_id"], code=code)

    def test_headless_queue_paging_and_duplicate_run_id(self):
        (self.root / "tkinter.py").write_text("raise RuntimeError('unexpected GUI')")
        (self.src / "a.txt").write_bytes(b"abc")
        self.task["conflict"] = "rename"
        self.queue["tasks"].append(dict(self.task, destination=str(self.root / "二")))
        preview = self.cli(self.queue, "--offset", "1", "--limit", "1")
        self.assertEqual([d["index"] for d in preview["details"]], [1])
        self.assertFalse(history.history_dir().exists())
        result = self.cli(self.queue, "--execute", "--run-id", self.key, "--progress")
        self.assertEqual([e["index"] for e in self.events if e["event"] == "transfer"], [0, 1])
        self.assertEqual(result["summary"]["written"], 2)
        self.assertEqual(result["summary"]["verified"], 2)
        self.assertEqual(result["details"][0]["sha256"], hashlib.sha256(b"abc").hexdigest())
        replay = self.cli(self.queue, "--execute", "--run-id", self.key, code=2)
        self.assertEqual(replay["error"]["code"], "run_exists")
        self.assertEqual(len(list(self.dst.iterdir())), 1)
        self.assertEqual(self.cli(self.record("history"))["summary"]["completed"], 2)
        self.assertEqual(self.cli(self.record("undo"))["summary"]["irreversible"], 2)

    def test_undo_rename_collision_changed_target_occupied_source_and_repeat(self):
        self.dst.mkdir()
        self.task.update(conflict="rename", rename={"prefix": "收_"}, delete_source=True)
        (self.dst / "收_a.txt").write_bytes(b"old")
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.src / name).write_bytes(b"new")
        result = self.execute(self.task)
        self.assertEqual(result["history"]["undoable"], 3)
        undo = self.record("undo", result["run_id"])
        ready = self.cli(undo)
        self.assertFalse(list(self.src.iterdir()))
        self.assertEqual(self.cli(undo, "--execute", code=2)["error"]["code"], "confirmation_required")
        target = self.dst / "收_b.txt"
        before = target.stat()
        target.write_bytes(b"bad")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        (self.src / "c.txt").write_bytes(b"occupied")
        self.assertEqual(self.cli(undo, "--execute", "--confirm", ready["plan_id"], code=2)["error"]["code"],
                         "stale_plan")
        result = self.execute(undo, 3)
        self.assertEqual(result["summary"]["restored"], 1)
        self.assertEqual({r["action"] for r in result["details"]}, {"restore", "changed", "occupied"})
        self.assertEqual((self.src / "a.txt").read_bytes(), b"new")
        self.assertFalse((self.dst / "收_a (1).txt").exists())
        self.assertEqual((self.dst / "收_a.txt").read_bytes(), b"old")
        self.assertEqual((self.src / "c.txt").read_bytes(), b"occupied")
        self.assertEqual(target.read_bytes(), b"bad")
        (self.dst / "收_a (1).txt").write_bytes(b"new")
        (self.src / "a.txt").unlink()
        self.assertEqual(self.execute(undo, 1)["summary"]["restored"], 0)
        self.assertTrue((self.dst / "收_a (1).txt").exists())

    def test_external_report_and_tampered_record_are_never_commands(self):
        path = self.src / "a.txt"
        path.write_bytes(b"new")
        (self.root / "report.json").write_text(json.dumps({"files": [{"target": str(path)}]}))
        bad = self.record("undo", "../report.json")
        self.cli(bad, "--execute", "--confirm", "abc", code=2)
        self.cli(self.queue, "--execute", "--run-id", self.key)
        log = history.recent()[0]
        log.write_bytes(log.read_bytes().replace(b"copied", b"moved"))
        self.assertEqual(self.cli(self.record("undo"), code=1)["error"]["code"], "invalid_record")
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual((self.dst / "a.txt").read_bytes(), b"new")
        self.cli(dict(self.task, destination=str(history.history_dir())), "--execute", code=1)

    def test_hard_exit_after_first_move_then_resume_without_deleting_or_renumbering(self):
        for name in ("a", "b", "c"):
            (self.src / (name + ".txt")).write_text(name)
        self.task.update(delete_source=True, conflict="rename", rename={"start": 1})
        preview = self.cli(self.queue)
        script = """
import os, sys
from tidyfiles import agent
from tidyfiles.organizer import Organizer
Organizer._notify = staticmethod(lambda *args: os._exit(73))
agent.main(sys.argv[1:])
"""
        self.cli(self.queue, "--execute", "--run-id", self.key, "--confirm", preview["plan_id"], script=script, code=73)
        old = self.cli(self.record("history"))
        self.assertEqual([r["status"] for r in old["details"]], ["moved", "pending", "pending"])
        (self.src / "a.txt").write_bytes(b"recreated")
        (self.src / "aa.txt").write_bytes(b"late")
        retry = self.record("retry")
        saved = self.cli(retry)
        self.assertEqual(saved["summary"]["will_delete"], 0)
        result = self.cli(retry, "--execute", "--confirm", saved["plan_id"])
        self.assertEqual(result["summary"]["written"], 2)
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["a_001.txt", "b_002.txt", "c_003.txt"])
        self.assertEqual(len(list(self.src.iterdir())), 4)
        self.cli(retry, "--execute", "--confirm", saved["plan_id"], code=2)
        self.assertEqual(self.execute(retry)["summary"]["written"], 0)
        self.assertEqual(self.cli(self.record("history"))["summary"]["completed"], 3)

    def test_partial_archive_retry_only_missing_outputs_preserves_package(self):
        package = self.src / "素材.zip"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("a.jpg", b"one")
            z.writestr("b.txt", b"two")
        self.task.update(flat=False, extract=True, archive_tool="builtin", conflict="rename", delete_source=True)
        self.dst.mkdir()
        (self.dst / "文档").write_bytes(b"blocked")
        self.queue["tasks"].append(dict(version=1, operation="archive_test", sources=[str(self.src)]))
        result = self.execute(self.queue, 3)
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual(result["history"]["retryable"], 1)
        (self.dst / "文档").unlink()
        retry = self.record("retry", result["run_id"])
        self.assertEqual(self.execute(retry)["summary"]["written"], 1)
        self.assertTrue(package.exists())
        self.assertEqual((self.dst / "文档/b.txt").read_bytes(), b"two")
        self.assertEqual(len(list((self.dst / "图片").iterdir())), 1)
        self.assertEqual(self.cli(retry)["summary"]["will_write"], 0)

    def test_crash_at_cleanup_boundary_requires_manual_review(self):
        source = self.src / "a.txt"
        source.write_bytes(b"original")
        self.task.update(delete_source=True)
        preview = self.cli(self.queue)
        script = """
import os, sys
from tidyfiles import agent, history
intent = history.Record.intent
def stop(self, *args):
    intent(self, *args)
    os._exit(73)
history.Record.intent = stop
agent.main(sys.argv[1:])
"""
        self.cli(self.queue, "--execute", "--run-id", self.key, "--confirm", preview["plan_id"], script=script, code=73)
        old = self.cli(self.record("history"))
        self.assertEqual(old["summary"]["unconfirmed"], 1)
        self.assertFalse(old["details"][0]["retryable"])
        self.assertEqual(self.execute(self.record("retry"))["summary"]["written"], 0)
        self.assertEqual(self.execute(self.record("undo"))["summary"]["restored"], 0)
        self.assertEqual(source.read_bytes(), b"original")
        self.assertEqual((self.dst / "a.txt").read_bytes(), b"original")

    def test_first_task_failure_does_not_block_second_and_no_plaintext_secret(self):
        (self.src / "a.txt").write_bytes(b"ok")
        missing = self.root / "缺失"
        self.queue["tasks"].insert(0, dict(self.task, sources=[str(missing)]))
        result = self.cli(self.queue, "--execute", "--run-id", self.key, code=3)
        self.assertEqual([r["status"] for r in result["results"]], ["failed", "ok"])
        missing.mkdir()
        (missing / "b.txt").write_bytes(b"2")
        self.assertEqual(self.execute(self.record("retry"))["summary"]["written"], 1)
        self.queue["tasks"][0]["password"] = "secret"
        self.cli(self.queue, "--execute", code=2)
        self.assertNotIn(b"secret", history.recent()[0].read_bytes())

    def test_corruption_after_publish_or_during_copy_keeps_source(self):
        path = self.src / "a.txt"
        path.write_bytes(b"new")
        engine = Organizer()
        plan = engine.build_plan(engine.scan(self.src), self.dst, categorized=False)
        self.dst.mkdir()
        target = self.dst / path.name
        target.write_bytes(b"old")

        def corrupt(src, dest):
            shutil.copyfile(src, dest)
            dest.write_bytes(b"bad")

        with patch("tidyfiles.organizer.shutil.copy2", side_effect=corrupt):
            result = engine.execute(plan, delete_source=True, conflict="overwrite", save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertEqual(target.read_bytes(), b"old")

        def damage(*args):
            _publish(*args)
            target.write_bytes(b"bad")

        with patch("tidyfiles.organizer._publish", side_effect=damage):
            result = engine.execute(plan, delete_source=True, conflict="overwrite", save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertEqual(path.read_bytes(), b"new")

    def test_pause_resume_cancel_and_strict_queue(self):
        for tasks in ([], [self.queue], [self.task, {"version": 1}], [self.task] * 101):
            self.cli(dict(self.queue, tasks=tasks), "--execute", code=2)
        self.assertFalse(self.dst.exists())
        control = self.root / "control"
        for command in ("resume", "cancel"):
            control.write_text("pause")
            entered = threading.Event()
            event = agent.Control(control, lambda phase: entered.set())
            result = []
            thread = threading.Thread(target=lambda: result.append(event.is_set()), daemon=True)
            thread.start()
            self.assertTrue(entered.wait(3))
            self.assertFalse(result)
            control.write_text(command)
            thread.join(3)
            self.assertEqual(result, [command == "cancel"])

    def test_live_agent_control_and_cancelled_source_protection(self):
        path = self.src / "test.txt"
        path.write_bytes(b"source")
        control = self.root / "control"
        for command, expected in [("cancel", 130), ("resume", 0)]:
            control.write_text("pause", encoding="ascii")
            with subprocess.Popen([sys.executable, "-m", "tidyfiles", "run", "--config", "-",
                                   "--execute", "--progress", "--control", str(control)],
                                  cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                timer = threading.Timer(15, proc.kill)
                timer.start()
                try:
                    proc.stdin.write(json.dumps(self.queue).encode())
                    proc.stdin.close()
                    self.assertEqual(json.loads(proc.stderr.readline())["event"], "paused")
                    self.assertFalse(self.dst.exists())
                    control.write_text(command, encoding="ascii")
                    self.assertEqual(proc.wait(timeout=10), expected)
                    self.assertEqual(json.load(proc.stdout)["status"], "cancelled" if expected else "ok")
                finally:
                    timer.cancel()
                    if proc.poll() is None:
                        proc.kill()
            self.assertEqual(path.read_bytes(), b"source")

    def test_options_round_trip_and_unsupported_password(self):
        task = dict(self.task, extract=True, archives=dict(depth=2, only=True, suffixes=["jpg"]),
                    filters=dict(extensions=["jpg"], modified_from="2025-01-01", min_bytes=2),
                    rename=dict(start=0, width=5, prefix="新"), subfolder="资料", cleanup_empty=True,
                    delete_source=True, conflict="rename", folders={"jpg": "照片"}, deduplicate="first")
        options = task_options(task)
        self.assertEqual(task_options(task_from_options(options)), options)
        with self.assertRaises(ValueError):
            task_options(dict(task, password="no"))

    def test_overwrite_and_deleted_archive_cannot_be_undone(self):
        (self.src / "a.txt").write_bytes(b"new")
        self.dst.mkdir()
        (self.dst / "a.txt").write_bytes(b"old")
        with zipfile.ZipFile(self.src / "资料.zip", "w") as z:
            z.writestr("b.txt", "inner")
        self.task.update(delete_source=True, conflict="overwrite", extract=True)
        result = self.execute(self.task)
        self.assertEqual(result["summary"]["deleted"], 2)
        self.assertEqual(result["history"]["undoable"], 0)
        undo = self.execute(self.record("undo", result["run_id"]))
        self.assertEqual(undo["summary"]["irreversible"], 2)
        self.assertEqual((self.dst / "a.txt").read_bytes(), b"new")
        self.assertEqual((self.dst / "b.txt").read_bytes(), b"inner")

    def test_same_length_archive_damage_before_and_after_publication(self):
        package = self.src / "素材.zip"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("a.jpg", b"one")
            z.writestr("b.txt", b"two")
        engine = Organizer()
        plan = engine.build_plan(engine.scan(self.src), self.dst, extract=True, categorized=False)
        self.dst.mkdir()
        target = self.dst / "a.jpg"
        target.write_bytes(b"old")

        def corrupt(source, stage, *args):
            archives.extract_archive(source, stage, *args)
            (stage / "a.jpg").write_bytes(b"bad")

        with patch("tidyfiles.organizer.extract_archive", side_effect=corrupt):
            result = engine.execute(plan, delete_source=True, conflict="overwrite", save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertTrue(package.exists())
        self.assertEqual(target.read_bytes(), b"old")

        def damage(partial, path, overwrite):
            _publish(partial, path, overwrite)
            if path.name == "b.txt":
                target.write_bytes(b"bad")

        with patch("tidyfiles.organizer._publish", side_effect=damage):
            result = engine.execute(plan, delete_source=True, conflict="overwrite", save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertTrue(package.exists())

    def test_macos_case_and_normalization_across_tasks(self):
        other = self.root / "另一个"
        other.mkdir()
        (self.src / "CAFÉ.txt").write_bytes(b"1")
        (other / "cafe\u0301.TXT").write_bytes(b"2")
        self.queue["tasks"].append(dict(self.task, sources=[str(other)], conflict="rename"))
        args = agent.arguments(["run", "--config", "-", "--details"])
        args.cli = False
        from types import SimpleNamespace
        with patch.object(paths, "sys", SimpleNamespace(platform="darwin")), \
             patch.object(paths, "_mac_directory", side_effect=lambda p: p):
            view = agent.dispatch(self.queue, args, None, agent.Control(), lambda *a, **kw: None)
            self.assertIn("(1)", view["details"][1]["target"])
            args.execute = True
            result = agent.dispatch(self.queue, args, None, agent.Control(), lambda *a, **kw: None)
            self.assertEqual(result["summary"]["written"], 2)
            self.assertEqual([row["target"] for row in result["details"]], [r["target"] for r in view["details"]])
            self.assertEqual({p.read_bytes() for p in self.dst.iterdir()}, {b"1", b"2"})
