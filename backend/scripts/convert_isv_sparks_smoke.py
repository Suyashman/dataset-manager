#!/usr/bin/env python
"""Convert datasets/isv-inhouse-sparks-smoke from its raw export layout (flat images/+labels/,
no split) into this app's YOLO dataset format (train|valid|test/{images,labels} + data.yaml).

    python backend/scripts/convert_isv_sparks_smoke.py [--dry-run]

Per the export's own README: labels are already correct YOLO boxes, 0=sparks/1=smoke, negatives
are empty .txt files -- nothing to relabel, just restructure. The README explicitly leaves the
split ratio to us ("depends on how you're merging... left to you"); this uses 80/20/0, the same
default the app's own "Split Dataset" UI offers (DatasetDetail.tsx: validPct=20, testPct=0).

Filenames (pos_/neg_camNN_<timestamp>.jpg) are kept as-is rather than renumbered to the app's
{PREFIX}NNNNNN convention -- same call convert_factory_ppe.py made, since the camera+timestamp
is meaningful provenance and renumbering only matters for the merge/import flows.

This is an in-place conversion (source IS the destination): images/labels get moved into
train/valid/test, the old flat images/ and labels/ folders are removed, and so is the exact
duplicate nested isv-inhouse-sparks-smoke/isv-inhouse-sparks-smoke/ folder (confirmed byte-identical
to the outer one via `diff -rq` -- almost certainly a zip-within-zip extraction artifact, not
intentional data).
"""
import argparse
import random
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR
from app.services import metadata_service
from app.utils.yaml_io import save_data_yaml

NAME = "isv-inhouse-sparks-smoke"
ROOT = DATASETS_DIR / NAME
CLASSES = {0: "sparks", 1: "smoke"}
TRAIN_RATIO, VALID_RATIO, TEST_RATIO = 0.8, 0.2, 0.0
SEED = 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    img_dir = ROOT / "images"
    lbl_dir = ROOT / "labels"
    if not img_dir.is_dir() or not lbl_dir.is_dir():
        sys.exit(f"expected {img_dir} and {lbl_dir} to exist")

    stems = sorted(p.stem for p in img_dir.iterdir() if p.suffix.lower() == ".jpg")
    print(f"images found: {len(stems)}")

    missing_labels = [s for s in stems if not (lbl_dir / f"{s}.txt").exists()]
    if missing_labels:
        sys.exit(f"{len(missing_labels)} images have no matching label file, e.g. {missing_labels[:3]}")

    rng = random.Random(SEED)
    rng.shuffle(stems)
    total = len(stems)
    n_train = round(total * TRAIN_RATIO)
    n_valid = round(total * VALID_RATIO)
    split_stems = {
        "train": stems[:n_train],
        "valid": stems[n_train:n_train + n_valid],
        "test": stems[n_train + n_valid:],
    }
    counts = {k: len(v) for k, v in split_stems.items()}
    print(f"split (80/20/0, seed={SEED}): {counts}")

    nested_dup = ROOT / NAME
    dup_note = ""
    if nested_dup.is_dir():
        dup_note = f"; removing duplicate nested folder {nested_dup}"
    print(f"{'would move' if args.dry_run else 'moving'} files into train/valid/test{dup_note}")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    for split, split_list in split_stems.items():
        (ROOT / split / "images").mkdir(parents=True, exist_ok=True)
        (ROOT / split / "labels").mkdir(parents=True, exist_ok=True)
        for stem in split_list:
            shutil.move(str(img_dir / f"{stem}.jpg"), str(ROOT / split / "images" / f"{stem}.jpg"))
            shutil.move(str(lbl_dir / f"{stem}.txt"), str(ROOT / split / "labels" / f"{stem}.txt"))

    img_dir.rmdir()
    lbl_dir.rmdir()
    if nested_dup.is_dir():
        shutil.rmtree(nested_dup)

    save_data_yaml(ROOT / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        NAME, CLASSES,
        {"source": "isv-inhouse-sparks-smoke raw export",
         "note": "already-correct YOLO boxes, 0=sparks/1=smoke; only restructured into train/valid/test"})
    metadata_service.update_split_counts(NAME, counts)
    metadata_service.record_history_event(NAME, {
        "event": "converted_to_yolo_layout",
        "split_ratios": {"train": TRAIN_RATIO, "valid": VALID_RATIO, "test": TEST_RATIO},
        "seed": SEED,
        "split_counts": counts,
        "note": "raw flat images/+labels/ export restructured into train/valid/test/{images,labels}; "
                "labels untouched (already correct boxes per the export's own README). Removed the "
                "exact-duplicate nested isv-inhouse-sparks-smoke/ subfolder as extraction junk.",
    })
    from app.services import dataset_service
    dataset_service.refresh_cached_summary(NAME)
    print(f"\ndone: {ROOT}")


if __name__ == "__main__":
    main()
