# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS desktop integration and filesystem aliases. Use temporary data only."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tidyfiles import paths
from tidyfiles.gui_preview import scan, build_preview
from tidyfiles.organizer import Organizer, OrganizerError
from tidyfiles.tasks import task_options


ROOT = Path(__file__).resolve().parents[1]


class MacFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "Source 来源"
        self.source.mkdir()

    def preview(self, destination, policy="rename"):
        options = task_options(dict(version=1, sources=[str(self.source)], destination=str(destination),
                                    flat=True, conflict=policy))
        engine, cancel = Organizer(), threading.Event()
        inventory, path = scan(engine, options, None, cancel)
        return build_preview(engine, options, inventory, path, cancel)

    def test_same_batch_case_and_canonical_equivalents(self):
        for index, name in enumerate(("CAFÉ.txt", "cafe\u0301.TXT", "Café.txt")):
            folder = self.source / str(index)
            folder.mkdir()
            (folder / name).write_bytes(bytes([index]))
        with patch.object(paths, "sys", platform="darwin"), \
             patch.object(paths, "_mac_directory", side_effect=lambda path: path):
            for policy in ("skip", "rename", "overwrite"):
                with self.subTest(policy=policy):
                    destination = self.base / policy
                    view = self.preview(destination, policy)
                    self.assertFalse(destination.exists())
                    self.assertEqual(len(view.conflicts), 2)
                    self.assertEqual(view.writes, 1 if policy == "skip" else 3)
                    result = Organizer().execute(view.plan, conflict=policy, save_report=False)
                    self.assertFalse(result.failed)
                    self.assertEqual(result.copied, view.writes)
                    self.assertEqual([x.target for x in result.outcomes], [x.target for x in view.files])
                    self.assertEqual([x.target.read_bytes() for x in result.outcomes if x.ok],
                                     [bytes([i]) for i in range(view.writes)])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS volume")
    def test_existing_alias_and_exclusion(self):
        alias = self.base / "source 来源"
        if not alias.exists():
            self.skipTest("case-sensitive temporary volume")
        (self.source / "café.txt").write_bytes(b"new")
        output = self.source / "Output"
        output.mkdir()
        (output / "CAFE\u0301.TXT").write_bytes(b"old")
        self.assertEqual(paths.resolve_path(alias / "missing"), self.source / "missing")
        with self.assertRaises(OrganizerError):
            self.preview(alias)
        view = self.preview(alias / "output")
        self.assertEqual([row.action for row in view.files], ["renamed"])
        result = Organizer().execute(view.plan, save_report=False)
        self.assertEqual(result.copied, 1)
        self.assertEqual((output / "CAFE\u0301.TXT").read_bytes(), b"old")
        self.assertEqual(view.files[0].target.read_bytes(), b"new")

    def test_gui_entry_diagnoses_missing_tk(self):
        (self.base / "tkinter.py").write_text("raise ImportError(name='_tkinter')\n", encoding="ascii")
        result = subprocess.run([sys.executable, str(ROOT / "main.py")], cwd=self.base,
                                env=dict(os.environ, PYTHONPATH=str(self.base), PYTHONIOENCODING="utf-8"),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertIn("python3 -m tkinter", result.stderr.decode())
        self.assertNotIn(b"Traceback", result.stderr)

    @unittest.skipIf(os.name == "nt", "requires POSIX shell")
    def test_launcher_without_execute_bit_and_invalid_python(self):
        package = self.base / "桌面 App"
        package.mkdir()
        for name in ("TidyFiles.command", "start.sh"):
            shutil.copyfile(ROOT / name, package / name)
            (package / name).chmod(0o644)
        command = ["/bin/sh", str(package / "TidyFiles.command")]
        env = dict(os.environ, TIDYFILES_PYTHON=str(package / "Python 3"))
        result = subprocess.run(command, cwd=self.base, env=env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"TIDYFILES_PYTHON", result.stderr)
        # Simulate a valid interpreter and verify the absolute entry point.
        interpreter = Path(env["TIDYFILES_PYTHON"])
        interpreter.write_text('#!/bin/sh\n[ "$1" = -c ] || printf %s "$1"\n', encoding="ascii")
        interpreter.chmod(0o755)
        result = subprocess.run(command, cwd=self.base, env=env, capture_output=True, check=True, timeout=10)
        self.assertEqual(result.stdout.decode(), str(package / "main.py"))


class DesktopTests(unittest.TestCase):
    def setUp(self):
        try:
            from tidyfiles import gui
        except ImportError as error:
            if error.name not in {"tkinter", "_tkinter"}:
                raise
            self.skipTest("Tk not installed")
        self.gui = gui

    def test_open_and_dialog_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve() / "结果 & 记录"
            folder.mkdir()
            app = SimpleNamespace(root=Mock(), busy=False, source_var=Mock(), destination_var=Mock())
            app.source_var.get.return_value = str(folder)
            app.destination_var.get.return_value = str(folder / "missing")
            with patch.object(self.gui.filedialog, "askdirectory", return_value="") as dialog:
                self.gui.TidyFilesApp._browse(app, False)
                self.assertEqual(dialog.call_args.kwargs["initialdir"], str(folder))
                app.destination_var.set.assert_not_called()
            with patch.object(self.gui, "sys", platform="darwin"), patch.object(subprocess, "run") as run:
                self.gui.TidyFilesApp._open_path(app, folder)
                run.assert_called_once_with(["/usr/bin/open", str(folder)], check=True)

    def test_scroll(self):
        from tidyfiles.widgets import wheel_units
        event = SimpleNamespace(num="??", delta=1)
        self.assertEqual(wheel_units(event, True), -1)
        event.delta = -2
        self.assertEqual(wheel_units(event, True), 2)
        event.delta = 0
        self.assertEqual(wheel_units(event, True), 0)
        event.num = 4
        self.assertEqual(wheel_units(event, False), -3)
        event.num, event.delta = "??", -120
        self.assertEqual(wheel_units(event, False), 3)

    @unittest.skipUnless(sys.platform == "darwin", "requires Aqua")
    def test_aqua_window(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            root = self.gui.tk.Tk()
            app = self.gui.TidyFilesApp(root)
            root.update()
            self.assertTrue(app.p.aqua)
            self.assertLessEqual(app.p.scale, 1)
            self.assertTrue(app.start_btn.winfo_ismapped())
            for key in ("o", "r", "Return", "w"):
                self.assertTrue(root.bind(f"<Command-{key}>"))
            self.assertTrue(app.source_entry.bind("<Command-Return>"))
            root.tk.call("::tk::mac::Quit")
            folder = Path(home) / "Library/Application Support/TidyFiles"
            self.assertTrue((folder / "settings.json").is_file())
            self.assertEqual(paths.reports_dir(), folder / "reports")
