# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with python -m benchmarks.core. Uses only generated temporary files."""

from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

from tidyfiles.organizer import ConflictPolicy, Organizer


def run(root: Path) -> None:
    engine = Organizer()
    tree, names, packages, batch, small = (
        root / folder for folder in ("tree", "names", "packages", "batch", "small")
    )
    for folder in (tree, names, packages, batch, small):
        folder.mkdir()
    for i in range(200):
        directory = tree / str(i // 10) / str(i)
        directory.mkdir(parents=True)
        for j in range(20):
            (directory / f"{i}-{j}.txt").write_bytes(b"x" * 64)
        (batch / f"{i}.txt").write_bytes(b"x" * 4096)
    for i in range(320):
        (names / str(i)).mkdir()
        (names / str(i) / "same.txt").write_text(str(i))
    for i in range(36):
        with ZipFile(packages / f"{i:02}.zip", "w", ZIP_DEFLATED) as archive:
            for j in range(12):
                for suffix in ("jpg", "txt"):
                    archive.writestr(f"album/{j}.{suffix}", bytes([i, j]) * 2048)
    for i in range(8):
        (small / f"{i}.jpg").write_bytes(b"x" * 1024)

    samples = {}

    def measure(label, func, *args, **kwargs):
        start = perf_counter()
        value = func(*args, **kwargs)
        samples.setdefault(label, []).append((perf_counter() - start) * 1000)
        return value

    def preview(plan):
        return list(plan.preview(ConflictPolicy.RENAME))

    def copy(folder, target):
        plan = engine.build_plan(engine.scan(folder), target)
        preview(plan)
        return engine.execute(plan, save_report=False)

    duplicates = engine.scan(names)
    ordinary = engine.scan(batch)
    for index in range(5):
        with TemporaryDirectory(dir=root) as output:
            dest = Path(output)
            scan = measure("scan 4000", engine.scan, tree, exclude=[tree / "out"])
            assert len(scan.files) == 4000 and not scan.issues
            plan = measure("plan 4000", engine.build_plan, scan, dest / "tree")
            lines = measure("preview 4000", preview, plan)
            assert len(lines) == 8000
            plan = engine.build_plan(duplicates, dest / "same", categorized=False)
            lines = measure("preview 320 same", preview, plan)
            assert "same (319).txt" in lines[-1]
            result = measure("copy 320 same", engine.execute, plan, save_report=False)
            assert result.copied == 320 and all(
                str(item.target) in line for item, line in zip(result.outcomes, lines[1::2])
            )
            lines = measure("preview 320 existing", preview, plan)
            assert "same (320).txt" in lines[1] and "same (639).txt" in lines[-1]
            scan = measure("scan 36 ZIP", engine.scan, packages, extract=True)
            plan = measure("plan 432 images", engine.build_plan, scan, dest / "images",
                           extract=True, selected_categories=["images"])
            lines = measure("preview 432 images", preview, plan)
            result = measure("extract 432 images", engine.execute, plan, save_report=False)
            assert result.extracted == 36 and result.total_size == 432 * 4096
            assert len(list((dest / "images").rglob("*.*"))) == 432
            for i, item in enumerate(result.outcomes):
                for j, member in enumerate(item.members):
                    assert member.target.read_bytes() == bytes([i, j]) * 2048
                    assert str(member.target) in lines[14 * i + j + 1]
            plan = engine.build_plan(ordinary, dest / "batch")
            result = measure("copy 200", engine.execute, plan, save_report=False)
            assert result.copied == 200
            result = measure("8 files end to end", copy, small, dest / "small")
            assert result.copied == 8
        print(f"Round {index + 1}", {k: round(v[-1], 2) for k, v in samples.items()}, flush=True)
    for label, times in samples.items():
        print(f"{label:20} {median(times):10.2f} ms")


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        run(Path(work).resolve())
