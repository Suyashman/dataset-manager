#!/usr/bin/env python
"""Renumber/rename the JohnD Dataset 8 _aug classes to match FACTORY_PPE_4_INHOUSE_PUBLIC.

    python backend/scripts/align_johnd_aug_classes.py [--dry-run]

So a manual merge in the app needs no remapping in either direction: the shared classes end up
with identical ids AND names (the app unifies classes by exact name, so 'helmet' vs 'hardhat'
would otherwise become two separate classes).

    JohnD_aug before                 after (FACTORY_4's ids, goggles appended)
    0 person                         0 person
    1 helmet                         1 hardhat          (rename only)
    2 safety_vest                    3 safety_vest      (was 2)
    3 goggles                        4 goggles          (was 3)
    4 welding shield (0 instances)   2 welding shield   (was 4)

FACTORY_4 itself is not touched. Refuses to run twice (a second remap would corrupt the labels).
Each changed label is written to a temp file and os.replace()d over the original, which never
writes through a shared inode.
"""
import argparse
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, SPLITS
from app.services import dataset_service, metadata_service
from app.utils.yaml_io import load_data_yaml, save_data_yaml

NAME = "JohnD Dataset 8 - Specs - Approved goggle only_aug"
ROOT = DATASETS_DIR / NAME
OLD = {0: "person", 1: "helmet", 2: "safety_vest", 3: "goggles", 4: "welding shield"}
NEW = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}
OLD_TO_NEW = {0: 0, 1: 1, 2: 3, 3: 4, 4: 2}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    current = load_data_yaml(ROOT / "data.yaml")["classes"]
    if current == NEW:
        sys.exit("already aligned, nothing to do")
    if current != OLD:
        sys.exit(f"unexpected class table, refusing to remap: {current}")

    old_counts, new_counts = Counter(), Counter()
    changed_files = total_files = 0

    for split in SPLITS:
        lbl_dir = ROOT / split / "labels"
        if not lbl_dir.exists():
            continue
        for name in os.listdir(lbl_dir):
            if not name.endswith(".txt"):
                continue
            total_files += 1
            path = lbl_dir / name
            out, changed = [], False
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                t = line.split()
                old_id = int(float(t[0]))
                new_id = OLD_TO_NEW[old_id]  # KeyError on an unknown id = abort, never guess
                old_counts[old_id] += 1
                new_counts[new_id] += 1
                changed |= new_id != old_id
                out.append(f"{new_id} {' '.join(t[1:])}")
            if changed:
                changed_files += 1
                if not args.dry_run:
                    tmp = path.with_suffix(".txt.tmp")
                    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
                    os.replace(tmp, path)

    print(f"label files: {total_files}, rewritten: {changed_files}")
    print("instances before (old ids):", {OLD[k]: v for k, v in sorted(old_counts.items())})
    print("instances after  (new ids):", {NEW[k]: v for k, v in sorted(new_counts.items())})
    assert sum(old_counts.values()) == sum(new_counts.values())
    for o, n in OLD_TO_NEW.items():
        assert old_counts[o] == new_counts[n], f"{OLD[o]} count changed in remap"

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    save_data_yaml(ROOT / "data.yaml", NEW)
    metadata_service.update_class_mapping(
        NAME, NEW,
        {"note": "aligned to FACTORY_PPE_4_INHOUSE_PUBLIC ids; helmet renamed hardhat",
         "old_to_new": {OLD[o]: NEW[n] for o, n in OLD_TO_NEW.items()}})
    metadata_service.record_history_event(NAME, {
        "event": "classes_aligned_to_factory_ppe_4",
        "old": {str(k): v for k, v in OLD.items()},
        "new": {str(k): v for k, v in NEW.items()},
        "label_files_rewritten": changed_files,
        "note": "helmet->hardhat and ids renumbered so a merge with FACTORY_PPE_4_INHOUSE_PUBLIC "
                "needs no class remapping in either direction.",
    })
    dataset_service.refresh_cached_summary(NAME)

    # read everything back: the remap is only correct if what's on disk agrees with what we counted
    check = Counter()
    for split in SPLITS:
        lbl_dir = ROOT / split / "labels"
        for name in os.listdir(lbl_dir):
            for line in (lbl_dir / name).read_text(encoding="utf-8").splitlines():
                if line.strip():
                    check[int(line.split()[0])] += 1
    assert check == new_counts, f"on-disk counts {dict(check)} != expected {dict(new_counts)}"
    print("\nverified on disk:", {NEW[k]: v for k, v in sorted(check.items())})
    print("data.yaml:", load_data_yaml(ROOT / "data.yaml")["classes"])


if __name__ == "__main__":
    main()
