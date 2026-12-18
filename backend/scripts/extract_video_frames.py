#!/usr/bin/env python
"""Extract frames from chosen time ranges of a video into a dataset's train split, unannotated.

    python backend/scripts/extract_video_frames.py weld1.mp4 \
        --ranges "5-17,21-23,28-38,54-1:06,1:15-1:18,1:25-1:27" [--step 1] [--prefix WVID] \
        [--dest "13 Welding Combined"]

Ranges are seconds or m:ss, comma-separated, both ends inclusive (a frame at time t is kept if
start <= t <= end, with t = frame_index / fps). Without --ranges the whole video is used. With
--step 1 (default) every frame in a range is kept; a larger step keeps every Nth frame.

Each kept frame is written as {prefix}{6-digit number}.jpg plus an EMPTY .txt (this app's "not
annotated yet" placeholder), numbered by the app's own per-prefix counter, all into train.
Only adds files: existing images and labels in the destination are never touched. Refuses to run
if the destination already holds files with this prefix, so a second run can't silently stack
duplicates. The prefix is letters-only on purpose: one ending in a digit would be ambiguous with a
shorter prefix when the app re-derives counters from filenames.
"""
import argparse
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH
from app.services import dataset_service, metadata_service
from app.utils.numbering import zero_pad


def parse_time(s: str) -> float:
    """'17' -> 17.0, '1:06' -> 66.0"""
    sec = 0.0
    for part in s.strip().split(":"):
        sec = sec * 60 + float(part)
    return sec


def parse_ranges(spec: str) -> list[tuple[float, float]]:
    out = []
    for chunk in spec.split(","):
        if not chunk.strip():
            continue
        start, end = chunk.split("-")
        a, b = parse_time(start), parse_time(end)
        if b < a:
            sys.exit(f"range '{chunk}' ends before it starts")
        out.append((a, b))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--ranges", default=None)
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--prefix", default="WVID")
    ap.add_argument("--dest", default="13 Welding Combined")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.is_file():
        video = DATASETS_DIR / args.video
    if not video.is_file():
        sys.exit(f"video not found: {args.video}")
    root = DATASETS_DIR / args.dest
    img_dir, lbl_dir = root / "train" / "images", root / "train" / "labels"
    if not (root / "data.yaml").exists() or not img_dir.is_dir():
        sys.exit(f"{args.dest} isn't a dataset with a train split")
    if any(p.name.startswith(args.prefix) for p in img_dir.iterdir()):
        sys.exit(f"{args.dest}/train already has '{args.prefix}*' files, refusing to add more")

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        sys.exit(f"could not open {video}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    ranges = parse_ranges(args.ranges) if args.ranges else [(0.0, total / fps + 1)]
    if max(b for _, b in ranges) > total / fps + 0.5:
        sys.exit(f"a range runs past the end of the video ({total / fps:.1f}s long)")
    last_end = max(b for _, b in ranges)

    per_range = [0] * len(ranges)
    saved = idx = 0
    while idx / fps <= last_end:
        t = idx / fps
        hit = next((i for i, (a, b) in enumerate(ranges) if a <= t <= b), None)
        if hit is not None and idx % args.step == 0:
            ok, frame = cap.read()
            if not ok:
                break
            stem = f"{args.prefix}{zero_pad(metadata_service.get_next_number(args.dest, args.prefix, PAD_WIDTH))}"
            if not cv2.imwrite(str(img_dir / f"{stem}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 95]):
                sys.exit(f"failed to write {stem}.jpg (disk full?) after {saved} frames")
            (lbl_dir / f"{stem}.txt").write_text("", encoding="utf-8")
            per_range[hit] += 1
            saved += 1
        elif not cap.grab():
            break
        idx += 1
    cap.release()

    metadata_service.update_split_counts(args.dest, {"train": saved})
    metadata_service.record_history_event(args.dest, {
        "event": "video_frames_extracted",
        "video": video.name,
        "fps": round(fps, 2),
        "ranges_seconds": args.ranges or "whole video",
        "step": args.step,
        "images_added": saved,
        "prefix": args.prefix,
        "note": "unannotated (empty label files), all in train; existing images/labels untouched",
    })
    dataset_service.refresh_cached_summary(args.dest)
    print(f"{video.name} ({fps:.2f} fps): {saved} frames -> {args.dest}/train as {args.prefix}######.jpg")
    for (a, b), n in zip(ranges, per_range):
        print(f"  {a:g}s - {b:g}s: {n} frames")


if __name__ == "__main__":
    main()
