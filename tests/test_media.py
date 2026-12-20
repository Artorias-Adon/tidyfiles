# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the same v1 API as an external agent, using only temporary fixtures."""
import base64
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

from tidyfiles import media
from tidyfiles.gui_preview import build_preview, scan
from tidyfiles.organizer import Organizer
from tidyfiles.tasks import task_from_options, task_options

try:
    from PIL import Image, ImageDraw, features
except ImportError:
    Image = None


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.out = self.root / "旅行 素材", self.root / "归档"
        self.src.mkdir()
        self.task = dict(version=1, sources=[self.src.name], destination=self.out.name, media={})
        search = os.pathsep.join([str(Path(__file__).resolve().parents[1]), os.getenv("PYTHONPATH", "")])
        self.env = dict(os.environ, HOME=str(self.root), APPDATA=str(self.root), XDG_DATA_HOME=str(self.root),
                        PYTHONPATH=search, PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("DISPLAY", None)
        self.env.pop("WAYLAND_DISPLAY", None)
        (self.root / "tkinter.py").write_text("raise AssertionError('Tk imported')", encoding="ascii")

    def call(self, task=None, *flags, code=0):
        command = [sys.executable, "-m", "tidyfiles"]
        if task is None:
            command.extend(("capabilities", "--json"))
        else:
            command.extend(("run", "--config", "-", "--json", "--details", "--progress", *flags))
        result = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True, timeout=30,
                                input=json.dumps(task, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(result.returncode, code, result)
        self.assertEqual(result.stdout.count(b"\n"), 1)
        self.events = [json.loads(line) for line in result.stderr.splitlines()]
        data = json.loads(result.stdout)
        self.assertEqual(data["version"], 1)
        return data

    def test_no_tk_or_optional_components(self):
        (self.root / "PIL.py").write_text("raise ImportError('missing')", encoding="ascii")
        self.env.update(PATH="", ProgramFiles=str(self.root))
        caps = self.call()
        self.assertIn("media", caps["schema"]["properties"])
        self.assertFalse(caps["backends"]["pillow"]["available"])
        for example in caps["media_examples"]:
            task_options(example)
        (self.src / "样本.jpg").write_bytes(b"opaque")
        response = self.call(self.task, "--execute", code=1)
        self.assertEqual(response["issues"][0]["code"], "media_backend_unavailable")
        self.assertIn("Pillow", response["issues"][0]["message"])
        self.assertFalse(self.out.exists())
        del self.task["media"]
        self.call(self.task, "--execute")
        self.assertEqual((self.out / "图片/样本.jpg").read_bytes(), b"opaque")
        with patch("tidyfiles.media._tool", return_value=None):
            with self.assertRaisesRegex(media.Unavailable, "ffprobe"):
                media._video("ffprobe", [], None)

    def test_reject_incompatible_settings_and_round_trip(self):
        for settings in ({"kind": "video"}, {"similar": 1}, {"min_width": -1}, {"convert": "gif"},
                         {"min_width": 10, "max_width": 5}, {"kind": "videos", "similar": True},
                         {"companions": True}, {"exclude": []}, {"extra": False}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                task_options(dict(self.task, media=settings))
        for key in ("extract", "delete_source"):
            with self.assertRaises(ValueError):
                task_options(dict(self.task, **{key: True}))
        opts = task_options(dict(self.task, media=dict(kind="both", codecs=["HEVC"], similar=True,
                                                       exclude=["image.jpg"], companions=True, convert="png")))
        self.assertEqual(task_options(task_from_options(opts)), opts)

    def test_external_queue_selective_archive_filter_move_then_undo(self):
        caps = self.call()
        self.assertTrue({"queue", "undo", "history"}.issubset(caps["operations"]))
        original = self.src / "原稿.txt"
        original.write_bytes(b"keep")
        package = self.src / "资料.zip"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("相片/海岸.jpg", b"sample")
            z.writestr("说明.txt", b"keep package")
        move = dict(version=1, sources=[self.src.name], destination="交付", filters={"extensions": ["txt"]},
                    rename={"prefix": "文稿_", "start": 2}, delete_source=True)
        extract = dict(version=1, sources=[self.src.name], destination=self.out.name, extract=True,
                       archives={"suffixes": [".jpg"]}, delete_source=True)
        queue = dict(version=1, operation="queue", tasks=[extract, move])
        before = sorted(self.root.rglob("*"))
        preview = self.call(queue, "--preview")
        self.assertEqual(preview["summary"]["will_delete"], 1)
        self.assertEqual(self.call(queue, "--execute", code=2)["error"]["code"], "confirmation_required")
        self.assertEqual(sorted(self.root.rglob("*")), before)
        result = self.call(queue, "--execute", "--confirm", preview["plan_id"])
        self.assertEqual([e["index"] for e in self.events if e["event"] == "transfer"], [0, 1])
        self.assertEqual(result["summary"]["verified"], 2)
        target = self.root / "交付/文档/文稿_原稿_002.txt"
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertFalse(original.exists())
        self.assertTrue(package.is_file())
        undo = dict(version=1, operation="undo", run_id=result["run_id"])
        self.assertEqual(self.call(dict(undo, operation="history"))["summary"]["undoable"], 1)
        token = self.call(undo, "--preview")["plan_id"]
        restored = self.call(undo, "--execute", "--confirm", token)
        self.assertEqual(restored["summary"]["restored"], 1)
        self.assertEqual(original.read_bytes(), b"keep")
        self.assertFalse(target.exists())
        self.assertEqual((self.out / "图片/海岸.jpg").read_bytes(), b"sample")

    @unittest.skipUnless(Image, "requires Pillow")
    def test_groups_recommendation_manual_exclusion_thumbnails_and_queue(self):
        large = Image.new("RGB", (960, 640), "#193350")
        ImageDraw.Draw(large).ellipse((32, 128, 520, 590), fill="#fde57c")
        large.save(self.src / "大.png")
        small = self.src / "小.jpg"
        large.resize((240, 160)).save(small, quality=75)
        Image.new("RGB", (200, 200), "red").save(self.src / "不同.png")
        self.task["media"].update(similar=True, thumbnails=True, by_orientation=True)
        preview = self.call(self.task, "--preview")
        self.assertFalse(self.out.exists())
        self.assertEqual(preview["summary"]["similar_groups"], 1)
        self.assertEqual(preview["summary"]["will_write"], 3)
        self.assertEqual(preview["summary"]["will_delete"], 0)
        info = {Path(r["source"]).name: r["media"] for r in preview["details"]}
        self.assertTrue(info["大.png"]["recommended"])
        self.assertFalse(info["小.jpg"]["recommended"])
        self.assertIsNone(info["不同.png"]["similar_group"])
        self.assertTrue(base64.b64decode(info["小.jpg"]["thumbnail_png"]).startswith(b"\x89PNG"))
        self.task["media"]["exclude"] = [str(small)]
        self.call(self.task, "--execute", "--confirm", preview["plan_id"], code=2)
        queue = dict(version=1, operation="queue", tasks=[self.task])
        page = self.call(queue, "--preview", "--limit", "1")
        self.assertTrue(page["truncated"])
        self.assertEqual(page["details"][0]["index"], 0)
        result = self.call(queue, "--execute", "--confirm", page["plan_id"])
        self.assertEqual(result["summary"]["written"], 2)
        self.assertTrue((self.out / "图片/方形/不同.png").is_file())
        self.assertTrue((self.out / "图片/横屏/大.png").is_file())
        self.assertTrue(small.is_file())
        self.assertFalse((self.out / "图片/横屏/小.jpg").exists())

    @unittest.skipUnless(Image, "requires Pillow")
    def test_capture_orientation_filters_formats_and_output_hash(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[36867] = "2025:04:06 03:21:30"
        source = self.src / "照片.png"
        Image.new("RGBA", (160, 90), (200, 100, 60, 0)).save(source, exif=exif)
        original = source.read_bytes()
        for fmt in ("jpg", "png", "webp"):
            if fmt == "webp" and not features.check("webp"):
                continue
            self.task["media"].update(by_date=True, by_orientation=True, convert=fmt,
                                      min_short_edge=90, min_height=160, max_width=90, orientation="portrait")
            self.task.update(filters={"extensions": ["png"]}, rename={"prefix": "收_", "start": 1})
            result = self.call(self.task, "--execute")
            target = self.out / f"图片/2025/04/竖屏/收_照片_001.{fmt}"
            self.assertEqual(result["details"][0]["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertEqual(result["summary"]["verified"], 1)
            with Image.open(target) as out:
                self.assertEqual(out.size, (90, 160))
                self.assertEqual(out.format, media.FORMATS[fmt])
                self.assertNotIn(274, out.getexif())
                if fmt == "jpg":
                    self.assertEqual(out.getpixel((1, 1)), (255, 255, 255))
                else:
                    self.assertEqual(out.getpixel((1, 1))[-1], 0)
            self.assertEqual(self.call(self.task, "--execute")["summary"]["written"], 0)
            self.assertEqual(source.read_bytes(), original)
        self.task["media"]["min_short_edge"] = 91
        self.assertEqual(self.call(self.task)["summary"]["media_filtered"], 1)

    @unittest.skipUnless(Image, "requires Pillow")
    def test_corrupt_exif_never_breaks_progress_protocol(self):
        image = Image.new("RGB", (80, 48))
        image.save(self.src / "坏元数据.jpg", exif=b"Exif\x00\x00II*\x00\x08\x00\x00\x00\x01\x00\x12\x01")
        image.save(self.src / "正常.png")
        result = self.call(self.task, "--execute", code=3)
        self.assertEqual(result["summary"]["written"], 1)
        self.assertEqual(result["issues"][0]["code"], "media_unreadable")
        self.assertIn("media", {event["event"] for event in self.events})

    @unittest.skipUnless(Image, "requires Pillow")
    def test_damaged_animated_and_cancelled_conversion_no_partial_publish(self):
        bad = self.src / "损坏.png"
        bad.write_bytes(b"corrupt")
        frames = [Image.new("RGB", (80, 80), c) for c in ("red", "blue")]
        frames[0].save(self.src / "动画.gif", save_all=True, append_images=frames[1:])
        frames[0].save(self.src / "静态.png")
        self.task.update(sources=[str(self.src)], destination=str(self.out), media={"convert": "jpg"})
        preview = self.call(self.task, code=3)
        self.assertEqual(preview["summary"]["errors"], 2)
        engine, cancel = Organizer(), threading.Event()
        options = task_options(self.task)
        inventory, dest = scan(engine, options, None, cancel)
        view = build_preview(engine, options, inventory, dest, cancel)
        self.assertEqual(len(view.skipped), 2)
        with patch("tidyfiles.organizer.convert", side_effect=lambda *args: cancel.set()):
            result = engine.execute(view.plan, cancel_event=cancel, save_report=False)
        self.assertTrue(result.cancelled)
        self.assertFalse(any(f.is_file() for f in self.out.rglob("*")))
        self.assertEqual(len(list(self.src.iterdir())), 3)
        self.assertEqual(self.call(self.task, "--execute", code=3)["summary"]["written"], 1)

    def test_metadata_rotation_and_unknown_duration(self):
        stream = {"width": 1920, "height": 1080, "codec_name": "h264", "side_data_list": [{"rotation": -90}]}
        source = self.src / "录像.mp4"
        source.write_bytes(b"synthetic")
        options = task_options(dict(self.task, sources=[str(self.src)], destination=str(self.out),
                                    media={"kind": "videos", "orientation": "portrait", "by_date": True}))
        engine, cancel = Organizer(), threading.Event()
        inventory, dest = scan(engine, options, None, cancel)
        with patch("tidyfiles.media._video", return_value=json.dumps({"streams": [stream]}).encode()):
            view = build_preview(engine, options, inventory, dest, cancel)
        info = view.plan.media.items[source]
        self.assertEqual((info.width, info.height), (1080, 1920))
        self.assertIn("日期未知", view.files[0].target.parts)
        self.assertFalse(media.Media(kind="videos", min_seconds=1).matches(info))

    def test_ambiguous_companions_only_follow_a_unique_selected_video(self):
        mp4, mkv, subtitle, cover = [self.src / name for name in
                                     ("日出.mp4", "日出.mkv", "日出.zh.srt", "日出.cover.jpg")]
        for path in (mp4, mkv, subtitle, cover):
            path.write_bytes(path.suffix.encode())
        engine = Organizer()
        inventory = engine.scan(self.src)

        def probe(entry, cancel):
            codec = "h264" if entry.source == mp4 else "hevc"
            return media.Info(entry.source, "videos", entry.size, 160, 90, "", codec)

        def plan(**filters):
            with patch("tidyfiles.media._probe", side_effect=probe):
                return engine.build_plan(inventory, self.out, media=media.Media(
                    kind="both", companions=True, **filters))

        ambiguous = plan()
        self.assertEqual({f.entry.source for f in ambiguous.files}, {mp4, mkv})
        self.assertEqual(set(ambiguous.media.issues), {subtitle, cover})
        self.assertEqual(ambiguous.media.issues[subtitle][0], "ambiguous_companion")
        for selected, expected in [(plan(codecs=("h264",)), mp4), (plan(exclude={mp4}), mkv)]:
            self.assertFalse(selected.media.issues)
            self.assertEqual({f.entry.source for f in selected.files}, {expected, subtitle, cover})
            self.assertEqual(selected.media.items[subtitle].owner, expected)
            self.assertEqual(selected.media.items[cover].owner, expected)
        self.assertFalse(plan(exclude={subtitle, cover}).media.issues)
        self.assertFalse(plan(exclude={mp4, mkv}).files)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
    def test_real_video_and_companions_do_not_duplicate_or_mix(self):
        for directory in ("手机", "相机"):
            root = self.src / directory
            root.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x96:duration=1",
                            "-metadata", "creation_time=2025-05-06T01:02:03Z", "-c:v", "mpeg4", "-threads", "1",
                            str(root / "日出.mp4")], check=True, timeout=15)
            for filename in ("日出.zh-CN.srt", "日出.cover.jpg", "日出片段.srt"):
                (root / filename).write_bytes(directory.encode())
        self.task.update(rename=dict(prefix="记录_", start=1),
                         media=dict(kind="both", min_seconds=1, max_seconds=2, codecs=["mpeg4"], by_date=True,
                                    companions=True, thumbnails=True))
        plan = self.call(self.task)
        self.assertEqual(plan["summary"]["will_write"], 6)
        media_rows = [r["media"] for r in plan["details"] if r["media"]["kind"] == "videos"]
        self.assertEqual(len(media_rows), 2)
        self.assertTrue(all(base64.b64decode(row["thumbnail_png"]).startswith(b"\x89PNG") for row in media_rows))
        self.assertEqual(media_rows[0]["captured"], "2025-05-06")
        self.assertEqual(self.call(self.task, "--execute")["summary"]["written"], 6)
        folders = list((self.out / "视频/2025/05").iterdir())
        self.assertEqual(len(folders), 2)
        for folder in folders:
            video, = folder.glob("*.mp4")
            self.assertEqual(video.with_suffix(".zh-CN.srt").read_bytes(), video.with_suffix(".cover.jpg").read_bytes())
        self.task["media"].update(min_seconds=2)
        self.assertEqual(self.call(self.task)["summary"]["will_write"], 0)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
    def test_ambiguous_subtitle_json_preview_and_execution(self):
        video = self.src / "片段.mp4"
        alternate = video.with_suffix(".mkv")
        subtitle = video.with_suffix(".srt")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=32x32:duration=1",
                        "-c:v", "mpeg4", "-threads", "1", str(video)], check=True, timeout=15)
        shutil.copyfile(video, alternate)
        subtitle.write_bytes(b"subtitles")
        self.task["media"].update(kind="videos", companions=True)
        preview = self.call(self.task, "--preview", code=3)
        self.assertEqual(preview["issues"][0]["code"], "ambiguous_companion")
        self.assertEqual(preview["summary"]["will_write"], 2)
        self.task["media"]["exclude"] = [str(alternate)]
        chosen = self.call(self.task, "--preview")
        self.assertNotEqual(chosen["plan_id"], preview["plan_id"])
        result = self.call(self.task, "--execute", "--confirm", chosen["plan_id"])
        self.assertEqual(result["summary"]["media_excluded"], 1)
        self.assertEqual(result["summary"]["written"], 2)
        companion, = [row for row in result["details"] if row["media"]["kind"] == "companion"]
        self.assertEqual(companion["media"]["owner"], str(video))
        self.assertEqual(Path(companion["target"]).read_bytes(), subtitle.read_bytes())
