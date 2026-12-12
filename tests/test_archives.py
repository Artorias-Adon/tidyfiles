# SPDX-License-Identifier: GPL-3.0-or-later
import contextlib
import errno
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from tidyfiles import archives, cli
from tidyfiles.organizer import ConflictPolicy, Organizer


# Small, self-created archives, each holding demo.txt with the bytes b"hello".
SAMPLES = {
    "rar": bytes.fromhex(
        "526172211a0700cf907300000d00000000000000d5347400802800050000000500000002"
        "86a6103600000000143008002000000064656d6f2e74787468656c6c6f04b07b00000700"
    ),
    "7z": bytes.fromhex(
        "377abcaf271c0003124070990f00000000000000680000000000000087dcb47a00341949"
        "ee8e6821ffffffb9e000000104060001090f00070b01000123030101055d000080000c"
        "0500080a0186a6103600000501111300640065006d006f002e00740078007400000014"
        "0a0100005ed195b488dd01120a010000803ed5deb19d01130a010000803ed5deb19d0115"
        "0601002080b4810000"
    ),
    "rar5": bytes.fromhex(
        "526172211a070100c51a3332030100007fb6311d1502020504052086a6103600000864"
        "656d6f2e74787468656c6c6f19b23a3503050000"
    ),
}


class ArchiveTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        data = patch("tidyfiles.paths.data_dir", return_value=self.base / "data")
        data.start()
        self.addCleanup(data.stop)
        self.src = self.base / "in"
        self.src.mkdir()
        self.out = self.src / "out"
        self.engine = Organizer()

    def zip(self, name="demo.zip", member="sub/说明.txt"):
        target = self.src / name
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr(member, b"example")
        return target

    def tar(self, name, mode, extra=None):
        with tarfile.open(self.src / name, mode) as archive:
            info = tarfile.TarInfo("nested/example.txt")
            info.size = 3
            archive.addfile(info, io.BytesIO(b"tar"))
            if extra:
                archive.addfile(extra)
        return self.src / name

    def plan(self, extract=True, tool="auto"):
        scan = self.engine.scan(self.src, exclude=[self.out])
        return self.engine.build_plan(scan, self.out, categorized=False,
                                      extract=extract, archive_tool=tool)

    def execute(self, **kwargs):
        return self.engine.execute(self.plan(), save_report=False, **kwargs)

    def test_batch_all_builtin_formats_keep_sources_and_skip_nested_output(self):
        self.zip()
        for name, mode in [("plain.tar", "w"), ("gz.tar.gz", "w:gz"),
                           ("bz.tar.bz2", "w:bz2"), ("xz.txz", "w:xz")]:
            self.tar(name, mode)
        plan = self.plan()
        self.assertFalse(self.out.exists())
        result = self.engine.execute(plan, save_report=False)
        self.assertEqual(result.extracted, 5, result.outcomes)
        self.assertEqual((self.out / "说明.txt").read_bytes(), b"example")
        for number in range(4):
            name = "example.txt" if not number else f"example ({number}).txt"
            self.assertEqual((self.out / name).read_bytes(), b"tar")
        self.assertEqual(len(self.plan().files), 5)
        self.assertTrue(all(item.source.exists() for item in result.outcomes))

    def test_cli_dry_run_legacy_move_and_explicit_delete(self):
        source = self.zip()
        args = ["-s", str(self.src), "-d", str(self.out), "--flat"]
        with patch("tidyfiles.organizer.reports_dir", return_value=self.base / "reports"), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(args + ["--extract", "--delete-source", "--dry-run"]), 0)
            self.assertFalse(self.out.exists())
            self.assertTrue(source.exists())
            self.assertIn("demo.zip · ZIP", output.getvalue())
            self.assertEqual(cli.main(args + ["--move"]), 0)
            self.assertEqual((self.out / "demo.zip").read_bytes(), source.read_bytes())
            self.assertEqual(cli.main(args + ["--extract", "--archive-tool", "builtin", "--delete-source"]), 0)
            self.assertFalse(source.exists())
            self.assertTrue((self.out / "说明.txt").is_file())

    def test_old_api_move_alone_keeps_regular_file(self):
        source = self.src / "a.txt"
        source.write_text("hello")
        self.engine.execute(self.plan(), operation="move", save_report=False)
        self.assertTrue(source.exists())

    def test_selected_types_merge_across_packages_and_ordinary_files(self):
        self.zip("A.zip", "a/p.jpg")
        with zipfile.ZipFile(self.src / "B.zip", "w") as archive:
            archive.writestr("b/q.PNG", b"q")
            archive.writestr("c/p.jpg", b"second")
            archive.writestr("notes.txt", b"ignore")
        plain = self.src / "0/p.jpg"
        plain.parent.mkdir()
        plain.write_bytes(b"plain")
        scan = self.engine.scan(self.src, extract=True)
        self.assertEqual(scan.counts()["images"], 4)
        self.assertEqual(scan.counts()["archives"], 0)
        self.assertEqual(scan.counts()["documents"], 1)
        with patch.object(archives, "_read_builtin", side_effect=AssertionError("reopened on selection")):
            plan = self.engine.build_plan(scan, self.out, extract=True, selected_categories=["images"])
        preview = "\n".join(plan.preview(ConflictPolicy.RENAME))
        for name in ["p.jpg", "p (1).jpg", "p (2).jpg", "q.PNG"]:
            self.assertIn(str(self.out / "图片" / name), preview)
        self.assertFalse(self.out.exists())
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertEqual(result.failed, 0, result.outcomes)
        self.assertEqual((self.out / "图片/p.jpg").read_bytes(), b"plain")
        self.assertEqual((self.out / "图片/p (1).jpg").read_bytes(), b"example")
        self.assertEqual((self.out / "图片/p (2).jpg").read_bytes(), b"second")
        self.assertEqual((self.out / "图片/q.PNG").read_bytes(), b"q")
        self.assertFalse((self.out / "文档").exists())
        self.assertFalse((self.src / "A.zip").exists() or plain.exists())
        self.assertTrue((self.src / "B.zip").exists())
        self.assertIn("未选 1", result.outcomes[-1].message)

    def test_flat_cli_multiselect_and_no_match(self):
        self.zip("zero.zip", "only/sound.mp3")
        with zipfile.ZipFile(self.src / "mix.zip", "w") as archive:
            for name in ("inside/a.png", "one/two/doc.txt", "song.mp3"):
                archive.writestr(name, b"data")
        args = ["-s", str(self.src), "-d", str(self.out), "--flat", "--types", "images,文档",
                "--extract", "--delete-source"]
        with patch("tidyfiles.organizer.reports_dir", return_value=self.base / "reports"), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(args + ["--dry-run"]), 0)
            self.assertFalse(self.out.exists())
            self.assertIn(str(self.out / "a.png"), output.getvalue())
            self.assertEqual(cli.main(args), 0)
            self.assertIn("没有匹配的成员", output.getvalue())
        self.assertEqual({p.name for p in self.out.iterdir()}, {"a.png", "doc.txt"})
        self.assertTrue(all((self.src / name).exists() for name in ("mix.zip", "zero.zip")))

    def test_member_skip_retains_package_and_overwrite_uses_shared_batch_rule(self):
        self.zip("A.zip", "nested/p.jpg")
        with zipfile.ZipFile(self.src / "A.zip", "a") as archive:
            archive.writestr("doc.txt", b"doc")
        self.zip("B.zip", "p.jpg")
        target = self.out / "图片/p.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        plan = self.engine.build_plan(self.engine.scan(self.src, exclude=[self.out]), self.out, extract=True,
                                      selected_categories=["images", "documents"])
        result = self.engine.execute(plan, conflict="skip", delete_source=True, save_report=False)
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual((self.out / "文档/doc.txt").read_bytes(), b"doc")
        self.assertTrue(all((self.src / name).exists() for name in ("A.zip", "B.zip")))
        self.assertTrue(all("同名略过 1" in item.message for item in result.outcomes))
        result = self.engine.execute(plan, conflict="overwrite", delete_source=True, save_report=False)
        self.assertEqual((result.failed, result.extracted), (0, 2))
        self.assertEqual(target.read_bytes(), b"example")
        self.assertEqual((self.out / "图片/p (1).jpg").read_bytes(), b"example")
        self.assertFalse(any((self.src / name).exists() for name in ("A.zip", "B.zip")))

    def test_new_unselected_member_after_preview_preserves_package(self):
        source = self.zip()
        plan = self.plan()
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("added.jpg", b"new")
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertTrue(source.exists())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_tar_selection_and_empty_directory_preserve_source(self):
        source = self.src / "media.tar.gz"
        with tarfile.open(source, "w:gz") as archive:
            empty = tarfile.TarInfo("empty")
            empty.type = tarfile.DIRTYPE
            archive.addfile(empty)
            for name in ("album/p.jpg", "docs/a.pdf"):
                member = tarfile.TarInfo(name)
                member.size = 3
                archive.addfile(member, io.BytesIO(b"tar"))
        scan = self.engine.scan(self.src, extract=True)
        plan = self.engine.build_plan(scan, self.out, extract=True, selected_categories=["images"])
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertEqual((self.out / "图片/p.jpg").read_bytes(), b"tar")
        self.assertFalse((self.out / "文档").exists())
        self.assertTrue(source.exists())
        self.assertIn("未选 1", result.outcomes[0].message)
        plan = self.engine.build_plan(scan, self.out, extract=True)
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertTrue(source.exists())
        self.assertIn("空目录 1", result.outcomes[0].message)

    def test_partial_write_failure_reports_published_members_and_retains_original(self):
        source = self.zip("a.zip", "album/photo.jpg")
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("notes.txt", b"document")
        self.out.mkdir()
        (self.out / "文档").write_bytes(b"occupied")
        plan = self.engine.build_plan(self.engine.scan(self.src, exclude=[self.out]), self.out, extract=True)
        result = self.engine.execute(plan, delete_source=True, reports_directory=self.base / "reports")
        self.assertEqual(result.failed, 1)
        self.assertTrue(source.exists())
        self.assertEqual((self.out / "图片/photo.jpg").read_bytes(), b"example")
        items = json.loads(result.report_path.read_text(encoding="utf-8"))["files"][0]["members"]
        self.assertEqual([item["status"] for item in items], ["extracted", "failed"])
        self.assertEqual(Path(items[0]["target"]), self.out / "图片/photo.jpg")

    def test_damaged_and_unsupported_archives_keep_sources_then_continue(self):
        bad = self.src / "a.zip"
        bad.write_bytes(b"not a zip")
        iso = self.src / "b.iso"
        iso.touch()
        good = self.zip("z.zip")
        result = self.execute(delete_source=True)
        self.assertEqual((result.extracted, result.failed), (1, 2))
        self.assertTrue(bad.exists() and iso.exists())
        self.assertFalse(good.exists())
        self.assertEqual(list(self.out.iterdir()), [self.out / "说明.txt"])

    def test_untrusted_members_abort_whole_package(self):
        for i, member in enumerate(["../outside", r"..\outside", "/outside", "C:/outside",
                                    "sub/file:stream", "CON.txt", "trailing."]):
            self.zip(f"{i}.zip", member)
        for name, kind in [("symlink.tar", tarfile.SYMTYPE), ("hardlink.tar", tarfile.LNKTYPE),
                           ("fifo.tar", tarfile.FIFOTYPE)]:
            info = tarfile.TarInfo("link")
            info.type, info.linkname = kind, "../outside"
            self.tar(name, "w", info)
        with zipfile.ZipFile(self.src / "link.zip", "w") as archive:
            info = zipfile.ZipInfo("link")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../outside")
        self.zip("duplicate.zip")
        with zipfile.ZipFile(self.src / "duplicate.zip", "a") as archive:
            archive.writestr("./sub/说明.txt", b"collision")
        result = self.execute(delete_source=True)
        self.assertEqual(result.failed, len(self.plan().files))
        self.assertFalse(self.out.exists())
        self.assertFalse((self.src / "outside").exists())

    def test_truncated_compressed_tar_keeps_source(self):
        src = self.tar("broken.tgz", "w:gz")
        src.write_bytes(src.read_bytes()[:-5])
        result = self.execute(delete_source=True)
        self.assertEqual(result.failed, 1, result.outcomes)
        self.assertTrue(src.exists())
        self.assertFalse(self.out.exists())

    def test_archive_conflicts_preserve_previous_folder(self):
        source = self.zip("release.1.zip")
        existing = self.out / "说明.txt"
        existing.mkdir(parents=True)
        (existing / "keep").touch()
        self.assertEqual(self.execute(conflict="skip", delete_source=True).skipped, 1)
        self.assertTrue(source.exists())
        self.assertEqual(self.execute(conflict="overwrite", delete_source=True).extracted, 1)
        self.assertFalse(source.exists())
        self.assertTrue((existing / "keep").exists())
        self.assertTrue((self.out / "说明 (1).txt").exists())

    def test_cancel_while_unpacking_preserves_archive_and_discards_stage(self):
        source = self.zip()
        event = threading.Event()
        write_file = archives._write_file

        def cancel(stream, target, size, signal):
            event.set()
            write_file(stream, target, size, signal)

        with patch.object(archives, "_write_file", side_effect=cancel):
            result = self.execute(delete_source=True, cancel_event=event)
        self.assertTrue(result.cancelled)
        self.assertTrue(source.exists())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_changed_source_is_kept_after_publication(self):
        source = self.zip()
        original = archives.extract_archive

        def replace_source(*args):
            original(*args)
            source.write_bytes(b"replacement")

        with patch("tidyfiles.organizer.extract_archive", side_effect=replace_source):
            result = self.execute(delete_source=True)
        self.assertEqual(result.failed, 1)
        self.assertEqual(source.read_bytes(), b"replacement")
        self.assertTrue((self.out / "说明.txt").exists())

    def test_retry_plan_after_cancelled_inventory_reads_missing_archives(self):
        first = self.zip("a.zip", "a.jpg")
        self.zip("b.zip", "b.jpg")
        event = threading.Event()

        def cancel_after_first(*args):
            action = archives.inspect_archive(*args)
            event.set()
            return action

        with patch("tidyfiles.organizer.inspect_archive", side_effect=cancel_after_first):
            scan = self.engine.scan(self.src, extract=True, cancel_event=event)
        self.assertTrue(scan.cancelled)
        self.assertEqual(list(scan.archives), [first])
        plan = self.engine.build_plan(scan, self.out, extract=True)
        self.assertEqual(plan.counts()["images"], 2)
        self.assertIs(plan.files[0].archive, scan.archives[first])
        self.assertFalse(self.out.exists())

    def test_staged_members_publish_without_another_copy(self):
        source = self.zip(member="a/p.jpg")
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("a/q.jpg", b"")
        with patch("tidyfiles.organizer.shutil.copy2", side_effect=AssertionError("redundant copy")):
            result = self.execute()
        self.assertEqual(result.extracted, 1, result.outcomes)
        self.assertEqual((self.out / "p.jpg").read_bytes(), b"example")
        self.assertEqual((self.out / "q.jpg").read_bytes(), b"")
        self.assertTrue(source.exists())

    def test_cross_device_member_falls_back_to_copy_before_overwrite(self):
        from tidyfiles.organizer import _publish

        source = self.zip(member="a/p.jpg")
        self.out.mkdir()
        target = self.out / "p.jpg"
        target.write_bytes(b"old")

        def cross_device(partial, dest, overwrite):
            if partial.parent != dest.parent:
                raise OSError(errno.EXDEV, "different devices")
            _publish(partial, dest, overwrite)

        with patch("tidyfiles.organizer._publish", side_effect=cross_device):
            with patch("tidyfiles.organizer.shutil.copy2", side_effect=OSError("disk full")):
                result = self.execute(conflict="overwrite", delete_source=True)
            self.assertEqual(result.failed, 1)
            self.assertTrue(source.exists())
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(list(self.out.iterdir()), [target])
            result = self.execute(conflict="overwrite", delete_source=True)
        self.assertEqual(result.extracted, 1, result.outcomes)
        self.assertEqual(target.read_bytes(), b"example")
        self.assertFalse(source.exists())

    def test_changed_staged_member_fails_before_overwrite(self):
        source = self.zip(member="a/p.jpg")
        self.out.mkdir()
        target = self.out / "p.jpg"
        target.write_bytes(b"old")

        def truncate(path, stage, *args):
            archives.extract_archive(path, stage, *args)
            (stage / "a/p.jpg").write_bytes(b"")

        with patch("tidyfiles.organizer.extract_archive", side_effect=truncate):
            result = self.execute(conflict="overwrite", delete_source=True)
        self.assertEqual(result.failed, 1)
        self.assertTrue(source.exists())
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(list(self.out.iterdir()), [target])

    def test_cancel_after_publication_keeps_source(self):
        source = self.zip()
        event = threading.Event()
        from tidyfiles.organizer import _atomic_copy

        def publish_then_cancel(*args, **kwargs):
            _atomic_copy(*args, **kwargs)
            event.set()

        with patch("tidyfiles.organizer._atomic_copy", side_effect=publish_then_cancel):
            result = self.execute(delete_source=True, cancel_event=event)
        self.assertTrue(result.cancelled)
        self.assertTrue(source.exists())
        self.assertEqual((self.out / "说明.txt").read_bytes(), b"example")

    def test_archive_output_category_link_is_rejected(self):
        source = self.zip()
        self.out.mkdir()
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        link = self.out / "文档"
        if os.name == "nt":
            # Junctions work on Windows runners without symlink privileges.
            import _winapi
            _winapi.CreateJunction(str(elsewhere), str(link))
        else:
            link.symlink_to(elsewhere, target_is_directory=True)
        plan = self.engine.build_plan(self.engine.scan(self.src, exclude=[self.out]),
                                      self.out, extract=True)
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertTrue(source.exists())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_unavailable_external_tool_is_reported_in_preview(self):
        (self.src / "a.rar").write_bytes(SAMPLES["rar"])
        with patch.object(archives, "find_bsdtar", return_value=None):
            self.assertIn("未找到", self.plan().files[0].archive.error)
            self.assertEqual(self.execute(delete_source=True).failed, 1)
        self.assertIn("需要 bsdtar", self.plan(tool="builtin").files[0].archive.error)
        self.assertTrue((self.src / "a.rar").exists())
        with patch.object(archives, "find_bsdtar", return_value="tar"), \
                patch.object(archives, "find_7zip", return_value=("", frozenset())):
            self.assertIn("需要 7-Zip 校验", self.plan().files[0].archive.error)

    @unittest.skipUnless(archives.find_bsdtar() and set(SAMPLES) <= archives.find_7zip()[1],
                         "bsdtar and 7-Zip with RAR decoders required")
    def test_external_bsdtar_reads_7z_and_rar(self):
        for ext, data in SAMPLES.items():
            suffix = "7z" if ext == "7z" else "rar"
            (self.src / f"{ext}.{suffix}").write_bytes(data)
        bad = self.src / "bad.rar"
        bad.write_bytes(SAMPLES["rar"].replace(b"hello", b"iello"))
        result = self.engine.execute(self.plan(tool="bsdtar"), delete_source=True, save_report=False)
        self.assertEqual(result.extracted, 3, result.outcomes)
        self.assertEqual(result.failed, 1)
        self.assertTrue(bad.exists())
        self.assertFalse((self.out / "bad").exists())
        for name in ("demo.txt", "demo (1).txt", "demo (2).txt"):
            self.assertEqual((self.out / name).read_bytes(), b"hello")
        self.assertEqual(len(self.plan().files), 1)

    @unittest.skipUnless(archives.find_bsdtar() and "7z" in archives.find_7zip()[1],
                         "bsdtar and 7-Zip required")
    def test_external_tool_filters_members_in_mixed_archive(self):
        inputs = self.base / "payload"
        (inputs / "nested").mkdir(parents=True)
        (inputs / "nested/p.jpg").write_bytes(b"image")
        (inputs / "doc.txt").write_bytes(b"document")
        src = self.src / "mixed.7z"
        subprocess.run([archives.find_7zip()[0], "a", str(src), "nested", "doc.txt"], cwd=inputs,
                       capture_output=True, check=True)
        plan = self.engine.build_plan(self.engine.scan(self.src), self.out, extract=True,
                                      archive_tool="bsdtar", selected_categories=["images"])
        self.assertEqual(plan.counts()["images"], 1)
        result = self.engine.execute(plan, delete_source=True, save_report=False)
        self.assertEqual(result.extracted, 1, result.outcomes)
        self.assertEqual((self.out / "图片/p.jpg").read_bytes(), b"image")
        self.assertFalse((self.out / "文档").exists())
        self.assertTrue(src.exists())
