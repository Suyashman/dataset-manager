#!/usr/bin/env python
"""Merge the 3 raw welding capture dumps (10, 11, 12) into one YOLO dataset ready to annotate.

    python backend/scripts/merge_welding_10_11_12.py [--dry-run]

None of the 3 sources are in the app's train|valid|test/{images,labels} layout:
  10 Welding Shield Suy      - 62 WhatsApp-exported jpegs, flat folder, no labels at all
  11 Welding Shield Shantu   - 150 phone-camera jpgs, flat folder, no labels at all
  12 Welding Cam 1           - welding4-dataset/images+labels/{train,val}, 44 images already
                               labeled (person/hardhat/goggles), plus 456 orphan label files with
                               no matching image (a live-capture pipeline artifact -- ignored,
                               only images that actually exist are copied)

Destination class table matches FINAL_DATASET exactly, so merging this in later needs no remap:
  0 person, 1 hardhat, 2 welding shield, 3 safety_vest, 4 goggles
12's own goggles(2) is remapped to 4; its person(0)/hardhat(1) are already correct.

10 and 11 have no annotations, so every image gets an EMPTY label file (same convention used
everywhere else in this app: empty means "not annotated / no boxes", never a missing file).
12's real labels are copied and remapped, not discarded.

All of 10/11 go to train (no split info exists for them); 12 keeps its own train/val split. Every
image is renamed to {prefix}{6-digit number} via the app's own numbering (metadata_service),
since 10's WhatsApp filenames (spaces, parentheses) aren't safe dataset filenames and none of the
3 sources' names can be trusted not to collide with each other.
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH
from app.services import dataset_service, metadata_service, yolo_service
from app.utils.file_ops import copy_file_safe, iter_image_files
from app.utils.numbering import zero_pad
from app.utils.yaml_io import save_data_yaml

DEST = "13 Welding Combined"
CLASSES = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}

SRC_10 = DATASETS_DIR / "10 Welding Shield Suy"
SRC_11 = DATASETS_DIR / "11 Welding Shield Shantu" / "Welding Shield"
SRC_12 = DATASETS_DIR / "12 Welding Cam 1" / "welding4-dataset"
SRC_12_REMAP = {0: 0, 1: 1, 2: 4}  # person, hardhat, goggles -> this dataset's ids
SRC_12_SPLIT = {"train": "train", "val": "valid"}


def write_one(prefix: str, split: str, img_path: Path, label_lines: list[str] | None, dry_run: bool) -> None:
    if dry_run:
        return
    number = metadata_service.get_next_number(DEST, prefix, PAD_WIDTH)
    stem = f"{prefix}{zero_pad(number)}"
    dest_root = DATASETS_DIR / DEST / split
    copy_file_safe(img_path, dest_root / "images" / f"{stem}{img_path.suffix.lower()}")
    label_path = dest_root / "labels" / f"{stem}.txt"
    label_path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(label_lines) + "\n" if label_lines else ""
    label_path.write_text(text, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    t0 = time.perf_counter()

    if not args.dry_run:
        yolo_service.ensure_dataset_structure(DEST)

    counts = {"train": 0, "valid": 0, "test": 0}
    per_class = {c: 0 for c in CLASSES}

    unlabeled = [("W10", SRC_10), ("W11", SRC_11)]
    n_by_source = {}
    for prefix, src in unlabeled:
        n = 0
        for img in iter_image_files(src):
            write_one(prefix, "train", img, None, args.dry_run)
            n += 1
        counts["train"] += n
        n_by_source[src.name] = n
        print(f"{src.name}: {n} images, unlabeled (empty .txt)")

    n12 = {"train": 0, "valid": 0}
    for src_split, dest_split in SRC_12_SPLIT.items():
        img_dir = SRC_12 / "images" / src_split
        lbl_dir = SRC_12 / "labels" / src_split
        for img in iter_image_files(img_dir):
            lbl_file = lbl_dir / f"{img.stem}.txt"
            lines = []
            if lbl_file.exists():
                for line in lbl_file.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    t = line.split()
                    old_id = int(float(t[0]))
                    new_id = SRC_12_REMAP[old_id]
                    lines.append(f"{new_id} {' '.join(t[1:])}")
                    per_class[new_id] += 1
            write_one("W12", dest_split, img, lines, args.dry_run)
            n12[dest_split] += 1
        counts[dest_split] += n12[dest_split]
    print(f"12 Welding Cam 1: {n12['train']} train + {n12['valid']} valid images "
          f"(labeled: person={per_class[0]}, hardhat={per_class[1]}, goggles={per_class[4]})")

    print(f"\ntotal: {counts}  (sum={sum(counts.values())})")
    print(f"elapsed: {time.perf_counter() - t0:.1f}s")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(DATASETS_DIR / DEST / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        DEST, CLASSES,
        {"sources": ["10 Welding Shield Suy", "11 Welding Shield Shantu", "12 Welding Cam 1"],
         "note": "class table matches FINAL_DATASET so a later merge needs no remap"})
    metadata_service.update_split_counts(DEST, counts)
    metadata_service.record_history_event(DEST, {
        "event": "built_from_3_raw_welding_sources",
        "sources": {
            "10 Welding Shield Suy": {"images": n_by_source[SRC_10.name], "labeled": False},
            "11 Welding Shield Shantu": {"images": n_by_source[SRC_11.name], "labeled": False},
            "12 Welding Cam 1": {"train": n12["train"], "valid": n12["valid"], "labeled": True,
                                  "class_remap": {"goggles": "2 -> 4"}},
        },
        "classes": {str(k): v for k, v in CLASSES.items()},
        "note": "10/11 had no annotations (empty label files written); 12's existing labels kept "
                "and remapped to this dataset's ids (its 456 orphan labels with no matching image "
                "were left behind, not copied). All of 10/11 placed in train (no split info existed).",
    })
    dataset_service.refresh_cached_summary(DEST)
    print(f"\nwrote {DATASETS_DIR / DEST}")


if __name__ == "__main__":
    main()
