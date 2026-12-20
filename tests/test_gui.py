# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop preview and Tk integration tests. Never read or save user settings."""

import json
import tempfile
import threading
import time
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tidyfiles.gui_preview import Options, build_preview, scan
from tidyfiles.organizer import ConflictPolicy, Organizer
from tidyfiles.settings import DEFAULT_SETTINGS


class Fixtures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source, self.output = self.base / "素材", self.base / "结果"
        self.source.mkdir()
        self.image = (Path(__file__).resolve().parents[1] / "tidyfiles/assets/logo_48.png").read_bytes()

    def package(self, name, partial=False):
        with zipfile.ZipFile(self.source / name, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("photos/封面.png", self.image)
            if partial:
                archive.writestr("说明.txt", "保留")


class DesktopPreviewTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.engine = Organizer()
        self.options = Options(str(self.source), str(self.output), True, True, "builtin", "",
                               True, frozenset({"images"}), ConflictPolicy.RENAME)
        self.cancel = threading.Event()

    def test_reservations_match_actual_outputs_for_every_policy(self):
        self.package("a.zip")
        self.package("b.zip", partial=True)
        (self.source / "封面.png").write_bytes(self.image)
        inventory, _ = scan(self.engine, self.options, None, self.cancel)
        for policy in ConflictPolicy:
            with self.subTest(policy=policy):
                destination = self.output / policy.value
                folder = destination / "图片"
                folder.mkdir(parents=True)
                (folder / "封面.png").write_bytes(b"existing")
                options = replace(self.options, conflict=policy, destination=str(destination))
                cached, path = scan(self.engine, options, inventory, self.cancel)
                self.assertIs(cached, inventory)
                view = build_preview(self.engine, options, cached, path, self.cancel)
                self.assertEqual(len(view.conflicts), 3)
                self.assertEqual(view.packed, 2)
                self.assertEqual(view.size, 3*len(self.image))
                self.assertEqual(view.writes, 0 if policy == ConflictPolicy.SKIP else 3)
                self.assertEqual(view.disposition(view.files[1], True), "保留原包")
                result = self.engine.execute(view.plan, conflict=policy, save_report=False)
                self.assertFalse(result.failed)
                actual = [item.members[0].target if item.members else item.target for item in result.outcomes]
                self.assertEqual(actual, [row.target for row in view.files])
                self.assertEqual(len(view.skipped), result.skipped)

    def test_output_exclusion_recomputed_and_flat_mode_uses_all_files(self):
        self.package("旅行.zip")
        nested = self.source / "结果"
        nested.mkdir()
        (nested / "说明.txt").write_bytes(b"keep")
        before, _ = scan(self.engine, self.options, None, self.cancel)
        options = replace(self.options, destination=str(nested))
        after, _ = scan(self.engine, options, before, self.cancel)
        self.assertEqual((before.counts["documents"], after.counts["documents"]), (1, 0))
        options = replace(options, extract=False, categorized=False, selected=frozenset())
        inventory, path = scan(self.engine, options, after, self.cancel)
        view = build_preview(self.engine, options, inventory, path, self.cancel)
        self.assertEqual([row.target for row in view.files], [nested / "旅行.zip"])

    def test_unreadable_package_no_match_and_bad_target_are_visible(self):
        self.package("图.zip")
        (self.source / "坏.zip").write_bytes(b"broken")
        with zipfile.ZipFile(self.source / "书.zip", "w") as archive:
            archive.writestr("说明.txt", "abc")
        self.output.mkdir()
        (self.output / "图片").write_bytes(b"blocked")
        inventory, path = scan(self.engine, self.options, None, self.cancel)
        view = build_preview(self.engine, self.options, inventory, path, self.cancel)
        self.assertEqual(len(view.packages), 3)
        self.assertEqual(len(view.skipped), 3)
        self.assertEqual(view.writes, 0)
        self.assertTrue(all(view.disposition(row, True) == "保留原包" for row in view.packages))

    def test_bad_output_stops_only_the_rest_of_that_package(self):
        self.package("a.zip", partial=True)
        (self.source / "说明.txt").write_bytes(b"ordinary")
        self.output.mkdir()
        (self.output / "图片").write_bytes(b"blocked")
        options = replace(self.options, selected=frozenset({"images", "documents"}))
        inventory, path = scan(self.engine, options, None, self.cancel)
        view = build_preview(self.engine, options, inventory, path, self.cancel)
        self.assertEqual([row.action for row in view.files], ["error", "blocked", "copy"])
        self.assertEqual(view.writes, 1)
        result = self.engine.execute(view.plan, save_report=False)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.outcomes[-1].target, view.files[-1].target)
        self.assertEqual(view.files[-1].target.read_bytes(), b"ordinary")


class WindowFixture(Fixtures):
    def settings(self):
        return dict(DEFAULT_SETTINGS)

    def setUp(self):
        super().setUp()
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tkinter is unavailable")
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"No Tk display: {error}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        from tidyfiles import gui

        for target, value in (("tidyfiles.gui.load_settings", self.settings()),
                              ("tidyfiles.paths.data_dir", self.base / "data"),
                              ("tidyfiles.gui.save_settings", True),
                              ("tidyfiles.gui.messagebox.askokcancel", True),
                              ("tidyfiles.gui.messagebox.showinfo", None),
                              ("tidyfiles.gui.messagebox.showwarning", None),
                              ("tidyfiles.gui.messagebox.showerror", None),
                              ("tidyfiles.gui.find_bsdtar", None),
                              ("tidyfiles.gui.find_7zip", ("", frozenset())),
                              ("tidyfiles.organizer.reports_dir", self.base / "reports")):
            mock = patch(target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.errors = []
        self.root.report_callback_exception = lambda kind, error, tb: self.errors.append(error)
        self.app = gui.TidyFilesApp(self.root)
        self.addCleanup(lambda: self.root.after_cancel(self.app.poll))
        self.addCleanup(self.app._invalidate)

    def wait(self, condition=None):
        app = self.app
        deadline = time.monotonic()+15
        while True:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if (condition() if condition else not (app.scanning or app.busy or app.probe_pending)):
                break
            if time.monotonic() > deadline:
                self.fail(app.status_detail)
            time.sleep(.01)


class RestoredWindowTests(WindowFixture):
    def settings(self):
        return dict(DEFAULT_SETTINGS, source=str(self.base / "旧目录"), destination=str(self.output),
                    selected_categories=["images"], recursive=False)

    def test_reselect_saved_paths_without_writing(self):
        app = self.app
        (self.source / "图.png").write_bytes(self.image)
        self.wait()
        self.assertIn("源文件夹", app.empty_title["text"])
        self.assertFalse(app.start_btn.enabled)
        with patch("tidyfiles.gui.filedialog.askdirectory", side_effect=[str(self.source), str(self.base / "新目录")]):
            app.empty_btn.invoke()
            self.wait()
            self.assertIn("输出文件夹", app.empty_title["text"])
            self.assertFalse(app.start_btn.enabled)
            app.empty_btn.invoke()
            self.wait()
        self.assertEqual(app.preview.plan.destination, self.base / "新目录")
        self.assertEqual(app.preview.writes, 1)
        self.assertEqual(app._options().selected, {"images"})
        self.assertFalse(app.recursive_var.get() or app.delete_var.get())
        self.assertFalse(self.output.exists() or (self.base / "新目录").exists())


class WindowTests(WindowFixture):
    def setUp(self):
        super().setUp()
        self.app.source_var.set(str(self.source))
        self.app.destination_var.set(str(self.output))

    def test_destroy_cancels_idle_paint(self):
        from tidyfiles.widgets import FileTable

        self.root.update_idletasks()
        table = FileTable(self.root, self.app.p, lambda row: None, lambda: None)
        table._schedule()
        pending = table._paint_id
        self.assertIsNotNone(pending)
        table.destroy()
        self.assertNotIn(pending, self.root.tk.call("after", "info"))

    def test_typescript_ts_is_only_counted_and_previewed_as_code(self):
        app = self.app
        (self.source / "示例.ts").write_text("export const answer: number = 42;\n", encoding="utf-8")
        self.wait()
        self.assertEqual(app.inventory.counts["code"], 1)
        self.assertEqual(app.inventory.counts["videos"], 0)
        self.assertEqual(app.chips["code"].count, 1)
        self.assertEqual(app.chips["videos"].count, 0)
        self.assertEqual([row.target for row in app.preview.files], [self.output / "代码" / "示例.ts"])
        self.assertTrue(app.start_btn.enabled)

    def test_gallery_resolves_companions_as_selection_changes(self):
        from tidyfiles.media import Info, Media

        for name in ("影片.mp4", "影片.mkv", "影片.srt"):
            (self.source / name).touch()
        self.wait()
        self.root.deiconify()
        self.root.update_idletasks()
        app = self.app
        app.media = Media(kind="videos", companions=True)
        def probe(entry, cancel):
            return Info(entry.source, "videos", entry.size, 160, 90, "", "h264")

        with patch("tidyfiles.media._probe", side_effect=probe), \
                patch("tidyfiles.media_ui.thumbnail", return_value=self.image):
            app.media_btn.invoke()
            dialog = app.media_dialog
            self.addCleanup(lambda: app.media_dialog and app.media_dialog.close())
            self.wait(lambda: not dialog.busy)
            first, second = dialog.items
            self.assertIn("同名视频", dialog.status["text"])
            self.assertFalse(dialog.links)
            dialog.toggle(first)
            self.assertEqual(dialog.links, {second.path: 1})
            dialog.restore()
            self.assertFalse(dialog.links)
            dialog.toggle(second)
            dialog.apply_btn.invoke()
            self.wait()
        self.assertEqual(app.preview.plan.media.items[self.source / "影片.srt"].owner, first.path)
        self.assertEqual(app.preview.writes, 2)

    def test_media_virtual_scroll_review_keep_and_queue_round_trip(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("requires Pillow")
        from tidyfiles.tasks import task_from_options, task_options

        self.root.deiconify()
        self.root.update_idletasks()
        for n in range(100):
            (self.source / f"版本{n:03}.png").write_bytes(self.image)
        self.wait()
        app = self.app
        app.delete_check.invoke()
        app.media_btn.invoke()
        dialog = app.media_dialog
        self.addCleanup(lambda: app.media_dialog and app.media_dialog.close())
        dialog.variables["convert"].set("JPG")
        self.wait(lambda: not dialog.busy and bool(dialog.gallery.cache) and not dialog.gallery.pending)
        self.assertEqual(dialog.counts[1], 100)
        self.assertLess(len(dialog.gallery.cache), 100)
        dialog.tabs[1].invoke()
        gallery = dialog.gallery
        gallery.move(gallery.total)
        self.wait(lambda: not gallery.pending)
        self.assertIn(gallery.items[-1].path, gallery.cache)
        dialog.toggle(gallery.items[-1])
        dialog.apply_btn.invoke()
        self.wait()
        self.assertFalse(app.delete_var.get() or app.delete_check.enabled)
        self.assertEqual(app.preview.writes, 99)
        self.assertFalse(self.output.exists())
        task = task_from_options(app._options())
        self.assertEqual(task_options(task).media, app.media)
        app.tasks[:] = [task]
        app._edit_task(0)
        self.wait()
        self.assertTrue(all(row.action == "convert" for row in app.preview.files))
        app._clear_rules()
        self.wait()
        self.assertIsNone(app.media)
        self.assertTrue(app.delete_check.enabled)

    def test_media_missing_component_and_cancelled_worker_leave_ui_usable(self):
        from tidyfiles import media
        self.root.deiconify()
        self.root.update_idletasks()
        (self.source / "样本.png").write_bytes(self.image)
        self.wait()
        started, stopped = threading.Event(), threading.Event()

        def slow(settings, entries, files, event, progress):
            started.set()
            event.wait(4)
            stopped.set()
            return media.Review(settings)

        self.addCleanup(lambda: self.app.media_dialog and self.app.media_dialog.close())
        with patch("tidyfiles.organizer.inspect_media", side_effect=slow):
            self.app.media_btn.invoke()
            self.wait(started.is_set)
            self.app.media_dialog.close()
            self.wait(stopped.is_set)
        with patch("tidyfiles.media._pillow", side_effect=media.Unavailable("缺少 Pillow")):
            self.app.media_btn.invoke()
            dialog = self.app.media_dialog
            self.wait(lambda: not dialog.busy)
            self.assertIn("Pillow", dialog.empty)
            self.assertFalse(dialog.apply_btn.enabled)
            dialog.close()
        self.assertEqual(self.app.preview.writes, 1)
        self.assertFalse(self.output.exists())

    def test_queue_editor_safe_reload_preview_execution_and_history(self):
        app = self.app
        # A transient queue window needs a mapped owner on Aqua.
        self.root.deiconify()
        self.root.update_idletasks()
        path = self.source / "资料.txt"
        path.write_bytes(b"hello")
        self.wait()
        app.queue_btn.invoke()
        dialog = app.queue_dialog
        self.addCleanup(lambda: app.queue_dialog and app.queue_dialog.close())
        self.wait()
        self.assertTrue(dialog.winfo_ismapped())
        self.assertFalse(dialog.preview_btn.enabled)
        self.assertFalse(dialog.run_btn.enabled)
        app.delete_var.set(True)
        dialog.add_btn.invoke()
        self.wait()
        self.assertTrue(app.tasks[0]["delete_source"])
        plan = self.source / "方案.json"
        with patch("tidyfiles.queue_ui.filedialog.asksaveasfilename", return_value=str(plan)):
            dialog.save()
        self.assertNotIn("delete_source", json.loads(plan.read_bytes()))
        plan.write_text(json.dumps(dict(app.tasks[0], cleanup_empty=True)), encoding="utf-8")
        with patch("tidyfiles.queue_ui.filedialog.askopenfilename", return_value=str(plan)):
            dialog.load()
        self.wait()
        self.assertFalse(app.delete_var.get())
        self.assertFalse(app.tasks[0].get("delete_source") or app.tasks[0].get("cleanup_empty"))
        dialog.edit_btn.invoke()
        self.wait()
        self.assertEqual(len(app.preview.files), 1)
        app.queue_btn.invoke()
        self.wait()
        dialog = app.queue_dialog
        dialog.update_btn.invoke()
        self.wait()
        dialog.preview_btn.invoke()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(dialog.run_btn.enabled, dialog.result)
        self.assertFalse(self.output.exists())
        dialog.run_btn.invoke()
        self.wait(lambda: not app.scanning and not dialog.busy)
        self.assertEqual(dialog.result["summary"]["written"], 1)
        self.assertTrue(path.exists())
        dialog.tabs[1].invoke()
        self.wait(lambda: not dialog.busy and dialog.result is not None)
        self.assertEqual(dialog.result["summary"]["completed"], 1)
        self.assertFalse(dialog.undo.enabled or dialog.retry.enabled)
        plan.write_text(json.dumps({"app": "TidyFiles", "report_version": 1, "files": [
            dict(source="legacy", target="old", status="moved")]}), encoding="utf-8")
        with patch("tidyfiles.queue_ui.filedialog.askopenfilename", return_value=str(plan)):
            dialog.old_report()
        self.assertIn("legacy", dialog.info.get("1.0", "end"))
        self.assertFalse(dialog.undo.enabled or dialog.retry.enabled or dialog.run_btn.enabled)

    def test_archive_browser_selection_search_and_detection(self):
        self.package("A.zip", partial=True)
        self.package("B.zip", partial=True)
        (self.source / "损坏.zip").write_bytes(b"broken")
        (self.source / "散文件.txt").touch()
        app = self.app
        self.wait()
        app.archive_btn.invoke()
        dialog = app.archive_dialog
        self.wait(lambda: not dialog.busy)
        self.assertEqual(len(dialog.table.rows), 7)
        dialog.only.set(True)
        dialog.search.set("说明")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(len(dialog.visible), 2)
        dialog.select(False)
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.table.rows[1].checked, "no")
        dialog.search.set("")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.table.rows[0].checked, "some")
        dialog.tabs[1].invoke()
        self.wait(lambda: not dialog.busy)
        dialog.action.invoke()
        self.wait(lambda: not dialog.busy)
        self.assertIn("成功 2", dialog.summary["text"])
        self.assertIn("异常 1", dialog.summary["text"])
        dialog.tabs[0].invoke()
        self.wait(lambda: not dialog.busy)
        dialog.action.invoke()
        self.wait()
        self.assertEqual(len(app.preview.files), 2)
        self.assertTrue(app.extract_var.get())
        self.assertFalse(self.output.exists())
        self.assertTrue(all(row.output.member.name == "封面.png" for row in app.preview.files))

    def test_archive_compress_dialog_and_preview(self):
        self.package("相机.zip")
        app = self.app
        self.wait()
        app.archive_btn.invoke()
        dialog = app.archive_dialog
        dialog.tabs[2].invoke()
        dialog.mode.set("合并压缩")
        dialog.name.set("交付.zip")
        dialog._pack_mode()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.table.rows[0].target, str(self.output / "交付.zip"))
        self.assertFalse(self.output.exists())
        dialog.action.invoke()
        self.wait(lambda: not dialog.busy)
        with zipfile.ZipFile(self.output / "交付.zip") as result:
            self.assertEqual(result.namelist(), ["相机.zip"])
        self.assertTrue((self.source / "相机.zip").is_file())
        dialog.close()
        self.wait()

    def test_cross_package_selection_execution_and_refresh(self):
        for n in range(32):
            self.package(f"图集{n:02}.zip", partial=True)
        app = self.app
        self.assertFalse(app.extract_var.get() or app.delete_var.get())
        app.extract_check.invoke()
        self.wait()
        self.assertEqual(len(app.preview.files), 64)
        app.selection_buttons["images"].invoke()
        self.assertFalse(app.start_btn.enabled)
        self.wait()
        self.assertEqual(len(app.preview.conflicts), 31)
        app.tabs["conflicts"][0].invoke()
        self.assertIn("封面 (1).png", app._row_details()[1])
        expected = [row.target for row in app.preview.files]
        self.assertFalse(self.output.exists())
        app.start_btn.invoke()
        self.assertTrue(app.busy)
        self.wait()
        self.assertCountEqual(list((self.output / "图片").iterdir()), expected)
        self.assertTrue(all(path.read_bytes() == self.image for path in expected))
        self.assertEqual(len(list(self.source.glob("*.zip"))), 32)
        self.assertFalse((self.output / "文档").exists())
        report = json.loads(app.last_report.read_text(encoding="utf-8"))
        self.assertFalse(report["delete_source"])
        self.assertEqual(len(app.preview.conflicts), 32)
        self.assertEqual(app.status_label["text"], "整理完成")

    def test_editor_multi_source_duplicates_rename_execute_and_clear(self):
        app = self.app
        second = self.base / "附加"
        second.mkdir()
        (self.source / "IMG_01.png").write_bytes(self.image)
        (second / "副本.png").write_bytes(self.image)
        (second / "保留.txt").write_bytes(b"ignore")
        self.wait()
        app.advanced_btn.invoke()
        editor = app.editor
        editor.sources.insert("end", str(second))
        editor.show(1)
        editor.fields["extensions"].set("jpg，PNG")
        editor.fields["deduplicate"].set("保留首个")
        editor.show(2)
        editor.fields["find"].set(r"IMG_(\d+)")
        editor.regex.set(True)
        editor.fields["replace"].set(r"图\1")
        editor.fields["start"].set("1")
        editor.show(3)
        editor.fields["subfolder"].set("项目")
        editor.routes.insert("1.0", "png, jpg = 精选")
        editor.apply_button.invoke()
        self.wait()
        self.assertEqual(len(app.preview.duplicates), 2)
        app.tabs["duplicates"][0].invoke()
        self.assertIn("已选此文件", app._row_details()[-1])
        app.table._select(1)
        app.delete_check.invoke()
        self.assertIn("保留原件", app._row_details()[-1])
        app.tabs["files"][0].invoke()
        self.assertIn("图01_001.png", app._row_details()[1])
        self.assertFalse(self.output.exists())
        app.start_btn.invoke()
        self.wait()
        self.assertEqual((self.output / "项目/精选/图01_001.png").read_bytes(), self.image)
        self.assertTrue((second / "副本.png").exists())
        self.assertFalse((self.source / "IMG_01.png").exists())
        app.clear_btn.invoke()
        self.wait()
        self.assertFalse(app.extra_sources)
        self.assertFalse(app.rule_bar.winfo_manager())
        self.assertFalse(app.delete_var.get())

    def test_empty_directory_only_confirmation_and_reset(self):
        app = self.app
        empty = self.source / "空"
        empty.mkdir()
        app._start_scan()
        self.wait()
        app.advanced_btn.invoke()
        app.editor.cleanup.set(True)
        app.editor.apply_button.invoke()
        self.wait()
        self.assertTrue(empty.exists())
        self.assertEqual(app.tab, "cleanup")
        self.assertEqual(app.start_btn.kind, "danger")
        app.start_btn.invoke()
        self.wait()
        self.assertFalse(empty.exists())
        self.assertTrue(self.source.exists())
        self.assertFalse(app.rules.cleanup_empty)
        self.assertFalse(self.output.exists())

    def test_delete_requires_explicit_choice_and_preserves_partial_archive(self):
        self.package("全部.zip")
        self.package("部分.zip", partial=True)
        app = self.app
        app.extract_check.invoke()
        app.selection_buttons["images"].invoke()
        self.wait()
        app.delete_check.invoke()
        self.assertEqual(app.start_btn.kind, "danger")
        app.start_btn.invoke()
        self.wait()
        self.assertFalse((self.source / "全部.zip").exists())
        self.assertTrue((self.source / "部分.zip").exists())
        self.assertFalse(app.delete_var.get())
        self.assertEqual(app.start_btn.kind, "primary")

    def test_stale_results_cancel_and_invalid_paths_cannot_start(self):
        (self.source / "图.png").write_bytes(self.image)
        app = self.app
        app._start_scan()
        self.wait()
        token, old = app.generation, app.preview
        app.delete_check.invoke()
        app.source_var.set(str(self.base / "missing"))
        self.assertFalse(app.delete_var.get())
        self.assertFalse(app.start_btn.enabled)
        app.worker_queue.put(("preview", token-1, old, 0, None))
        self.wait()
        self.assertIsNone(app.preview)
        self.assertEqual(app.status_label["text"], "无法生成预览")
        app.source_var.set(str(self.source))
        app.cancel_btn.invoke()
        self.assertFalse(app.scanning)
        app._start_run()
        self.assertFalse(app.busy)
        self.assertFalse(self.output.exists())

    def test_slow_scan_can_be_cancelled_while_tk_handles_input(self):
        app = self.app
        started, stopped = threading.Event(), threading.Event()
        original = app.organizer.scan

        def delayed(*args, **kwargs):
            started.set()
            kwargs["cancel_event"].wait(5)
            stopped.set()
            return original(*args, **kwargs)

        with patch.object(app.organizer, "scan", delayed):
            app._start_scan()
            self.wait(started.is_set)
            self.assertTrue(app.scanning)
            app.cancel_btn.invoke()
            self.wait(stopped.is_set)
        self.assertIsNone(app.preview)
        self.assertEqual(app.status_label["text"], "扫描已取消")

    def test_editing_filters_mid_scan_reuses_the_inventory(self):
        self.package("图集.zip", partial=True)
        app = self.app
        started, release = threading.Event(), threading.Event()
        original = app.organizer.scan

        def delayed(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        with patch.object(app.organizer, "scan", side_effect=delayed) as mock:
            app.extract_check.invoke()
            self.wait(started.is_set)
            app.selection_buttons["images"].invoke()
            app.categorize_toggle.invoke()
            release.set()
            self.wait()
            mock.assert_called_once()
        self.assertEqual([row.target for row in app.preview.files], [self.output / "封面.png"])

    def test_cancel_after_progress_burst_retains_partial_packages(self):
        for i in range(12):
            self.package(f"{i:02}.zip", partial=True)
        app = self.app
        app.extract_check.invoke()
        app.selection_buttons["images"].invoke()
        self.wait()
        original = app.organizer.execute

        def pause_after_ten(plan, **kwargs):
            publish = kwargs["progress"]

            def progress(event):
                publish(event)
                if event.done == 10:
                    kwargs["cancel_event"].wait(8)

            kwargs["progress"] = progress
            return original(plan, **kwargs)

        with patch.object(app.organizer, "execute", pause_after_ten):
            app.delete_check.invoke()
            app.start_btn.invoke()
            self.wait(lambda: app.progress["value"] == 10)
            self.assertFalse(app.categorize_toggle.enabled)
            app.cancel_btn.invoke()
            self.wait()
        self.assertEqual(len(list(self.source.glob("*.zip"))), 12)
        self.assertEqual(len(list((self.output / "图片").glob("*.png"))), 10)
        self.assertTrue(json.loads(app.last_report.read_text(encoding="utf8"))["cancelled"])
        self.assertFalse(app.delete_var.get())
        self.assertEqual(app.status_label["text"], "整理已取消")
