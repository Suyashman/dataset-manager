#!/usr/bin/env python
"""Augment only the sparks(2)-containing train images in Fire_Smoke_Sparks, in place.

    python backend/scripts/augment_sparks_class.py [--dry-run]

Sparks is capped at 704 real instances (461 inhouse + 243 public) -- nothing else in the merge
supplies it, unlike fire/smoke which were deliberately let run to ~1500 each (see
build_fire_smoke_sparks.py). Rather than throttling fire/smoke down to match, sparks gets 2
augmented variants (flip, hsv-jitter) per real train image that contains a sparks box, reusing
the app's own per-technique functions from augment_utils.py -- the same code
augmentation_service.augment_dataset() calls, just filtered to a class instead of the whole
train split (that service always augments every train image; there's no per-class mode).
valid/test are never touched, same rule augment_dataset() follows, so evaluation stays honest.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH
from app.services import dataset_service, metadata_service
from app.utils.augment_utils import TECHNIQUES
from app.utils.file_ops import iter_image_files
from app.utils.label_utils import parse_label_file
from app.utils.numbering import zero_pad

NAME = "Fire_Smoke_Sparks"
SPARKS_ID = 0  # data.yaml: names: [sparks, smoke, fire] -- sparks is 0, NOT 2
TECHNIQUE_PREFIXES = {"flip": "SPF", "hsv": "SPH"}  # distinct from any prefix already in use


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    root = DATASETS_DIR / NAME
    images_dir = root / "train" / "images"
    labels_dir = root / "train" / "labels"

    sparks_images = []
    for img in iter_image_files(images_dir):
        label_file = labels_dir / f"{img.stem}.txt"
        if not label_file.exists():
            continue
        if any(b["class_id"] == SPARKS_ID for b in parse_label_file(label_file)):
            sparks_images.append(img)

    print(f"train images containing sparks: {len(sparks_images)}")
    print(f"techniques: {list(TECHNIQUE_PREFIXES)} (1 copy each) -> "
          f"{len(sparks_images) * len(TECHNIQUE_PREFIXES)} new images")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    added = 0
    dropped_boxes = 0
    for tech_name, prefix in TECHNIQUE_PREFIXES.items():
        fn = TECHNIQUES[tech_name]
        for img_file in sparks_images:
            label_file = labels_dir / f"{img_file.stem}.txt"
            number = metadata_service.get_next_number(NAME, prefix, PAD_WIDTH)
            new_stem = f"{prefix}{zero_pad(number)}"
            out_img = images_dir / f"{new_stem}{img_file.suffix.lower()}"
            out_label = labels_dir / f"{new_stem}.txt"
            dropped_boxes += fn(img_file, label_file, out_img, out_label, {})
            added += 1

    metadata_service.update_split_counts(NAME, {"train": added})
    metadata_service.record_history_event(NAME, {
        "event": "augmented_class_subset",
        "class": "sparks",
        "techniques": list(TECHNIQUE_PREFIXES),
        "images_added": added,
        "dropped_boxes": dropped_boxes,
        "note": "sparks is capped at 704 real instances with nothing left to source more of; "
                "augmented instead of throttling fire/smoke down to match it. valid/test untouched.",
    })
    dataset_service.refresh_cached_summary(NAME)
    print(f"\nadded {added} augmented images ({dropped_boxes} boxes dropped by rotation clipping, "
          f"expected 0 here since only flip/hsv are used)")


if __name__ == "__main__":
    main()
