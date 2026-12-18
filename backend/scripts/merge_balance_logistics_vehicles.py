#!/usr/bin/env python
"""Merge car+van into one class in Logistics_Vehicles, and balance it against forklift/truck.

    python backend/scripts/merge_balance_logistics_vehicles.py [--dry-run]

Rationale: car and van boxes look near-identical to a detector and were confusing the model
-- merge them into one class. After merging, car+van (20,700 instances) would still dwarf
forklift (11,004) and truck (7,392), so this also trims the merged class down to roughly the
midpoint of forklift/truck (~9,200) by deleting whole images, removed in equal instance counts
from the car-only and van-only pools.

Images that mix car/van with forklift/truck (575 of them) are left untouched -- deleting those
would also shrink forklift/truck, which nobody asked for. Empty negatives (12,673) and the small
car+van-only pool (479, both classes together, no fork/truck) are left untouched too; only the
plain car_only and van_only pools are candidates for deletion.

New vocabulary: 0=car_van (merged from old car=0 and van=3), 1=forklift, 2=truck.
Since Logistics_Vehicles' label files were already unlinked from Logistics by
fix_logistics_vehicles_labels.py, they're independent now -- safe to edit in place.
Image files are still hardlinked to Logistics; deleting one just drops this directory's link,
the source copy is untouched.
"""
import argparse
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR
from app.services import metadata_service
from app.utils.yaml_io import save_data_yaml

DEST = DATASETS_DIR / "Logistics_Vehicles"
SEED = 0
CAR, FORK, TRUCK, VAN = 0, 1, 2, 3
TARGET_REMOVE_PER_CLASS = 5750  # ~5750 car + ~5750 van instances removed -> merged ~9200
CLASSES = {0: "car_van", 1: "forklift", 2: "truck"}


def lp(p: Path) -> str:
    s = str(p.resolve())
    return s if s.startswith("\\\\?\\") else "\\\\?\\" + s


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # 1. scan every image's label content
    car_only, van_only = [], []  # list of (split, stem, car_count, van_count)
    for split in ("train", "valid", "test"):
        lbl_dir = DEST / split / "labels"
        for name in os.listdir(lbl_dir):
            if not name.endswith(".txt"):
                continue
            classes_present = set()
            c_car = c_van = 0
            with open(lp(lbl_dir / name), "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    c = int(line.split()[0])
                    classes_present.add(c)
                    if c == CAR:
                        c_car += 1
                    elif c == VAN:
                        c_van += 1
            stem = name[:-4]
            if classes_present == {CAR}:
                car_only.append((split, stem, c_car, 0))
            elif classes_present == {VAN}:
                van_only.append((split, stem, 0, c_van))
            # car+van_only, mixed-with-fork/truck, fork/truck-only, and empty images: never candidates

    rng = random.Random(SEED)
    rng.shuffle(car_only)
    rng.shuffle(van_only)

    def pick_removal(pool, target):
        removed = []
        acc = 0
        for item in pool:
            if acc >= target:
                break
            removed.append(item)
            acc += item[2] + item[3]
        return removed, acc

    remove_car, car_removed_inst = pick_removal(car_only, TARGET_REMOVE_PER_CLASS)
    remove_van, van_removed_inst = pick_removal(van_only, TARGET_REMOVE_PER_CLASS)
    to_delete = remove_car + remove_van

    print(f"car_only pool: {len(car_only)} images / candidates removed: {len(remove_car)} "
          f"(car instances removed: {car_removed_inst})")
    print(f"van_only pool: {len(van_only)} images / candidates removed: {len(remove_van)} "
          f"(van instances removed: {van_removed_inst})")
    print(f"total images to delete: {len(to_delete)}")

    # 2. build stem -> image filename map per split (extension unknown up front)
    img_name_by_stem = {}
    for split in ("train", "valid", "test"):
        img_dir = DEST / split / "images"
        m = {}
        for name in os.listdir(img_dir):
            m[Path(name).stem] = name
        img_name_by_stem[split] = m

    if not args.dry_run:
        for split, stem, _, _ in to_delete:
            img_name = img_name_by_stem[split].get(stem)
            if img_name:
                os.remove(lp(DEST / split / "images" / img_name))
            os.remove(lp(DEST / split / "labels" / f"{stem}.txt"))

    # 3. remap class ids on every remaining label file: 3(van) -> 0(car_van); 0,1,2 unchanged
    deleted_stems = {(s, st) for s, st, _, _ in to_delete}
    remap_count = 0
    final_counts = {0: 0, 1: 0, 2: 0}
    empty_after = 0
    kept_images = 0
    for split in ("train", "valid", "test"):
        lbl_dir = DEST / split / "labels"
        for name in os.listdir(lbl_dir):
            if not name.endswith(".txt"):
                continue
            stem = name[:-4]
            if (split, stem) in deleted_stems:
                continue
            kept_images += 1
            path = lbl_dir / name
            with open(lp(path), "r", encoding="utf-8") as f:
                lines = [l.strip() for l in f if l.strip()]
            changed = False
            out = []
            for line in lines:
                t = line.split()
                c = int(t[0])
                if c == VAN:
                    c = 0
                    changed = True
                out.append(f"{c} {' '.join(t[1:])}")
                final_counts[c] += 1
            if not out:
                empty_after += 1
            if changed:
                remap_count += 1
                if not args.dry_run:
                    with open(lp(path), "w", encoding="utf-8") as f:
                        f.write("\n".join(out) + ("\n" if out else ""))

    print(f"\nlabel files remapped (had class 3 -> 0): {remap_count}")
    print(f"images remaining: {kept_images} (of 44028)")
    print(f"final per-class instance counts: {final_counts}")
    print(f"images with zero labels after merge: {empty_after}")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(DEST / "data.yaml", CLASSES)
    metadata_service.update_class_mapping(
        "Logistics_Vehicles", CLASSES,
        {"source": "Logistics_Vehicles (self)",
         "note": "car(0) and van(3) merged into car_van(0); forklift/truck unchanged"})
    metadata_service.record_history_event("Logistics_Vehicles", {
        "event": "merged_car_van_and_balanced",
        "classes": {str(k): v for k, v in CLASSES.items()},
        "images_deleted": len(to_delete),
        "car_instances_removed": car_removed_inst,
        "van_instances_removed": van_removed_inst,
        "final_per_class_instances": final_counts,
        "note": "car+van merged into one class (visually similar, confusing the detector); "
                "then trimmed via deleting whole images from the car-only/van-only pools "
                "(equal instance counts from each) to balance the merged class against "
                "forklift/truck. Images mixing car/van with forklift/truck were left untouched "
                "to avoid shrinking those classes. Source Logistics dataset untouched throughout.",
    })
    from app.services import dataset_service
    dataset_service.refresh_cached_summary("Logistics_Vehicles")
    print("\ndone")


if __name__ == "__main__":
    main()
