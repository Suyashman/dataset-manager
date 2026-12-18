#!/usr/bin/env python
"""Augment the goggles and welding-shield images of FINAL_DATASET's train split, in place.

    python backend/scripts/augment_goggles_shield.py [--dry-run]
    python backend/scripts/augment_goggles_shield.py --undo

Goggles (5% of boxes, transparent, lighting-sensitive) and welding shield (0.9%) are the rare
classes. Uses the app's own per-technique functions (augment_utils: hsv, blur, rotate) -- the ones
augment_dataset() calls -- but only on images that contain one of the two classes, which
augment_dataset() can't do (it always augments the whole train split). Train only, so valid/test
stay honest. Everything in an augmented image's label is kept (person/hardhat boxes ride along).

Kept deliberately small, to avoid piling up near-duplicates:
  * each source image gets exactly 2 new images: one strong lighting change (hsv) and one of
    blur / small rotation, alternating -> all three techniques used, lighting emphasised.
  * D2 (JohnD_aug) is skipped: it already carries an hsv, blur, noise and rotate copy of every
    original, so more would mean up to 7 near-copies of one photo.
  * blur strength scales with image width (FINAL mixes 640px and 3200px frames; a fixed kernel
    would be invisible on one and destructive on the other).
  * rotation is +-8 degrees: goggle boxes are thin, and an axis-aligned box around a rotated thin
    box gets looser fast (about +20% height at 7 degrees).

Images are processed in a process pool; output numbers are reserved up front in this process
(metadata_service isn't multi-process safe). New files are named AUGH/AUGB/AUGR + 6 digits, so
--undo can remove exactly them. Refuses to run while any exist.
"""
import argparse
import os
import random
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH
from app.utils.augment_utils import TECHNIQUES
from app.utils.numbering import zero_pad

NAME = "FINAL_DATASET"
ROOT = DATASETS_DIR / NAME
SHIELD, GOGGLES = 2, 4
TARGETS = {SHIELD, GOGGLES}
SKIP_PREFIXES = {"D2"}
PREFIX = {"hsv": "AUGH", "blur": "AUGB", "rotate": "AUGR"}
HSV = {"hsv_h": 0.02, "hsv_s": 0.5, "hsv_v": 0.6}   # value x0.4..1.6: dark to bright
ROTATE = {"angle_range": (-8, 8)}


def prefix_of(stem: str) -> str:
    return stem[:-PAD_WIDTH] if stem[-PAD_WIDTH:].isdigit() else "?"


def blur_params(width: int) -> dict:
    lo = max(3, round(width / 640))
    return {"blur_kernel_range": (lo, max(lo + 2, round(width / 320)))}


def _run(task):
    tech, src_img, src_lbl, out_img, out_lbl, params, seed = task
    import cv2
    cv2.setNumThreads(1)  # 8 workers already saturate the CPUs
    random.seed(seed)
    np.random.seed(seed)
    return TECHNIQUES[tech](src_img, src_lbl, out_img, out_lbl, params)


def scan_train():
    img_dir, lbl_dir = ROOT / "train" / "images", ROOT / "train" / "labels"
    files = {os.path.splitext(n)[0]: n for n in os.listdir(img_dir)}
    totals, src_boxes = Counter(), Counter()
    sources, skipped = [], Counter()
    for n in sorted(os.listdir(lbl_dir)):
        stem = n[:-4]
        with open(lbl_dir / n, encoding="utf-8") as f:
            cls = [int(l.split()[0]) for l in f if l.strip()]
        totals.update(cls)
        if not TARGETS & set(cls):
            continue
        if prefix_of(stem) in SKIP_PREFIXES:
            skipped[prefix_of(stem)] += 1
            continue
        sources.append((stem, files[stem]))
        src_boxes.update(cls)
    return totals, sources, src_boxes, skipped


def existing_aug() -> list[Path]:
    return [p for kind in ("images", "labels") for p in (ROOT / "train" / kind).iterdir()
            if p.name.startswith(tuple(PREFIX.values()))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--undo", action="store_true")
    args = ap.parse_args()
    from app.services import dataset_service, metadata_service

    if args.undo:
        gone = existing_aug()
        for p in gone:
            p.unlink()
        n = len(gone) // 2
        metadata_service.update_split_counts(NAME, {"train": -n})
        metadata_service.record_history_event(NAME, {"event": "augmentation_undone", "images_removed": n})
        dataset_service.refresh_cached_summary(NAME)
        print(f"removed {n} augmented images (+ labels)")
        return
    if existing_aug():
        sys.exit("AUGH/AUGB/AUGR files already exist -- run with --undo first")

    totals, sources, src_boxes, skipped = scan_train()
    names = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}
    by_origin = Counter(prefix_of(s) for s, _ in sources)
    n_new = 2 * len(sources)
    print(f"sources (train images with goggles or welding shield): {len(sources)}  by origin: {dict(by_origin)}")
    print(f"skipped, already augmented upstream: {dict(skipped)}")
    print(f"new images: {n_new}  (hsv {len(sources)}, blur {(len(sources) + 1) // 2}, rotate {len(sources) // 2})")
    print(f"train images: {sum(1 for _ in os.listdir(ROOT / 'train' / 'images'))} -> "
          f"{sum(1 for _ in os.listdir(ROOT / 'train' / 'images')) + n_new}")
    print("train boxes before -> after (every box in a source image is copied, so other classes rise too):")
    for c in sorted(names):
        print(f"  {names[c]:<15}{totals[c]:>7} -> {totals[c] + 2 * src_boxes[c]:>7}")
    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    t0 = time.perf_counter()
    counters = {}
    tasks = []
    for i, (stem, fname) in enumerate(sources):
        src_img, src_lbl = ROOT / "train" / "images" / fname, ROOT / "train" / "labels" / f"{stem}.txt"
        with Image.open(src_img) as im:
            width = im.size[0]
        second = ("blur", blur_params(width)) if i % 2 == 0 else ("rotate", ROTATE)
        for tech, params in (("hsv", HSV), second):
            pfx = PREFIX[tech]
            num = metadata_service.get_next_number(NAME, pfx, PAD_WIDTH)
            new_stem = f"{pfx}{zero_pad(num)}"
            tasks.append((tech, src_img, src_lbl,
                          ROOT / "train" / "images" / f"{new_stem}{src_img.suffix.lower()}",
                          ROOT / "train" / "labels" / f"{new_stem}.txt", params, 1000 + len(tasks)))
    print(f"\nnumbers reserved for {len(tasks)} outputs ({time.perf_counter() - t0:.1f}s), augmenting...")

    dropped = 0
    workers = min(8, os.cpu_count() or 1)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for k, d in enumerate(pool.map(_run, tasks, chunksize=8), 1):
            dropped += d
            if k % 300 == 0:
                print(f"  {k}/{len(tasks)} ({time.perf_counter() - t0:.0f}s)")

    added = Counter()
    for t in tasks:
        assert t[3].exists() and t[4].exists(), f"missing output for {t[3].name}"
        added.update(int(l.split()[0]) for l in t[4].read_text(encoding="utf-8").splitlines() if l.strip())
    metadata_service.update_split_counts(NAME, {"train": len(tasks)})
    metadata_service.record_history_event(NAME, {
        "event": "augmented_goggles_shield",
        "sources": len(sources), "images_added": len(tasks),
        "techniques": {t: sum(1 for x in tasks if x[0] == t) for t in PREFIX},
        "boxes_added": {names[c]: n for c, n in sorted(added.items())},
        "boxes_dropped_by_rotation": dropped,
        "note": "train only; D2 (JohnD_aug) skipped as already augmented; files AUGH/AUGB/AUGR*",
    })
    dataset_service.refresh_cached_summary(NAME)
    print(f"\ndone in {time.perf_counter() - t0:.0f}s: {len(tasks)} images added, {dropped} boxes dropped by rotation")
    print("boxes added:", {names[c]: n for c, n in sorted(added.items())})


if __name__ == "__main__":
    main()
