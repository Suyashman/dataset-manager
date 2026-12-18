#!/usr/bin/env python
"""Finish restructuring datasets/Welding into the app's layout.

    python backend/scripts/convert_welding_dataset.py

The capture export arrived as welding1-dataset/{images,labels}/{train,val}/ (Ultralytics style,
person-only data.yaml with an absolute Linux path). It was hand-moved partway, leaving
Welding/train/{images,labels}/{train,val}/ one level too deep -- the app reads
datasets/<name>/<split>/images directly and doesn't descend into subfolders, so it saw nothing.
This moves the two subfolders up to where the app looks:

    train/images/train -> train/images      train/images/val -> valid/images
    train/labels/train -> train/labels      train/labels/val -> valid/labels

and sets data.yaml to FINAL_DATASET's class table, so annotation ids match it from the first box
and the later merge needs no remap. Only renames directories on one volume; no image or label
is rewritten (existing labels are all class 0 = person, which is person in FINAL_DATASET too).
Refuses to run unless the tree is exactly the expected half-moved shape.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR
from app.services import dataset_service, metadata_service
from app.utils.yaml_io import save_data_yaml

NAME = "Welding"
ROOT = DATASETS_DIR / NAME
CLASSES = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}  # FINAL_DATASET


def subdirs(p: Path) -> set[str]:
    return {c.name for c in p.iterdir() if c.is_dir()}


def main() -> None:
    for kind in ("images", "labels"):
        if subdirs(ROOT / "train" / kind) != {"train", "val"} or any(
                c.is_file() for c in (ROOT / "train" / kind).iterdir()):
            sys.exit(f"train/{kind} isn't the expected {{train,val}}-only shape, refusing to touch it")
    for split in ("valid", "test"):
        if any((ROOT / split).iterdir()):
            sys.exit(f"{split}/ isn't empty, refusing to touch it")

    for kind in ("images", "labels"):
        parent = ROOT / "train" / kind
        os.replace(parent / "val", ROOT / "valid" / kind)
        os.replace(parent / "train", ROOT / f"_tmp_train_{kind}")
        parent.rmdir()  # empty now
        os.replace(ROOT / f"_tmp_train_{kind}", parent)
    for kind in ("images", "labels"):
        (ROOT / "test" / kind).mkdir()

    counts = {}
    for split in ("train", "valid", "test"):
        imgs = {p.stem for p in (ROOT / split / "images").iterdir()}
        lbls = {p.stem for p in (ROOT / split / "labels").iterdir()}
        assert imgs == lbls, f"{split}: {len(imgs ^ lbls)} images/labels don't pair up"
        counts[split] = len(imgs)

    save_data_yaml(ROOT / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        NAME, CLASSES, {"note": "FINAL_DATASET class table; only person (id 0) is annotated so far"})
    metadata_service.update_split_counts(NAME, counts)
    metadata_service.record_history_event(NAME, {
        "event": "converted_to_app_layout",
        "split_counts": counts,
        "classes": {str(k): v for k, v in CLASSES.items()},
        "note": "capture export (Ultralytics images/train, labels/val layout) finished moving into "
                "train|valid|test/{images,labels}; labels untouched (1,421 person boxes, class 0). "
                "Replaced the export's data.yaml (names: {0: person}, absolute Linux path).",
    })
    dataset_service.refresh_cached_summary(NAME)
    print(f"done: {counts}")
    print("classes:", CLASSES)


if __name__ == "__main__":
    main()
