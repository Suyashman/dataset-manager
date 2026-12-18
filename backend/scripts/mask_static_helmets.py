#!/usr/bin/env python
"""Hide the two stationary helmets in Welding on 75% of frames, and drop their labels there.

    python backend/scripts/mask_static_helmets.py            # do it
    python backend/scripts/mask_static_helmets.py --restore  # put every changed file back

The right helmet sits in every frame and the left one only in the early frames (covered later).
A thousand near-identical positives let a detector memorise that spot and inflate the hardhat
score on validation. So on 3 of every 4 frames each stationary helmet is inpainted out of the
picture AND every hardhat label on that spot is removed -- removing only the label would teach the
model that a helmet on that shelf is background. Every 4th frame is left alone.

Frames are ordered by filename (= capture time), not by app index: the dataset has since been
cleaned and re-split at random, so app order no longer follows time, and "the first 279" can't be
counted any more. The left helmet's last frame is instead found from the exact box
copy_static_helmet_labels.py appended to those frames.

A hardhat label counts as "the stationary helmet" when its centre lies within one box-size of the
helmet's position (taken from the earliest frame's two hardhat boxes). That catches hand-drawn
boxes that differ a little from the copied ones -- including the duplicate a hand-drawn box and a
copied box made on the same helmet -- while real workers' hardhats are far from that spot. On the
untouched frames only such duplicates are collapsed to one label (the hand-drawn one).

The fill is cv2.inpaint over the union of the matched boxes scaled by PAD, not a black rectangle
(a conspicuous high-contrast patch the model never sees at inference time).

Every changed image/label is first copied to Welding/_originals_before_helmet_mask/ (ignored by
the app). Refuses to run while that folder exists; --restore puts the files back and removes it.
"""
import argparse
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, SPLITS
from app.services import dataset_service, metadata_service
from app.utils.file_ops import iter_image_files

NAME = "Welding"
ROOT = DATASETS_DIR / NAME
BACKUP = ROOT / "_originals_before_helmet_mask"
HARDHAT = 1
KEEP_EVERY = 4  # every 4th frame in time order stays untouched (25%)
PAD = 1.4       # inpaint area = matched box scaled by this
REGION = 2.0    # a label is "the stationary helmet" if its centre is within REGION*box of the spot
# what copy_static_helmet_labels.py appended (frame 1's boxes as first drawn)
LEFT_EXACT = "1 0.335518 0.238928 0.057667 0.076923"
RIGHT_EXACT = "1 0.876802 0.206294 0.052425 0.095571"


def frames_by_time() -> list[tuple[str, str, Path]]:
    return sorted(((img.stem, sp, img) for sp in SPLITS for img in iter_image_files(ROOT / sp / "images")),
                  key=lambda t: t[0])


def label_path(sp: str, stem: str) -> Path:
    return ROOT / sp / "labels" / f"{stem}.txt"


def read_lines(p: Path) -> list[str]:
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def cls(line: str) -> int:
    return int(float(line.split()[0]))


def box(line: str) -> list[float]:
    return [float(v) for v in line.split()[1:5]]


def on_spot(b: list[float], t: list[float]) -> bool:
    return abs(b[0] - t[0]) <= t[2] * REGION / 2 and abs(b[1] - t[1]) <= t[3] * REGION / 2


def restore() -> None:
    where = {stem: sp for stem, sp, _ in frames_by_time()}
    n = 0
    for f in BACKUP.rglob("*"):
        if f.is_file() and f.stem in where:  # skip anything you've since deleted
            shutil.copy2(f, ROOT / where[f.stem] / f.parent.name / f.name)
            n += 1
    shutil.rmtree(BACKUP)
    dataset_service.refresh_cached_summary(NAME)
    print(f"restored {n} files, removed {BACKUP.name}")


def backup(sp: str, kind: str, src: Path) -> None:
    dst = BACKUP / sp / kind / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(src, dst)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()
    if args.restore:
        return restore()
    if BACKUP.exists():
        sys.exit(f"{BACKUP.name} exists -- run with --restore first")

    frames = frames_by_time()
    stem0, sp0, _ = frames[0]
    spots = sorted((box(ln) for ln in read_lines(label_path(sp0, stem0)) if cls(ln) == HARDHAT),
                   key=lambda b: b[0])
    assert len(spots) == 2, f"expected 2 hardhat boxes on the earliest frame ({stem0}), found {len(spots)}"
    left_spot, right_spot = spots
    left_last = max((stem for stem, sp, _ in frames if LEFT_EXACT in read_lines(label_path(sp, stem))), default=None)
    assert left_last, "no frame carries the copied left-helmet box; can't tell where the left helmet ends"
    print(f"{len(frames)} frames, earliest {stem0}, left helmet visible up to {left_last}")

    masked = dupes = 0
    removed = {"right": 0, "left": 0}
    for i, (stem, sp, img) in enumerate(frames):
        lbl = label_path(sp, stem)
        lines = read_lines(lbl)
        spots_here = [("right", right_spot)] + ([("left", left_spot)] if stem <= left_last else [])
        hits = {name: [li for li, ln in enumerate(lines) if cls(ln) == HARDHAT and on_spot(box(ln), t)]
                for name, t in spots_here}

        if i % KEEP_EVERY == 0:  # untouched picture; only collapse duplicate labels on one helmet
            drop = set()
            for idxs in hits.values():
                if len(idxs) > 1:
                    keep = next((li for li in idxs if lines[li] not in (LEFT_EXACT, RIGHT_EXACT)), idxs[0])
                    drop |= {li for li in idxs if li != keep}
            if drop:
                backup(sp, "labels", lbl)
                keep_lines = [ln for li, ln in enumerate(lines) if li not in drop]
                lbl.write_text("\n".join(keep_lines) + ("\n" if keep_lines else ""), encoding="utf-8")
                dupes += len(drop)
            continue

        drop = {li for idxs in hits.values() for li in idxs}
        if not drop:
            continue
        backup(sp, "images", img)
        backup(sp, "labels", lbl)
        pic = cv2.imread(str(img))
        h, w = pic.shape[:2]
        mask = np.zeros((h, w), np.uint8)
        for li in drop:
            cx, cy, bw, bh = box(lines[li])
            x1, x2 = int(max(0, (cx - bw * PAD / 2) * w)), int(min(w, (cx + bw * PAD / 2) * w))
            y1, y2 = int(max(0, (cy - bh * PAD / 2) * h)), int(min(h, (cy + bh * PAD / 2) * h))
            mask[y1:y2, x1:x2] = 255
        cv2.imwrite(str(img), cv2.inpaint(pic, mask, 3, cv2.INPAINT_TELEA), [cv2.IMWRITE_JPEG_QUALITY, 95])
        keep_lines = [ln for li, ln in enumerate(lines) if li not in drop]
        lbl.write_text("\n".join(keep_lines) + ("\n" if keep_lines else ""), encoding="utf-8")
        for name, idxs in hits.items():
            removed[name] += len(idxs)
        masked += 1

        # nothing hardhat may be left on a spot we just painted over
        left_over = [ln for ln in read_lines(lbl) if cls(ln) == HARDHAT
                     and any(on_spot(box(ln), t) for _, t in spots_here)]
        assert not left_over, f"{stem}: label still on a masked helmet: {left_over}"

    kept = len(frames) - masked
    print(f"masked (picture + labels): {masked}   untouched pictures: {kept}   "
          f"duplicate labels collapsed on untouched frames: {dupes}")
    print(f"helmet labels removed -> right: {removed['right']}, left: {removed['left']}")
    metadata_service.record_history_event(NAME, {
        "event": "masked_static_helmets",
        "frames_masked": masked, "frames_untouched": kept,
        "labels_removed": removed, "duplicates_collapsed": dupes,
        "note": "stationary helmets inpainted out and unlabeled on 3 of every 4 frames (by capture time); "
                "originals in _originals_before_helmet_mask/",
    })
    dataset_service.refresh_cached_summary(NAME)


if __name__ == "__main__":
    main()
