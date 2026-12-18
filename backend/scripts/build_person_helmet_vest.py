#!/usr/bin/env python
"""Build Person_Helmet and Person_Vest from FACTORY_PPE_4_INHOUSE_PUBLIC, JohnD Dataset 8, and
Logistics -- one pass per source label file produces candidates for BOTH destination datasets at
once (each source is only scanned once, not once per target).

    python backend/scripts/build_person_helmet_vest.py [--dry-run]

Per source, per class -> unified name:
  FACTORY_PPE_4_INHOUSE_PUBLIC (0=person,1=hardhat,2=welding shield,3=safety_vest):
      0->person, 1->helmet (renamed from 'hardhat'), 3->safety_vest
  JohnD Dataset 8 (0=person,1=helmet,2=safety_vest,3=goggles):
      0->person, 1->helmet, 2->safety_vest
  Logistics (20 classes, only 2 relevant): 10=person->person, 7=helmet->helmet, 13='safety vest'->safety_vest

Only images with at least one wanted-class box survive -- true negatives (no person/helmet/vest
at all, e.g. Logistics' car/fire/forklift-only images) are skipped entirely per instruction, not
copied with an empty label. Each source is scanned exactly once; images/labels are copied
straight into whichever destination(s) they qualify for using the app's own numbering
(metadata_service.get_next_number) and long-path-safe copy (copy_file_safe), same as merge_dataset
uses, since merge_dataset itself doesn't support skipping unwanted-content images.
Each source keeps its own existing train/valid/test split (no resplit).
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH, SPLITS
from app.services import dataset_service, metadata_service, yolo_service
from app.utils.file_ops import copy_file_safe, iter_image_files, longpath
from app.utils.numbering import zero_pad
from app.utils.yaml_io import save_data_yaml

DEST_HELMET = "Person_Helmet"
DEST_VEST = "Person_Vest"

# source dir name -> prefix, and per-target {orig_class_id: unified_name}
SOURCES = {
    "FACTORY_PPE_4_INHOUSE_PUBLIC": {
        "prefix": "F4",
        "helmet_map": {0: "person", 1: "helmet"},
        "vest_map": {0: "person", 3: "safety_vest"},
    },
    "JohnD Dataset 8 - Specs - Approved goggle only": {
        "prefix": "JD",
        "helmet_map": {0: "person", 1: "helmet"},
        "vest_map": {0: "person", 2: "safety_vest"},
    },
    "Logistics": {
        "prefix": "LG",
        "helmet_map": {10: "person", 7: "helmet"},
        "vest_map": {10: "person", 13: "safety_vest"},
    },
}

HELMET_CLASSES = {0: "person", 1: "helmet"}
VEST_CLASSES = {0: "person", 1: "safety_vest"}
HELMET_NAME_TO_ID = {v: k for k, v in HELMET_CLASSES.items()}
VEST_NAME_TO_ID = {v: k for k, v in VEST_CLASSES.items()}


def process_source(name: str, cfg: dict, dry_run: bool, stats: dict) -> None:
    src = DATASETS_DIR / name
    helmet_map = cfg["helmet_map"]
    vest_map = cfg["vest_map"]

    for split in SPLITS:
        images_dir = src / split / "images"
        labels_dir = src / split / "labels"
        if not images_dir.exists():
            continue

        img_by_stem = {img.stem: img for img in iter_image_files(images_dir)}
        for stem, img_path in img_by_stem.items():
            label_path = labels_dir / f"{stem}.txt"
            if not os.path.exists(longpath(label_path)):
                continue
            with open(longpath(label_path), "r", encoding="utf-8", errors="ignore") as f:
                lines = [l.strip() for l in f if l.strip()]

            helmet_out, vest_out = [], []
            for line in lines:
                t = line.split()
                try:
                    cid = int(t[0])
                except ValueError:
                    continue
                if cid in helmet_map:
                    new_id = HELMET_NAME_TO_ID[helmet_map[cid]]
                    helmet_out.append(f"{new_id} {' '.join(t[1:])}")
                if cid in vest_map:
                    new_id = VEST_NAME_TO_ID[vest_map[cid]]
                    vest_out.append(f"{new_id} {' '.join(t[1:])}")

            if helmet_out:
                stats["helmet"][split] += 1
                if not dry_run:
                    write_one(DEST_HELMET, cfg["prefix"], split, img_path, helmet_out)
            if vest_out:
                stats["vest"][split] += 1
                if not dry_run:
                    write_one(DEST_VEST, cfg["prefix"], split, img_path, vest_out)


def write_one(dest_name: str, prefix: str, split: str, img_path: Path, out_lines: list[str]) -> None:
    dest_path = DATASETS_DIR / dest_name
    number = metadata_service.get_next_number(dest_name, prefix, PAD_WIDTH)
    new_stem = f"{prefix}{zero_pad(number)}"
    out_img = dest_path / split / "images" / f"{new_stem}{img_path.suffix.lower()}"
    out_label = dest_path / split / "labels" / f"{new_stem}.txt"
    copy_file_safe(img_path, out_img)
    out_label.parent.mkdir(parents=True, exist_ok=True)
    with open(longpath(out_label), "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    t0 = time.perf_counter()

    if not args.dry_run:
        yolo_service.ensure_dataset_structure(DEST_HELMET)
        yolo_service.ensure_dataset_structure(DEST_VEST)

    stats = {
        "helmet": {"train": 0, "valid": 0, "test": 0},
        "vest": {"train": 0, "valid": 0, "test": 0},
    }
    for name, cfg in SOURCES.items():
        t1 = time.perf_counter()
        process_source(name, cfg, args.dry_run, stats)
        print(f"[{name}] done in {time.perf_counter()-t1:.1f}s -- "
              f"helmet so far: {stats['helmet']}, vest so far: {stats['vest']}")

    print(f"\nPerson_Helmet split counts: {stats['helmet']} total={sum(stats['helmet'].values())}")
    print(f"Person_Vest split counts:   {stats['vest']} total={sum(stats['vest'].values())}")
    print(f"elapsed: {time.perf_counter()-t0:.1f}s")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(DATASETS_DIR / DEST_HELMET / "data.yaml", HELMET_CLASSES)
    save_data_yaml(DATASETS_DIR / DEST_VEST / "data.yaml", VEST_CLASSES)
    for dest_name, cls, target_stats in (
        (DEST_HELMET, HELMET_CLASSES, stats["helmet"]),
        (DEST_VEST, VEST_CLASSES, stats["vest"]),
    ):
        metadata_service.update_class_mapping(
            dest_name, cls,
            {"sources": list(SOURCES.keys()),
             "note": "person + one PPE class only, images with neither dropped (no negatives kept)"})
        metadata_service.update_split_counts(dest_name, target_stats)
        metadata_service.record_history_event(dest_name, {
            "event": "built_from_3_sources_no_negatives",
            "sources": list(SOURCES.keys()),
            "split_counts": target_stats,
            "classes": {str(k): v for k, v in cls.items()},
            "note": "each source scanned once for both Person_Helmet and Person_Vest candidates; "
                    "images with zero boxes in the wanted classes were skipped entirely, not kept "
                    "as empty-label negatives. Original train/valid/test split preserved per source.",
        })
        dataset_service.refresh_cached_summary(dest_name)

    print(f"\nwrote {DATASETS_DIR / DEST_HELMET} and {DATASETS_DIR / DEST_VEST}")


if __name__ == "__main__":
    main()
