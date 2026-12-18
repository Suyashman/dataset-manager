#!/usr/bin/env python
"""Crop the right side off the weld1 video frames (WVID*) in 13 Welding Combined.

    python backend/scripts/crop_weld_frames.py            # crop
    python backend/scripts/crop_weld_frames.py --restore  # put every original back

A man stands still at the right of the weld1 camera view and would have to be boxed in every
frame. The user chose the crop on a screenshot: the left 387 of 520 px (74.42% of the width, full
height). For these 848 px frames that is the left 631 px; 217 px come off the right. Only files
starting with WVID are touched, in any split; every other image in the dataset is left alone.

Labels are rewritten for the new width (a normalised x/width changes when the image gets narrower):
  * a box lying fully inside the kept strip keeps its position, re-normalised;
  * a box that sticks out is clipped at the new edge if at least half of it stays inside, and is
    dropped otherwise (what is left of a person with 3/4 of them cut off is not a person worth
    labelling, and a clipped sliver would teach the model that slivers are people);
  * boxes entirely in the removed strip are dropped.
y and height do not change. Class ids are untouched.

Originals of every image and label go to 13 Welding Combined/_originals_before_crop/ first (the app
only reads train|valid|test, so it ignores that folder). Refuses to run while it exists, so a
second run cannot crop an already-cropped frame; --restore puts the files back and removes it.
"""
import argparse
import shutil
import sys
from collections import Counter
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, SPLITS
from app.services import dataset_service, metadata_service

NAME = "13 Welding Combined"
ROOT = DATASETS_DIR / NAME
BACKUP = ROOT / "_originals_before_crop"
PREFIX = "WVID"
KEEP_FRACTION = 387 / 520  # from the user's before/after screenshots
MIN_INSIDE = 0.5
CLASS_NAMES = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}


def wvid_files() -> list[tuple[str, Path, Path]]:
    out = []
    for sp in SPLITS:
        for img in sorted((ROOT / sp / "images").iterdir()):
            if img.name.startswith(PREFIX) and img.suffix.lower() == ".jpg":
                out.append((sp, img, ROOT / sp / "labels" / f"{img.stem}.txt"))
    return out


def restore() -> None:
    n = 0
    for f in BACKUP.rglob("*"):
        if f.is_file():
            sp, kind = f.relative_to(BACKUP).parts[:2]
            dst = ROOT / sp / kind / f.name
            if dst.parent.is_dir() and (dst.exists() or kind == "images"):  # skip frames you've since deleted
                shutil.copy2(f, dst)
                n += 1
    shutil.rmtree(BACKUP)
    dataset_service.refresh_cached_summary(NAME)
    print(f"restored {n} files, removed {BACKUP.name}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()
    if args.restore:
        return restore()
    if BACKUP.exists():
        sys.exit(f"{BACKUP.name} exists -- already cropped; run with --restore first")

    files = wvid_files()
    stats = {"kept": Counter(), "clipped": Counter(), "dropped": Counter()}
    widths = Counter()
    for sp, img, lbl in files:
        for kind, src in (("images", img), ("labels", lbl)):
            dst = BACKUP / sp / kind / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        pic = cv2.imread(str(img))
        h, w = pic.shape[:2]
        new_w = round(w * KEEP_FRACTION)
        widths[(w, new_w, h)] += 1

        out_lines = []
        for line in lbl.read_text(encoding="utf-8").splitlines():
            t = line.split()
            if len(t) < 5:
                continue
            c = int(float(t[0]))
            cx, cy, bw, bh = (float(v) for v in t[1:5])
            x1, x2 = (cx - bw / 2) * w, (cx + bw / 2) * w
            inside = max(0.0, min(x2, new_w) - x1)
            if inside / (x2 - x1) < MIN_INSIDE:
                stats["dropped"][c] += 1
                continue
            nx2 = min(x2, new_w)
            stats["clipped" if nx2 < x2 else "kept"][c] += 1
            out_lines.append(f"{c} {(x1 + nx2) / 2 / new_w:.6f} {cy:.6f} {(nx2 - x1) / new_w:.6f} {bh:.6f}")

        cv2.imwrite(str(img), pic[:, :new_w], [cv2.IMWRITE_JPEG_QUALITY, 95])
        lbl.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8")

    print(f"cropped {len(files)} {PREFIX}* images; (old width, new width, height) -> count: {dict(widths)}")
    for k in ("kept", "clipped", "dropped"):
        print(f"  boxes {k}: { {CLASS_NAMES[c]: n for c, n in sorted(stats[k].items())} or 0 }")
    metadata_service.record_history_event(NAME, {
        "event": "cropped_weld_frames",
        "images": len(files),
        "keep_fraction_of_width": round(KEEP_FRACTION, 4),
        "boxes": {k: {CLASS_NAMES[c]: n for c, n in v.items()} for k, v in stats.items()},
        "note": "right side cropped off the weld1 frames (WVID*) to cut out a stationary bystander; "
                "originals in _originals_before_crop/",
    })
    dataset_service.refresh_cached_summary(NAME)


if __name__ == "__main__":
    main()
