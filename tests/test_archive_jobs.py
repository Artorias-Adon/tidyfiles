# SPDX-License-Identifier: GPL-3.0-or-later
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from tidyfiles import agent, archive_jobs, archives
from tidyfiles.gui_preview import build_preview, scan
from tidyfiles.organizer import Organizer
from tidyfiles.tasks import EXAMPLES, task_options


# Synthetic traditional-encryption ZIP produced via stdin. demo.txt contains b"hi".
ENCRYPTED = bytes.fromhex(
    "504b03041400010000002bb38c5dac2a93d80e000000020000000800000064656d6f2e747874f36ccb4d881c42c4"
    "f8e4ec8ba737504b01023f001400010000002bb38c5dac2a93d80e00000002000000080024000000000000002000"
    "00000000000064656d6f2e7478740a00200000000000010018004de3c89e448add01000000000000000000000000"
    "00000000504b050600000000010001005a000000340000000000"
)
PRIVATE = b"synthetic-test"


def zipped(**members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def packed(**members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    return buf.getvalue()


class ArchiveJobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.src = self.root / "输入"
        self.src.mkdir()
        self.out = self.src / "输出"
        self.source = self.src / "相册.zip"
        self.options = {"version": 1, "sources": [str(self.src)]}
        self.extract = {**self.options, "destination": str(self.out), "extract": True,
                        "archives": {"depth": 3, "only": True}, "conflict": "rename"}
        self.compress = {**self.options, "destination": str(self.out), "operation": "compress"}
        self.engine = Organizer()
        self.cancel = threading.Event()

    def cli(self, task, *args, private=None, code=0):
        config = self.root / "config.json"
        data = json.dumps(task, ensure_ascii=False).encode()
        if private is not None:
            config.write_bytes(data)
        command = [sys.executable, "-m", "tidyfiles", "run", "--config",
                   str(config) if private is not None else "-", "--json", "--details", *args]
        if private is not None:
            command.append("--password-stdin")
        env = dict(os.environ, HOME=str(self.root), APPDATA=str(self.root), XDG_DATA_HOME=str(self.root))
        child = subprocess.run(command, input=data if private is None else private, capture_output=True,
                               timeout=15, env=env)
        self.assertNotIn(PRIVATE, child.stdout + child.stderr)
        self.assertEqual(child.returncode, code, child.stdout.decode(errors="replace") + repr(child.stderr))
        return json.loads(child.stdout)

    def preview(self, task, password=None):
        options = task_options(task)
        inventory, destination = scan(self.engine, options, None, self.cancel, password)
        return build_preview(self.engine, options, inventory, destination, self.cancel, password=password)

    def nested(self):
        inner = zipped(**{"深/图.JPG": b"inside", "说明.pdf": b"pdf"})
        self.source.write_bytes(zipped(**{"相册.tar.gz": packed(**{"目录/内.zip": inner}),
                                         "图.JPG": b"outside", "__MACOSX/._图.JPG": b"junk"}))

    def test_mixed_three_levels_preview_conflicts_filters_and_protection(self):
        self.nested()
        self.extract.update(delete_source=True, types=["images"])
        self.extract["archives"].update(ignore_junk=True, suffixes=[".jpg"])
        preview = self.cli(self.extract)
        self.assertFalse(self.out.exists())
        self.assertEqual(preview["summary"]["will_delete"], 0)
        targets = [r["target"] for r in preview["details"] if r["kind"] == "file"]
        result = self.cli(self.extract, "--execute", "--confirm", preview["plan_id"])
        self.assertEqual([r["target"] for r in result["details"] if r["kind"] == "member"], targets)
        self.assertEqual([Path(p).read_bytes() for p in targets], [b"inside", b"outside"])
        self.assertEqual([Path(p).name for p in targets], ["图.JPG", "图 (1).JPG"])
        self.assertTrue(self.source.exists())

    def test_depth_limit_and_member_listing_pagination(self):
        self.nested()
        for depth, leaf in [(1, "相册.tar.gz"), (2, "相册.tar.gz/目录/内.zip"),
                            (3, "相册.tar.gz/目录/内.zip/深/图.JPG")]:
            task = {**self.options, "operation": "archive_list", "archives": {"depth": depth}}
            page = self.cli(task, "--offset", "1", "--limit", "1")
            self.assertTrue(page["truncated"])
            self.assertEqual(page["details"][0]["path"], leaf)
        self.assertEqual(list(self.src.iterdir()), [self.source])

    def test_exact_member_does_not_transfer_ordinary_or_other_archives(self):
        self.nested()
        (self.src / "loose.jpg").touch()
        (self.src / "copy.zip").write_bytes(self.source.read_bytes())
        self.extract["archives"] = {"depth": 3, "members": [
            {"source": str(self.source), "path": "相册.tar.gz/目录/内.zip/深/图.JPG"}]}
        result = self.cli(self.extract, "--execute")
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual((self.out / "图片/图.JPG").read_bytes(), b"inside")
        self.assertTrue(self.source.exists())

    def test_junk_container_is_not_opened_empty_archives_block_deletion(self):
        for name, data in [("__MACOSX/._inner.zip", b"junk"), ("空.zip", zipped())]:
            self.source.write_bytes(zipped(**{name: data, "use.txt": b"ok"}))
            self.extract["archives"]["ignore_junk"] = True
            view = self.preview(self.extract)
            self.assertIn(self.source, view.retained)
            result = self.engine.execute(view.plan, delete_source=True, save_report=False)
            self.assertEqual(result.extracted, 1, result.outcomes)
            self.assertTrue(self.source.exists())

    def test_complete_nested_delete_and_partial_skip(self):
        self.source.write_bytes(zipped(**{"nested.zip": zipped(**{"a.jpg": b"data"})}))
        self.extract.update(conflict="skip", flat=True)
        self.out.mkdir()
        target = self.out / "a.jpg"
        target.write_bytes(b"old")
        view = self.preview(self.extract)
        result = self.engine.execute(view.plan, conflict="skip", delete_source=True, save_report=False)
        self.assertEqual(result.skipped, 1)
        self.assertTrue(self.source.exists())
        self.assertEqual(target.read_bytes(), b"old")
        self.extract.update(conflict="rename", delete_source=True)
        preview = self.cli(self.extract)
        self.assertEqual(preview["summary"]["will_delete"], 1)
        result = self.cli(self.extract, "--execute", "--confirm", preview["plan_id"])
        self.assertEqual(result["summary"]["deleted"], 1)
        self.assertEqual((self.out / "a (1).jpg").read_bytes(), b"data")

    def test_nested_cancel_and_limits_leave_no_workspaces(self):
        self.nested()
        view = self.preview(self.extract)
        original = archives._write_file

        def interrupt(stream, target, size, event):
            if target.name == "内.zip":
                event.set()
            original(stream, target, size, event)

        with patch.object(archives, "_write_file", side_effect=interrupt):
            result = self.engine.execute(view.plan, delete_source=True, cancel_event=self.cancel, save_report=False)
            self.assertTrue(result.cancelled)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertTrue(self.source.exists())
        for limit, value in (("MAX_BYTES", 1), ("MAX_NESTED", 1), ("MAX_MEMBERS", 3)):
            with patch.object(archives, limit, value), patch("tempfile.tempdir", str(self.out)):
                action = archives.inspect_archive(self.source, "auto", depth=3)
                self.assertIn("限", action.error)
                self.assertEqual(list(self.out.iterdir()), [])

    def test_corrupt_nested_archive_or_unsafe_path_fails_whole_package(self):
        for data in [b"broken", zipped(**{"../bad.jpg": b"x"})]:
            self.source.write_bytes(zipped(**{"bad.zip": data, "good.txt": b"ok"}))
            view = self.preview(self.extract)
            self.assertIn("bad.zip", view.packages[0].note)
            self.assertEqual(view.writes, 0)
            result = self.engine.execute(view.plan, save_report=False, delete_source=True)
            self.assertEqual(result.failed, 1)
            self.assertTrue(self.source.exists())
            self.assertFalse(self.out.exists())

    def test_integrity_reads_payloads_and_identifies_missing_volumes(self):
        damaged = zipped(**{"a.txt": b"ORIGINAL"}).replace(b"ORIGINAL", b"MODIFIED")
        self.source.write_bytes(zipped(**{"nested.zip": damaged}))
        (self.src / "clean.tgz").write_bytes(packed(**{"ok.txt": b"good"}))
        task = {**self.options, "operation": "archive_test", "archives": {"depth": 2}}
        self.assertEqual(self.cli(task)["summary"]["errors"], 0)
        result = self.cli(task, "--execute", code=3)
        self.assertEqual(result["summary"]["verified"], 1)
        self.assertIn("CRC", result["issues"][0]["message"])
        self.assertEqual(result["issues"][0]["reason"], "damaged_archive")
        for name in ["set.7z.001", "set.z01", "set.part2.rar"]:
            (self.src / name).touch()
        result = self.cli(task, code=3)
        self.assertEqual(sum("缺卷" in i["message"] for i in result["issues"]), 3)
        self.assertEqual(len(list(self.src.iterdir())), 5)

    def test_private_input_missing_wrong_or_unavailable(self):
        self.source.write_bytes(ENCRYPTED)
        issue = self.cli(self.extract, code=1)["issues"][0]
        self.assertIn("已加密", issue["message"])
        self.assertEqual(issue["reason"], "password_required")
        self.assertIn("密码错误", self.cli(self.extract, private=b"bad", code=1)["issues"][0]["message"])
        for value in [b"", b"\xff", b"A"*4097]:
            self.assertEqual(self.cli(self.extract, private=value, code=2)["error"]["code"], "invalid_task")
        with patch.object(sys, "stdin", None):
            with self.assertRaisesRegex(ValueError, "stdin"):
                agent._password(task_options(self.extract), "organize")
        with self.assertRaises(ValueError):
            agent.arguments(["run", "--config", "-", "--password-stdin"])
        self.assertFalse(self.out.exists())

    def test_known_password_never_recorded_even_in_nested_plan_report_or_progress(self):
        self.source.write_bytes(zipped(**{"secret.zip": ENCRYPTED}))
        result = self.cli(self.extract, "--execute", "--progress", private=PRIVATE+b"\n")
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual((self.out / "文档/demo.txt").read_bytes(), b"hi")
        view = self.preview(self.extract, PRIVATE)
        self.assertNotIn(PRIVATE.decode(), repr(view))
        result = self.engine.execute(view.plan, password=PRIVATE, reports_directory=self.root)
        self.assertNotIn(PRIVATE, result.report_path.read_bytes())
        task = {**self.options, "operation": "archive_test", "archives": {"depth": 2}}
        verified = self.cli(task, "--execute", private=PRIVATE)
        self.assertEqual(verified["summary"]["verified"], 1)

    def test_queue_private_input_never_persisted_in_recovery_receipts(self):
        self.source.write_bytes(ENCRYPTED)
        queue = dict(version=1, operation="queue", tasks=[self.extract])
        with patch.dict(os.environ, HOME=str(self.root), APPDATA=str(self.root), XDG_DATA_HOME=str(self.root)):
            from tidyfiles.history import recent
            result = self.cli(queue, "--execute", "--progress", private=PRIVATE+b"\n")
            self.assertEqual(result["summary"]["written"], 1)
            self.assertNotIn(PRIVATE, recent()[0].read_bytes())

    def test_compress_per_folder_merge_conflict_and_retry_excludes_nested_output(self):
        for name in ("A", "B"):
            (self.src / name / "empty").mkdir(parents=True)
            (self.src / name / "说明.txt").write_bytes(name.encode())
            (self.src / name / ".DS_Store").touch()
        (self.src / "根目录.txt").touch()
        self.compress.update(archives={"ignore_junk": True})
        plan = self.cli(self.compress)
        self.assertEqual(plan["summary"]["will_write"], 2)
        self.assertFalse(self.out.exists())
        self.cli(self.compress, "--execute", "--confirm", plan["plan_id"])
        for name in ("A", "B"):
            with zipfile.ZipFile(self.out / (name+".zip")) as archive:
                self.assertCountEqual(archive.namelist(), ["empty/", "说明.txt"])
                self.assertEqual(archive.read("说明.txt"), name.encode())
        self.assertEqual(self.cli(self.compress, "--execute")["summary"]["will_skip"], 2)
        self.compress.update(compression={"mode": "merged", "name": "合集.zip"}, conflict="rename")
        self.cli(self.compress, "--execute")
        self.cli(self.compress, "--execute")
        with zipfile.ZipFile(self.out / "合集 (1).zip") as archive:
            self.assertTrue({"根目录.txt", "A/说明.txt", "B/说明.txt"} <= set(archive.namelist()))
            self.assertFalse(any("输出" in n for n in archive.namelist()))
            self.assertIsNone(archive.testzip())

    def test_compress_cancellation_source_change_and_target_race(self):
        item = self.src / "a.txt"
        item.write_bytes(b"source")
        batch = archive_jobs.prepare(self.engine, task_options(self.compress), "compress",
                                     self.cancel, mode="merged")
        original = zipfile._ZipWriteFile.write

        def interrupt(handle, chunk):
            self.cancel.set()
            return original(handle, chunk)

        with patch.object(zipfile._ZipWriteFile, "write", interrupt), self.assertRaises(archives.TransferCancelled):
            archive_jobs.compress(batch, self.cancel)
        self.assertEqual(list(self.out.iterdir()), [])
        self.cancel.clear()
        target = batch.jobs[0].target
        target.write_bytes(b"other")
        self.assertEqual(archive_jobs.compress(batch, self.cancel).jobs[0].status, "failed")
        self.assertEqual(target.read_bytes(), b"other")
        item.write_bytes(b"changed")
        self.assertIn("源文件", archive_jobs.compress(batch, self.cancel).jobs[0].error)
        self.assertEqual(list(self.out.iterdir()), [target])

    def test_same_named_source_roots_disambiguated(self):
        roots = [self.src / name / "材料" for name in ("incoming", "extra")]
        for i, folder in enumerate(roots):
            folder.mkdir(parents=True)
            (folder / "same.txt").write_bytes(bytes([i]))
        self.compress.update(sources=list(map(str, roots)), compression={"mode": "merged"}, conflict="rename")
        self.cli(self.compress, "--execute")
        with zipfile.ZipFile(self.out / "合并.zip") as z:
            self.assertEqual(z.read("材料/same.txt"), b"\0")
            self.assertEqual(z.read("材料 (1)/same.txt"), b"\1")
        self.compress["compression"]["mode"] = "per_source"
        self.assertEqual(self.cli(self.compress, "--execute")["summary"]["written"], 2)
        self.assertTrue((self.out / "材料 (1).zip").is_file())

    def test_invalid_tasks_and_examples(self):
        for task in EXAMPLES:
            task_options(task)
        for option in ({"depth": 0}, {"depth": 9}, {"depth": True}, {"password": "forbidden"},
                       {"suffixes": ["../jpg"]}, {"members": [{"source": "A.zip", "path": "../bad"}]}):
            with self.assertRaises(ValueError):
                task_options({**self.extract, "archives": option})
        for option in ({"delete_source": True}, {"conflict": "overwrite"}, {"recursive": False}):
            with self.assertRaises(ValueError):
                task_options({**self.compress, **option})
        with self.assertRaises(ValueError):
            archive_jobs.prepare(self.engine, task_options(self.compress), "compress", self.cancel,
                                 mode="merged", name="../danger.zip")

    def test_tool_detection_requires_real_bsdtar_and_supported_seven_zip(self):
        archives.find_7zip.cache_clear()
        archives.find_bsdtar.cache_clear()
        self.addCleanup(archives.find_bsdtar.cache_clear)
        self.addCleanup(archives.find_7zip.cache_clear)
        program = str(self.root / "7zz")
        Path(program).touch()

        def probe(command, **kwargs):
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            if command[1] == "i":
                return subprocess.CompletedProcess(command, 0, b" 7z 7z  yes\n Rar5 rar  yes\n")
            return subprocess.CompletedProcess(command, 0, b"bsdtar 3.7.1" if command[0] == "tar" else b"GNU tar")

        with patch("shutil.which", side_effect=lambda name: program if name == "7zz" else name), \
                patch("subprocess.run", side_effect=probe):
            self.assertEqual(archives.find_bsdtar(), "tar")
            self.assertEqual(archives.find_7zip(), (program, frozenset({"7z", "rar5"})))
            rar = self.source.with_suffix(".rar")
            rar.touch()
            self.assertIn("缺少", archives.plan_archive(rar, "auto").error)

    def test_cancel_blocked_external_converter(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                              stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as child:
            self.cancel.set()
            watcher = threading.Thread(target=archives._stop_on_cancel,
                                       args=(child, self.cancel, threading.Event()))
            watcher.start()
            try:
                watcher.join(timeout=2)
                self.assertFalse(watcher.is_alive())
                child.wait(timeout=2)
                self.assertNotEqual(child.returncode, 0)
            finally:
                if child.poll() is None:
                    child.kill()
