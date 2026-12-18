#!/usr/bin/env python
"""Build Logistics_Smoke_Fire: a subsample of Logistics (94,724 images, 20 classes) containing
only fire and smoke.

    python backend/scripts/clone_logistics_smoke_fire.py [--dry-run]

Unlike clone_logistics_vehicles.py's first pass, this filters at BOTH the image level (keep only
images that have fire and/or smoke, plus a fraction of negatives) AND the label level (strip every
kept label down to only fire/smoke, remapped to a fresh 0/1 vocabulary) in one pass -- no separate
fix-up script needed this time.

New vocabulary: 0=fire, 1=smoke (renumbered from Logistics' own ids 3, 14).
Negatives default to the same 20% convention used for Logistics_Vehicles.

Long paths: same \\\\?\\ extended-length prefix handling as clone_logistics_vehicles.py -- Roboflow's
auto-generated filenames exceed Windows' 260-char MAX_PATH on a meaningful fraction of files.
"""
import argparse
import os
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR
from app.services import metadata_service
from app.utils.yaml_io import save_data_yaml

SOURCE = DATASETS_DIR / "Logistics"
DEST_NAME = "Logistics_Smoke_Fire"
OLD_TO_NEW = {3: 0, 14: 1}  # fire, smoke
CLASSES = {0: "fire", 1: "smoke"}
NEG_FRACTION = 0.20
SEED = 0


def longpath(p: Path) -> str:
    s = str(p.resolve())
    return s if s.startswith("\\\\?\\") else "\\\\?\\" + s


def link_or_copy_image(src: Path, dst: Path) -> None:
    src_lp, dst_lp = longpath(src), longpath(dst)
    if os.path.exists(dst_lp):
        return
    try:
        os.link(src_lp, dst_lp)
    except OSError:
        shutil.copy2(src_lp, dst_lp)


def scan_split(split: str) -> tuple[list[tuple[str, list[str]]], list[str]]:
    """One pass over a split's labels. Returns (positives=[(stem, filtered_lines)], negative_stems)."""
    lbl_dir = SOURCE / split / "labels"
    pos, neg = [], []
    for name in os.listdir(lbl_dir):
        if not name.endswith(".txt"):
            continue
        stem = name[:-4]
        out_lines = []
        with open(longpath(lbl_dir / name), "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                t = line.split()
                try:
                    old_cls = int(t[0])
                except ValueError:
                    continue
                if old_cls in OLD_TO_NEW:
                    out_lines.append(f"{OLD_TO_NEW[old_cls]} {' '.join(t[1:])}")
        if out_lines:
            pos.append((stem, out_lines))
        else:
            neg.append(stem)
    return pos, neg


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not (SOURCE / "data.yaml").exists():
        sys.exit(f"source not found: {SOURCE}")

    dest = DATASETS_DIR / DEST_NAME
    rng = random.Random(SEED)

    total_counts = {"train": 0, "valid": 0, "test": 0}
    per_class = {0: 0, 1: 0}
    t0 = time.perf_counter()

    for split in ("train", "valid", "test"):
        img_dir = SOURCE / split / "images"
        if not img_dir.exists():
            continue
        print(f"[{split}] scanning labels...")
        pos, neg = scan_split(split)
        n_keep_neg = round(len(neg) * NEG_FRACTION)
        kept_neg = rng.sample(neg, n_keep_neg) if n_keep_neg < len(neg) else neg
        print(f"[{split}] positive={len(pos)} negative_available={len(neg)} "
              f"negative_kept={len(kept_neg)} total_kept={len(pos) + len(kept_neg)}")
        total_counts[split] = len(pos) + len(kept_neg)
        for _, lines in pos:
            for line in lines:
                per_class[int(line.split()[0])] += 1

        if args.dry_run:
            continue

        (dest / split / "images").mkdir(parents=True, exist_ok=True)
        (dest / split / "labels").mkdir(parents=True, exist_ok=True)
        lbl_dir = SOURCE / split / "labels"

        for i, (stem, lines) in enumerate(pos, 1):
            img_src = img_dir / f"{stem}.jpg"
            link_or_copy_image(img_src, dest / split / "images" / f"{stem}.jpg")
            with open(longpath(dest / split / "labels" / f"{stem}.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            if i % 2000 == 0:
                print(f"[{split}] wrote positives {i}/{len(pos)}")

        for i, stem in enumerate(kept_neg, 1):
            img_src = img_dir / f"{stem}.jpg"
            link_or_copy_image(img_src, dest / split / "images" / f"{stem}.jpg")
            # true negative: empty label file, nothing to copy/link
            open(longpath(dest / split / "labels" / f"{stem}.txt"), "w", encoding="utf-8").close()
            if i % 2000 == 0:
                print(f"[{split}] wrote negatives {i}/{len(kept_neg)}")

    print(f"\ntotal kept: {total_counts}  (sum={sum(total_counts.values())})")
    print(f"per-class instances: {per_class}")
    print(f"elapsed: {time.perf_counter()-t0:.1f}s")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(dest / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        DEST_NAME, CLASSES,
        {"source": "Logistics",
         "original_mapping": {"3": "fire", "14": "smoke"},
         "note": "filtered to images with fire and/or smoke, labels stripped to only these 2 classes"})
    metadata_service.update_split_counts(DEST_NAME, total_counts)
    metadata_service.record_history_event(DEST_NAME, {
        "event": "cloned_subsample_filtered",
        "source": "Logistics",
        "old_to_new": {str(k): v for k, v in OLD_TO_NEW.items()},
        "classes": {str(k): v for k, v in CLASSES.items()},
        "negative_fraction_kept": NEG_FRACTION,
        "seed": SEED,
        "split_counts": total_counts,
        "per_class_instances": per_class,
        "note": "every image with fire and/or smoke kept, labels stripped to only fire/smoke "
                f"(all other 18 classes dropped); negatives are a random {NEG_FRACTION:.0%} sample "
                f"per split, seed={SEED}. Source Logistics dataset untouched (images hardlinked, "
                "labels written fresh, never edited in place).",
    })
    from app.services import dataset_service
    dataset_service.refresh_cached_summary(DEST_NAME)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
