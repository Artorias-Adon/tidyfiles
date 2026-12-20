# SPDX-License-Identifier: GPL-3.0-or-later
"""Real UTF-8 subprocess protocol and synthetic multi-source workflows."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tidyfiles.archives import TransferCancelled
from tidyfiles.gui_preview import build_preview, scan
from tidyfiles.organizer import Organizer, OrganizerError
from tidyfiles.rules import Rules
from tidyfiles.tasks import task_options


class TaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.src = self.root / "中文 资料"
        self.out = self.src / "整理 结果"
        self.src.mkdir()
        self.task = {"version": 1, "sources": [str(self.src)], "destination": str(self.out)}

    def cli(self, *args, data=b"", code=0):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   APPDATA=str(self.root), XDG_DATA_HOME=str(self.root), PYTHONIOENCODING="ascii")
        command = [sys.executable, "-m", "tidyfiles", *args]
        response = subprocess.run(command, cwd=self.root, env=env, input=data,
                                  capture_output=True, timeout=30)
        self.assertEqual(response.returncode, code, response)
        self.assertEqual(response.stdout.count(b"\n"), 1, response)
        payload = json.loads(response.stdout.decode("utf-8"))
        self.assertEqual(payload["version"], 1)
        if "--progress" in args:
            events = [json.loads(line) for line in response.stderr.decode("utf-8").splitlines()]
            self.assertEqual(events[0]["event"], "scan")
        else:
            self.assertEqual(response.stderr, b"")
        return payload

    def invoke(self, *args, code=0):
        return self.cli("run", "--config", "-", "--json", *args,
                        data=json.dumps(self.task, ensure_ascii=False).encode(), code=code)

    def preview(self):
        engine = Organizer()
        options = task_options(self.task)
        cancel = threading.Event()
        inventory, path = scan(engine, options, None, cancel)
        return build_preview(engine, options, inventory, path, cancel)

    def test_discovery_and_example_work_without_tk(self):
        (self.root / "tkinter.py").write_text("raise RuntimeError('no GUI allowed')", encoding="ascii")
        info = self.cli("capabilities", "--json")
        self.assertIn("organize", info["operations"])
        self.assertTrue(info["backends"]["builtin"]["available"])
        self.assertIn("delete_source", info["schema"]["properties"])
        self.task = info["example"]
        payload = self.invoke("--preview", "--progress")
        self.assertEqual(payload["mode"], "preview")
        self.assertFalse((self.root / self.task["destination"]).exists())

    def test_typescript_ts_is_code_for_agent_filters_and_capabilities(self):
        (self.src / "示例.ts").write_text("export const answer: number = 42;\n", encoding="utf-8")
        info = self.cli("capabilities", "--json")
        self.assertIn("ts", info["types"]["code"]["extensions"])
        self.assertNotIn("ts", info["types"]["videos"]["extensions"])
        self.task["types"] = ["videos"]
        self.assertEqual(self.invoke("--preview")["summary"]["planned_sources"], 0)
        self.task["types"] = ["code"]
        preview = self.invoke("--preview", "--details")
        self.assertEqual(preview["summary"]["planned_sources"], 1)
        row = next(item for item in preview["details"] if item["kind"] == "file")
        self.assertEqual(row["category"], "code")
        self.assertEqual(Path(row["target"]).parent.name, "代码")
        self.assertEqual(Path(row["target"]).name, "示例.ts")
        self.task["folders"] = {"ts": "视频"}
        routed = self.invoke("--preview", "--details")
        routed = next(item for item in routed["details"] if item["kind"] == "file")
        self.assertEqual(routed["category"], "code")
        self.assertEqual(Path(routed["target"]).parent.name, "视频")
        self.assertFalse(self.out.exists())

    def test_file_stdin_preview_progress_bounded_details_retry_and_output_exclusion(self):
        for name in ("第一 张.png", "第二 张.png", "第三 张.png"):
            (self.src / name).write_bytes(b"image")
        config = self.src / "任务 文件.json"
        config.write_text(json.dumps(self.task, ensure_ascii=False), encoding="utf-8-sig")
        args = ("run", "--config", str(config), "--json")
        preview = self.cli(*args, "--details", "--limit", "2")
        self.assertEqual(preview["summary"]["scanned"], 3)
        self.assertTrue(preview["truncated"])
        self.assertEqual(len(preview["details"]), 2)
        self.assertIn("中文 资料", preview["details"][0]["source"])
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "TidyFiles").exists())
        result = self.cli(*args, "--execute", "--progress")
        self.assertEqual(result["summary"]["written"], 3)
        self.assertNotIn("details", result)
        self.assertEqual(self.cli(*args, "--execute")["summary"]["skipped_sources"], 3)
        self.assertTrue(config.exists())
        self.assertEqual(len(list(self.src.glob("*.png"))), 3)
        self.assertEqual(len(list(self.out.rglob("*.png"))), 3)
        self.assertFalse((self.root / "TidyFiles").exists())

    def test_invalid_inputs_are_one_json_failure_and_never_write(self):
        for raw in (b"{", b"\xff", b'{"version":1,"version":1}', b'{"bad":NaN}'):
            payload = self.cli("run", "--config", "-", "--execute", data=raw, code=2)
            self.assertEqual(payload["error"]["code"], "invalid_config")
        for flags in (("--exe",), ("--preview", "--execute"), ("--config", "-"), ("--unknown",)):
            self.assertEqual(self.invoke(*flags, code=2)["error"]["code"], "invalid_arguments")
        (self.src / "a.png").touch()
        self.task["delete_source"] = "false"
        self.assertEqual(self.invoke("--execute", code=2)["error"]["code"], "invalid_task")
        self.assertFalse(self.out.exists())

    def test_strict_types_fields_ranges_and_path_components(self):
        for changes in (
            {"version": True}, {"version": 1.0}, {"sources": []}, {"sources": [" "]},
            {"operation": "move"}, {"types": ["missing"]}, {"conflict": "replace"},
            {"recursive": 1}, {"extra": False}, {"deduplicate": "similar"},
            {"archive_tool": "auto"}, {"archive_tool": "wrong", "extract": True},
            {"rename": {"start": -1}}, {"rename": {"width": 1}}, {"rename": {"prefix": "../"}},
            {"rename": {"regex": True, "find": "["}}, {"rename": {"replace": "x"}},
            {"rename": {"regex": True, "find": "x", "replace": r"\1"}},
            {"filters": {"min_bytes": False}}, {"filters": {"max_bytes": 1, "min_bytes": 2}},
            {"filters": {"modified_from": "2024-02-30"}}, {"filters": {"keywords": [""]}},
            {"filters": {"extensions": "png"}}, {"filters": {"min_size": 2}},
            {"folders": {"png": "x/../y"}}, {"folders": {"x": "/tmp"}},
            {"folders": {"X": "a", ".x": "b"}}, {"subfolder": "D:/temp"},
            {"subfolder": "a/CON.txt"}, {"subfolder": "dir./x"},
            {"cleanup_empty": True, "recursive": False},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                task_options(self.task | changes)

    def test_multi_source_overlap_filters_hash_rename_routing_and_exact_moves(self):
        nested = self.src / "深处"
        second = self.root / "另 一个"
        nested.mkdir()
        second.mkdir()
        day = datetime(2025, 5, 10, 12).timestamp()
        for idx, (folder, name, content) in enumerate([
            (self.src, "IMG_001.JPG", b"abc"), (nested, "img_002.jpg", b"abc"),
            (second, "IMG_001.JPG", b"abd"), (nested, "img_other.jpg", b"long"),
            (self.src, "other.jpg", b"abc"), (second, "img_000.png", b"abc"),
            (nested, "img_003.jpg", b"abc"),
        ]):
            path = folder / name
            path.write_bytes(content)
            os.utime(path, (day, day + (86400 if idx == 6 else idx)))
        self.task.update(
            sources=[str(self.src), str(second), str(nested), str(self.src)], delete_source=True,
            filters=dict(extensions=[".jpg"], keywords=["IMG"], min_bytes=3, max_bytes=3,
                         modified_from="2025-05-10", modified_to="2025-05-10"),
            deduplicate="newest", subfolder="成片", folders={"JPG": "自定/图片"},
            rename=dict(prefix="新", find=r"(?i)img_(\d+)", replace=r"图\1", regex=True,
                        suffix="_好", start=3, width=2))
        view = self.invoke("--preview", "--details")
        self.assertEqual(view["summary"]["scanned"], 7)
        self.assertEqual(view["summary"]["duplicates"], 1)
        self.assertEqual(view["summary"]["will_delete"], 2)
        self.assertEqual(view["details"][0]["kept"], str(nested / "img_002.jpg"))
        self.assertFalse(self.out.exists())
        self.assertEqual(self.invoke("--execute", code=2)["error"]["code"], "confirmation_required")
        result = self.invoke("--execute", "--confirm", view["plan_id"], "--details")
        self.assertEqual(result["summary"]["deleted"], 2)
        folder = self.out / "成片/自定/图片"
        self.assertEqual((folder / "新图002_好_03.jpg").read_bytes(), b"abc")
        self.assertEqual((folder / "新图001_好_04.JPG").read_bytes(), b"abd")
        self.assertTrue((self.src / "IMG_001.JPG").exists())
        self.assertEqual(self.invoke("--execute", "--confirm", view["plan_id"], code=2)["error"]["code"],
                         "stale_plan")
        self.assertTrue((self.src / "IMG_001.JPG").exists())

    def test_overwrite_refuses_stale_confirmation_and_new_targets(self):
        path = self.src / "原件.txt"
        path.write_bytes(b"new")
        self.out.mkdir()
        target = self.out / "交付.txt"
        self.task.update(flat=True, conflict="overwrite", delete_source=True,
                         rename={"find": "原件", "replace": "交付"})
        before = self.preview()
        target.write_bytes(b"old")
        result = Organizer().execute(before.plan, conflict="overwrite", delete_source=True, save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertEqual(target.read_bytes(), b"old")
        view = self.invoke("--details")
        self.assertEqual(view["details"][0]["action"], "overwrite")
        target.write_bytes(b"changed")
        self.invoke("--execute", "--confirm", view["plan_id"], code=2)
        self.assertEqual(target.read_bytes(), b"changed")
        self.assertTrue(path.exists())
        token = self.invoke()["plan_id"]
        self.invoke("--execute", "--confirm", token)
        self.assertFalse(path.exists())
        self.assertEqual(target.read_bytes(), b"new")

    def test_overwrite_changed_during_transfer_and_skipped_earlier_are_protected(self):
        source = self.src / "文件.txt"
        source.write_bytes(b"new")
        self.out.mkdir()
        target = self.out / source.name
        target.write_bytes(b"before")
        self.task.update(flat=True, delete_source=True, conflict="overwrite")
        plan = self.preview().plan
        copy = shutil.copy2

        def concurrent_update(src, partial):
            copy(src, partial)
            target.write_bytes(b"concurrent")

        with patch("tidyfiles.organizer.shutil.copy2", side_effect=concurrent_update):
            result = Organizer().execute(plan, delete_source=True, conflict="overwrite", save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertEqual(target.read_bytes(), b"concurrent")
        self.task.update(conflict="skip")
        view = self.preview()
        self.assertEqual(view.writes, 0)
        target.unlink()
        result = Organizer().execute(view.plan, delete_source=True, conflict="skip", save_report=False)
        self.assertEqual(result.moved, 0)
        self.assertTrue(source.exists())

    def test_custom_folder_file_conflicts_reserved_before_first_publication(self):
        (self.src / "a.txt").touch()
        (self.src / "z.png").touch()
        self.task.update(flat=True, folders={"png": "a.txt/images"}, conflict="rename")
        view = self.preview()
        self.assertEqual(view.files[0].target, self.out / "a (1).txt")
        result = Organizer().execute(view.plan, save_report=False)
        self.assertEqual(result.copied, 2)
        self.assertEqual([item.target for item in result.outcomes], [row.target for row in view.files])

    def test_interrupt_during_scan_has_json_cancellation_exit_and_no_writes(self):
        # Raise SIGINT inside the child, avoiding signals to a shared Windows console.
        code = """
import signal
from tidyfiles import agent
original = agent.scan
def interrupt(*args):
    signal.raise_signal(signal.SIGINT)
    return original(*args)
agent.scan = interrupt
raise SystemExit(agent.main(['run', '--config', '-', '--execute']))
"""
        result = subprocess.run([sys.executable, "-c", code], input=json.dumps(self.task).encode(),
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 130, result)
        self.assertEqual(json.loads(result.stdout)["status"], "cancelled")
        self.assertFalse(self.out.exists())

    def test_cross_package_flat_selection_error_partial_and_source_protection(self):
        for name in ("全部", "部分"):
            with zipfile.ZipFile(self.src / f"{name}.zip", "w") as archive:
                archive.writestr("图/封面.jpg", name)
                if name == "部分":
                    archive.writestr("文档.txt", "未选择")
        (self.src / "坏.zip").write_bytes(b"broken")
        self.task.update(flat=True, extract=True, archive_tool="builtin", types=["images"],
                         conflict="rename", delete_source=True, rename={"prefix": "已选_"})
        view = self.invoke("--details", code=3)
        self.assertEqual(view["summary"]["will_delete"], 1)
        self.assertEqual(view["issues"][0]["code"], "archive_error")
        self.assertFalse(self.out.exists())
        result = self.invoke("--execute", "--confirm", view["plan_id"], "--details", code=3)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["written"], 2)
        self.assertEqual(result["summary"]["failed_sources"], 1)
        self.assertEqual(result["summary"]["deleted"], 1)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"已选_封面.jpg", "已选_封面 (1).jpg"})
        self.assertTrue((self.src / "部分.zip").exists())
        self.assertTrue((self.src / "坏.zip").exists())
        self.assertFalse((self.src / "全部.zip").exists())
        (self.src / "部分.zip").unlink()
        self.assertEqual(self.invoke("--execute", "--confirm", self.invoke(code=1)["plan_id"],
                                     code=1)["status"], "failed")

    def test_cleanup_protects_roots_output_filtered_files_and_late_additions(self):
        root2 = self.src / "独立来源"
        empty = self.src / "原有空目录"
        for path in (self.out / "保留", root2 / "搬走", empty / "空", self.src / "未选"):
            path.mkdir(parents=True)
        (root2 / "搬走/文档.txt").write_bytes(b"abc")
        (self.src / "未选/图.jpg").write_bytes(b"img")
        self.task.update(sources=[str(self.src), str(root2)], cleanup_empty=True, delete_source=True,
                         types=["documents"], flat=True)
        view = self.invoke("--details")
        self.assertEqual(view["summary"]["cleanup_candidates"], 3)
        self.assertTrue(empty.exists())
        result = self.invoke("--execute", "--confirm", view["plan_id"])
        self.assertEqual(result["summary"]["removed_dirs"], 3)
        self.assertTrue(root2.is_dir())
        self.assertTrue((self.out / "保留").is_dir())
        self.assertTrue((self.src / "未选/图.jpg").exists())
        self.assertFalse(empty.exists())
        empty.mkdir()
        view = self.preview()
        (empty / "新的.txt").touch()
        result = Organizer().execute(view.plan, save_report=False)
        self.assertEqual(len(result.cleanup_issues), 1)
        self.assertTrue((empty / "新的.txt").exists())

    def test_hash_is_optional_size_gated_cancellable_and_uses_stable_ties(self):
        for index, name in enumerate(("甲.jpg", "乙.jpg", "丙.jpg")):
            path = self.src / name
            path.write_bytes(b"same" if index != 2 else b"longer")
            os.utime(path, (1000000000, 1000000000+index))
        with patch("tidyfiles.rules._digest", side_effect=TransferCancelled) as digest:
            self.preview()
            digest.assert_not_called()
            self.task["deduplicate"] = "first"
            with self.assertRaises(TransferCancelled):
                self.preview()
        self.task["deduplicate"] = "oldest"
        view = self.preview()
        self.assertEqual(view.plan.duplicates, {self.src / "乙.jpg": self.src / "甲.jpg"})
        self.assertEqual(len(view.duplicates), 2)
        self.assertFalse(self.out.exists())

    def test_no_output_as_source_or_ancestor_and_no_cleanup_on_cancel(self):
        self.task.update(sources=[str(self.src), str(self.out / "nested")])
        with self.assertRaises(OrganizerError):
            self.preview()
        empty = self.src / "空"
        empty.mkdir()
        self.task.update(sources=[str(self.src)], cleanup_empty=True)
        view = self.preview()
        event = threading.Event()
        event.set()
        result = Organizer().execute(view.plan, cancel_event=event, save_report=False)
        self.assertTrue(result.cancelled)
        self.assertTrue(empty.exists())
        self.assertFalse(self.out.exists())

    def test_compound_suffix_and_unsafe_name_after_replacement(self):
        name = Rules.parse({"rename": {"suffix": "-备份"}}).rename.apply("foo.tar.gz", 0)
        self.assertEqual(name, "foo-备份.tar.gz")
        (self.src / "x.txt").touch()
        self.task.update(rename={"find": "x", "replace": "CON"})
        with self.assertRaises(ValueError):
            self.preview()
