# SPDX-License-Identifier: GPL-3.0-or-later
"""Local media inspection and rendering. No Tk, Pillow or FFmpeg required at startup."""
from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path

from .archives import check_cancel
from .paths import reservation_key, resolve_path
from .rules import subpath

KINDS = {"images": "图片", "videos": "视频", "both": "图片和视频"}
SHAPES = {"landscape": "横屏", "portrait": "竖屏", "square": "方形"}
FORMATS = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}
SUBTITLES = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup", ".nfo"}
COVERS = {".png", ".webp", ".jpg", ".jpeg"}
MAX_PIXELS = 50_000_000


@dataclass(frozen=True, slots=True)
class Media:
    kind: str = "images"
    min_width: int = 0
    min_height: int = 0
    max_width: int = 0
    max_height: int = 0
    min_short_edge: int = 0
    orientation: str = ""
    by_orientation: bool = False
    by_date: bool = False
    similar: bool = False
    convert: str = ""
    min_seconds: int = 0
    max_seconds: int = 0
    codecs: tuple[str, ...] = ()
    companions: bool = False
    thumbnails: bool = False
    exclude: frozenset[Path] = frozenset()

    @classmethod
    def parse(cls, data):
        values = dict(data)
        if "exclude" in values:
            values["exclude"] = frozenset(resolve_path(p) for p in values["exclude"])
        if "codecs" in values:
            values["codecs"] = tuple(c.strip().casefold() for c in values["codecs"])
        return cls(**values)

    def __post_init__(self):
        for lower, upper in ((self.min_width, self.max_width), (self.min_height, self.max_height),
                             (self.min_seconds, self.max_seconds)):
            if upper and lower > upper:
                raise ValueError("媒体筛选的上限不能小于下限")
        if self.kind == "images" and (self.min_seconds or self.max_seconds or self.codecs or self.companions):
            raise ValueError("时长、编码和关联文件需要选中视频")
        if self.kind == "videos" and (self.convert or self.similar):
            raise ValueError("相似分组和格式转换需要选中图片")

    def config(self):
        data = {f.name: getattr(self, f.name) for f in fields(self) if getattr(self, f.name) != f.default}
        if self.exclude:
            data["exclude"] = sorted(map(str, self.exclude))
        if self.codecs:
            data["codecs"] = list(self.codecs)
        return data

    def summary(self):
        labels = [KINDS[self.kind]]
        if self.similar:
            labels.append("相似复核")
        if self.convert:
            labels.append("转 " + self.convert.upper())
        if self.by_date:
            labels.append("拍摄年月")
        if self.by_orientation:
            labels.append("横竖分类")
        if self.companions:
            labels.append("关联归档")
        if self.exclude:
            labels.append(f"忽略 {len(self.exclude)} 项")
        return " · ".join(labels)

    def matches(self, info):
        if (info.width < self.min_width or info.height < self.min_height
                or self.max_width and info.width > self.max_width
                or self.max_height and info.height > self.max_height
                or min(info.width, info.height) < self.min_short_edge
                or self.orientation and info.shape != self.orientation):
            return False
        if info.kind == "videos":
            if self.codecs and info.codec not in self.codecs:
                return False
            if self.min_seconds or self.max_seconds:
                if info.seconds is None or info.seconds < self.min_seconds:
                    return False
                if self.max_seconds and info.seconds > self.max_seconds:
                    return False
        return True


@dataclass(slots=True)
class Info:
    path: Path
    kind: str
    size: int
    width: int
    height: int
    captured: str
    codec: str
    seconds: float | None = None
    signature: int | None = None
    mean: tuple = ()
    group: int = 0
    recommended: bool = False
    convert: str = ""
    folder: Path = Path()
    owner: Path | None = None

    @property
    def shape(self):
        return "landscape" if self.width > self.height else "portrait" if self.width < self.height else "square"

    def details(self):
        if self.owner:
            return dict(kind="companion", owner=str(self.owner))
        return dict(kind=self.kind, width=self.width, height=self.height, orientation=self.shape,
                    captured=self.captured or None, codec=self.codec, seconds=self.seconds,
                    similar_group=self.group or None, recommended=self.recommended, convert=self.convert or None)


@dataclass(slots=True)
class Review:
    options: Media
    items: dict[Path, Info] = field(default_factory=dict)
    issues: dict[Path, tuple[str, str]] = field(default_factory=dict)
    filtered: int = 0
    groups: int = 0
    companions: dict[Path, tuple[Path, ...]] = field(default_factory=dict)
    excluded_companions: int = 0

    def selected(self, path):
        info = self.items.get(path)
        return info is not None and path not in self.options.exclude and info.owner not in self.options.exclude

    def companion_owners(self, path, excluded):
        """Use the same selection for the live gallery and the final plan."""
        return [] if path in excluded else [p for p in self.companions[path] if p not in excluded]


def _tool(name):
    path = shutil.which(name)
    if not path and sys.platform == "darwin":
        for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
            if path := shutil.which(name, path=prefix):
                break
    return path


class Unavailable(OSError):
    pass


def _pillow():
    try:
        from PIL import Image, ImageOps, features
        return Image, ImageOps, features
    except (ImportError, OSError, AttributeError) as exc:
        raise Unavailable("图片需要可用的 Pillow，请安装 tidyfiles[media]") from exc


def backends():
    images = dict(available=False, reason="未安装 Pillow，可安装 tidyfiles[media]", formats=[])
    try:
        spec = importlib.util.find_spec("PIL")
        if spec and spec.submodule_search_locations:
            image, _, features = _pillow()
            formats = [k for k, f in (("jpg", "jpg"), ("png", "zlib"), ("webp", "webp")) if features.check(f)]
            images = dict(available=True, version=image.__version__, formats=formats)
    except (ImportError, OSError, ValueError, AttributeError) as exc:
        images["reason"] = str(exc)
    result = {"pillow": images}
    for name in ("ffprobe", "ffmpeg"):
        result[name] = (dict(available=True) if _tool(name) else
                        dict(available=False, reason=f"未找到 {name}，请安装 FFmpeg 并加入 PATH"))
    return result


def _video(tool, args, cancel):
    exe = _tool(tool)
    if not exe:
        raise Unavailable(f"未找到 {tool}，请安装 FFmpeg 并加入 PATH")
    # Do not follow network URLs or playlist/concat inputs disguised as clips.
    command = [exe, "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist",
               "mov,matroska,webm,avi,mpeg,mpegts,asf,flv,ogg,rm,m4v", *args]
    check_cancel(cancel)
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            until = time.monotonic() + 20
            while True:
                check_cancel(cancel)
                try:
                    data = proc.communicate(timeout=.12)[0]
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > until:
                        raise OSError(f"{tool} 读取超时")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        if proc.returncode or not data:
            raise OSError(f"{tool} 无法读取视频，请检查文件或解码器")
        return data


def _date(value):
    try:
        return datetime.strptime(str(value)[:10].replace(":", "-"), "%Y-%m-%d").date().isoformat()
    except ValueError:
        return ""


def _probe(entry, cancel):
    data = _video("ffprobe", ["-select_streams", "V:0", "-show_entries",
                  "stream=width,height,codec_name,duration:stream_tags=creation_time,rotate:"
                  "stream_side_data=rotation:format=duration:format_tags=creation_time",
                  "-of", "json", "-i", str(entry.source)], cancel)
    meta = json.loads(data)
    streams = meta.get("streams")
    if not streams:
        raise OSError("没有可用的视频轨道")
    stream, container = streams[0], meta.get("format", {})
    width, height = int(stream.get("width", 0)), int(stream.get("height", 0))
    if min(width, height) <= 0:
        raise OSError("视频分辨率未知")
    tags = stream.get("tags", {})
    rotation = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s),
                    tags.get("rotate", 0))
    if int(rotation) % 180 == 90:
        width, height = height, width
    duration = container.get("duration", stream.get("duration"))
    seconds = float(duration) if duration not in (None, "N/A") else None
    captured = _date(tags.get("creation_time")) or _date(container.get("tags", {}).get("creation_time"))
    return Info(entry.source, "videos", entry.size, width, height, captured, stream.get("codec_name", ""),
                seconds if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None)


@contextmanager
def _decode():
    # Decoder warnings, e.g. truncated EXIF, must not leak into agent JSON Lines.
    with warnings.catch_warnings():
        warnings.filterwarnings("error", category=UserWarning, module=r"PIL\.")
        try:
            yield
        except (UserWarning, SyntaxError, ValueError, TypeError, KeyError, IndexError,
                ArithmeticError, EOFError, struct.error) as exc:
            raise OSError(f"图片解码或转换失败：{exc}") from exc


def _open(path):
    image, _, _ = _pillow()
    # Restrict readers to raster formats. Some plugins can launch external tools.
    try:
        image.init()
        raster = ("JPEG", "PNG", "WEBP", "TIFF", "GIF", "BMP", "ICO", "AVIF")
        source = image.open(path, formats=[fmt for fmt in raster if fmt in image.OPEN])
    except (image.DecompressionBombError, image.DecompressionBombWarning) as exc:
        raise OSError("图片像素过多") from exc
    if source.width * source.height > MAX_PIXELS:
        source.close()
        raise OSError("超过图片处理上限 5000 万像素")
    return source


def _rgb(frame):
    image, _, _ = _pillow()
    if "A" in frame.getbands() or "transparency" in frame.info:
        rgba = frame.convert("RGBA")
        result = image.new("RGB", frame.size, "white")
        result.paste(rgba, mask=rgba.getchannel("A"))
        return result
    return frame.convert("RGB")


@_decode()
def _photo(entry, opts):
    image, ops, features = _pillow()
    with _open(entry.source) as source:
        exif = source.getexif()
        original = exif.get_ifd(34665).get(36867) if 34665 in exif else None
        taken = _date(original) or _date(exif.get(36867)) or _date(exif.get(36868))
        w, h = source.size
        if exif.get(274) in (5, 6, 7, 8):
            w, h = h, w
        info = Info(entry.source, "images", entry.size, w, h, taken, source.format.casefold())
        if not opts.matches(info):
            return info
        if opts.convert:
            if getattr(source, "n_frames", 1) > 1:
                raise OSError("多帧图片不转换，以免丢失内容")
            if not features.check({"png": "zlib"}.get(opts.convert, opts.convert)):
                raise Unavailable("Pillow 缺少 " + opts.convert.upper() + " 编码器")
            info.convert = opts.convert
        if opts.similar:
            source.draft("RGB", (128, 128))
            frame = _rgb(ops.exif_transpose(source))
            frame.thumbnail((128, 128), image.Resampling.LANCZOS)
            info.mean = frame.resize((1, 1)).getpixel((0, 0))
            small = frame.convert("L").resize((9, 8), image.Resampling.LANCZOS).tobytes()
            info.signature = sum(1 << (8*y+x) for y in range(8) for x in range(8)
                                 if small[9*y+x] > small[9*y+x+1] + 2)
        return info


def thumbnail(info, pixels=144, cancel=None):
    check_cancel(cancel)
    width, height = (pixels, pixels) if isinstance(pixels, int) else pixels
    if info.kind == "videos":
        return _video("ffmpeg", ["-threads", "1", "-i", str(info.path), "-map", "0:V:0",
                      "-frames:v", "1", "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                      "-threads", "1", "-vcodec", "png", "-f", "image2pipe", "pipe:1"], cancel)
    image, ops, _ = _pillow()
    with _decode(), _open(info.path) as source:
        source.draft("RGB", (width, height))
        frame = ops.exif_transpose(source)
        frame.thumbnail((width, height), image.Resampling.LANCZOS)
        frame = _rgb(frame)
        frame.info.clear()
        buffer = io.BytesIO()
        frame.save(buffer, "PNG")
        return buffer.getvalue()


def convert(path, handle, fmt, cancel):
    image, ops, _ = _pillow()
    with _decode(), _open(path) as source:
        if getattr(source, "n_frames", 1) > 1:
            raise OSError("多帧图片不转换")
        frame = ops.exif_transpose(source)
        if fmt == "jpg":
            frame = _rgb(frame)
        else:
            frame = frame.convert("RGBA" if "A" in frame.getbands() or "transparency" in frame.info else "RGB")
        frame.info.clear()
        check_cancel(cancel)
        frame.save(handle, FORMATS[fmt], quality=92)
        handle.flush()
        handle.seek(0)
        check_cancel(cancel)
        with image.open(handle) as output:
            if output.size != frame.size or output.format != FORMATS[fmt]:
                raise OSError("转换结果与预期不符")
            output.load()


def _group(review, cancel):
    # Seven disjoint bands guarantee at least one match at Hamming distance <= 6.
    # Compare only with representatives, so transitive chains cannot join distant images.
    bands = {}
    anchors = []
    images = (i for i in review.items.values() if i.signature is not None)
    for item in sorted(images, key=lambda i: (-i.width*i.height, -i.size, str(i.path))):
        check_cancel(cancel)
        keys = [(bit, (item.signature >> bit) & 511) for bit in range(0, 63, 9)]
        candidates = set()
        for key in keys:
            candidates.update(bands.get(key, ()))
        for index in sorted(candidates):
            anchor = anchors[index]
            if ((anchor.signature ^ item.signature).bit_count() <= 6
                    and max(abs(a-b) for a, b in zip(anchor.mean, item.mean)) <= 26):
                if not anchor.group:
                    review.groups += 1
                    anchor.group = review.groups
                    anchor.recommended = True
                item.group = anchor.group
                break
        else:
            for key in keys:
                bands.setdefault(key, []).append(len(anchors))
            anchors.append(item)


def _associations(files, cancel):
    videos = {}
    for entry in files:
        check_cancel(cancel)
        if entry.category.key == "videos":
            path = entry.source
            videos.setdefault((path.parent, path.stem.casefold()), []).append(path)
    links = {}
    for entry in files:
        check_cancel(cancel)
        path = entry.source
        suffix, stem = path.suffix.casefold(), path.stem.casefold()
        names = [stem]
        if suffix in SUBTITLES:
            # Prefer an exact match; also allow language and accessibility tags.
            while "." in stem:
                stem, _, tag = stem.rpartition(".")
                if not (tag in {"forced", "default", "sdh", "chs", "cht"}
                        or 2 <= len(tag.split("-")[0]) <= 3 and tag.replace("-", "").isalpha()):
                    break
                names.append(stem)
        elif suffix in COVERS:
            names.extend(stem.removesuffix(tag) for tag in (".cover", ".poster", "-cover", "-poster"))
        else:
            continue
        for name in names:
            if owners := videos.get((path.parent, name)):
                links[path] = owners
                break
    return links


def inspect_media(opts, entries, files, cancel, progress=None):
    review = Review(opts)
    links = _associations(files, cancel) if opts.companions else {}
    folders = set()
    next_update = 0
    for number, entry in enumerate(entries):
        check_cancel(cancel)
        if progress and time.monotonic() >= next_update:
            progress("media", done=number, total=len(entries))
            next_update = time.monotonic() + .15
        path = entry.source
        if path in links or entry.category.key not in (("images", "videos") if opts.kind == "both" else (opts.kind,)):
            continue
        try:
            entry.check_stat(path.lstat())
            if path.resolve() != path:
                raise OSError("源文件路径已变化")
            info = _photo(entry, opts) if entry.category.key == "images" else _probe(entry, cancel)
            if not opts.matches(info):
                review.filtered += 1
                continue
            if opts.by_date:
                info.folder /= info.captured[:7].replace("-", "/") if info.captured else "日期未知"
            if opts.by_orientation:
                info.folder /= SHAPES[info.shape]
            if opts.companions and info.kind == "videos":
                folder = info.folder / subpath(path.stem)
                serial = 1
                while reservation_key(folder) in folders:
                    serial += 1
                    folder = info.folder / subpath(f"{path.stem} ({serial})")
                folders.add(reservation_key(folder))
                info.folder = folder
            review.items[path] = info
        except Unavailable as exc:
            review.issues[path] = ("media_backend_unavailable", str(exc))
        except (OSError, ValueError, KeyError, SyntaxError, OverflowError, TypeError, IndexError) as exc:
            review.issues[path] = ("media_unreadable", f"无法读取或转换媒体：{exc}")
    if links:
        for entry in files:
            check_cancel(cancel)
            path = entry.source
            if path not in links:
                continue
            candidates = tuple(p for p in links[path] if p in review.items)
            if not candidates:
                continue
            review.companions[path] = candidates
            owners = review.companion_owners(path, opts.exclude)
            if not owners:
                review.excluded_companions += 1
            elif len(owners) == 1:
                review.items[path] = Info(path, "companion", entry.size, 0, 0, "", "", owner=owners[0])
            else:
                review.issues[path] = ("ambiguous_companion", "有多个同名视频，已跳过关联文件。请只选一个视频后重新预览。")
    if opts.similar:
        _group(review, cancel)
    if progress:
        progress("media", done=len(entries), total=len(entries))
    return review
