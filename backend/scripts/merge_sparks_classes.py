#!/usr/bin/env python
"""Merge the 'spark'/'sparks' duplicate classes in datasets/sparks into one.

    python backend/scripts/merge_sparks_classes.py [--dry-run]

This Roboflow public export has 4 classes: fire(0), smoke(1), spark(2), sparks(3) -- 2 and 3 are
the same thing (singular/plural split from source annotation), 8 and 87 instances respectively.
Merges both into a single 'sparks' class (id 2), fire/smoke ids unchanged. In-place edit: only
197 label files across train/valid, no images touched.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR
from app.services import metadata_service
from app.utils.yaml_io import save_data_yaml

NAME = "sparks"
ROOT = DATASETS_DIR / NAME
OLD_TO_NEW = {0: 0, 1: 1, 2: 2, 3: 2}  # fire, smoke, spark->sparks, sparks->sparks
CLASSES = {0: "fire", 1: "smoke", 2: "sparks"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    per_class = {c: 0 for c in CLASSES}
    changed_files = 0
    total_files = 0

    for split in ("train", "valid"):
        lbl_dir = ROOT / split / "labels"
        if not lbl_dir.exists():
            continue
        for name in os.listdir(lbl_dir):
            if not name.endswith(".txt"):
                continue
            total_files += 1
            path = lbl_dir / name
            with open(path, "r", encoding="utf-8") as f:
                lines = [l.strip() for l in f if l.strip()]

            out = []
            changed = False
            for line in lines:
                t = line.split()
                old_cls = int(t[0])
                new_cls = OLD_TO_NEW[old_cls]
                if new_cls != old_cls:
                    changed = True
                out.append(f"{new_cls} {' '.join(t[1:])}")
                per_class[new_cls] += 1

            if changed:
                changed_files += 1
                if not args.dry_run:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("\n".join(out) + ("\n" if out else ""))

    print(f"label files scanned: {total_files}")
    print(f"label files changed (had class 3 -> 2): {changed_files}")
    print(f"final per-class instances: {per_class}")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(ROOT / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        NAME, CLASSES,
        {"note": "'spark' and 'sparks' (ids 2,3) merged into a single 'sparks' class (id 2); "
                 "fire/smoke unchanged"})
    metadata_service.record_history_event(NAME, {
        "event": "merged_duplicate_spark_classes",
        "old_to_new": {str(k): v for k, v in OLD_TO_NEW.items()},
        "classes": {str(k): v for k, v in CLASSES.items()},
        "final_per_class_instances": per_class,
        "note": "source had both 'spark' and 'sparks' as separate classes (singular/plural split "
                "from the Roboflow annotators) -- merged into one 'sparks' class.",
    })
    from app.services import dataset_service
    dataset_service.refresh_cached_summary(NAME)
    print(f"\ndone: {ROOT}")


if __name__ == "__main__":
    main()
