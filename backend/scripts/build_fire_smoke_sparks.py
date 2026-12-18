#!/usr/bin/env python
"""Build Fire_Smoke_Sparks by merging 3 sources, using the app's own merge_dataset().

    python backend/scripts/build_fire_smoke_sparks.py [--dry-run]

Sources -> unified classes (fire=0, smoke=1, sparks=2):
  - isv-inhouse-sparks-smoke: ALL 901 images (sparks=461 inst, smoke=51 inst, 438 negatives).
    Its class 0 ("sparks", renamed from a fire-detector's own "fire" class) maps to sparks, not
    fire -- matches the export's own README ("sparks and smoke as two separate labels").
  - sparks (public, already merged spark+sparks): ALL 197 images (fire=15, smoke=80, sparks=243).
  - Logistics: SAMPLED. Logistics has 28,712 fire + 15,251 smoke instances but 0 sparks. Sparks
    is hard-capped at inhouse+public's 704 instances (nothing else supplies it) and stays there
    per instruction; fire/smoke are deliberately let run ~2x that, ~1500 each, then sparks gets
    augmented separately to close the gap rather than throttling fire/smoke down to match it.

    v1 bug (fixed here): images with both fire+smoke were taken in full unconditionally before
    checking targets, on the assumption that pool would be small like the vehicles job's
    car/truck overlap. It wasn't -- 3,646 images, 8,387 fire + 6,726 smoke instances, blowing
    past the original 700 target before the fire-only/smoke-only sampling even ran. Fixed by
    pooling both+fire_only+smoke_only together, shuffling once, and greedily adding from that
    single pool while EITHER target is still unmet -- no subpool is ever taken unconditionally.
    Negatives: target an overall ~30% negative fraction for the final dataset; inhouse already
    supplies 438, so Logistics tops that up to hit the target (also seeded sample).

Mechanics: the Logistics subset is written to a staging folder (`source_root`, outside datasets/,
Logistics is merge_dataset()'s standard 'staged import' path -- see its own docstring), then all
3 sources go through the same merge_dataset() the rest of this app uses for imports, each with a
class_filter that renames/keeps only the classes we want. Final dataset gets resplit 80/20/0 (the
app's own default) since sources arrive with mismatched splits.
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
from app.services import dataset_service
from app.services.merge_service import merge_dataset
from app.utils.yaml_io import save_data_yaml

DEST = "Fire_Smoke_Sparks"
LOGISTICS = DATASETS_DIR / "Logistics"
FIRE_ID, SMOKE_ID = 3, 14  # Logistics' own ids
STAGE_ROOT = Path(r"C:\Users\SUYASH~1.SUN\AppData\Local\Temp\claude\c--Users-suyash-sunam-Documents-Sparkline-Projects-Dataset-Manager\d1f34795-8cbc-49d1-aed0-a9bbf708668e\scratchpad")
STAGE_NAME = "logistics_firesmoke_stage"

LOGISTICS_FIRE_TARGET = 1485    # + public's 15 fire => ~1500
LOGISTICS_SMOKE_TARGET = 1369   # + inhouse(51)+public(80)=131 smoke => ~1500
NEG_FRACTION = 0.30
SEED = 0

INHOUSE_NEG = 438
INHOUSE_POS = 463
PUBLIC_TOTAL = 197


def longpath(p: Path) -> str:
    s = str(p.resolve())
    return s if s.startswith("\\\\?\\") else "\\\\?\\" + s


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    t0 = time.perf_counter()

    # 1. classify every Logistics image
    both, fire_only, smoke_only, neg = [], [], [], []
    for split in ("train", "valid", "test"):
        lbl_dir = LOGISTICS / split / "labels"
        for name in os.listdir(lbl_dir):
            if not name.endswith(".txt"):
                continue
            stem = name[:-4]
            c_fire = c_smoke = 0
            with open(longpath(lbl_dir / name), "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    c = int(line.split()[0])
                    if c == FIRE_ID:
                        c_fire += 1
                    elif c == SMOKE_ID:
                        c_smoke += 1
            if c_fire and c_smoke:
                both.append((split, stem, c_fire, c_smoke))
            elif c_fire:
                fire_only.append((split, stem, c_fire, 0))
            elif c_smoke:
                smoke_only.append((split, stem, 0, c_smoke))
            else:
                neg.append((split, stem))

    both_fire = sum(x[2] for x in both)
    both_smoke = sum(x[3] for x in both)
    rng = random.Random(SEED)

    # Single shuffled pool, not 3 separate ones -- stop only once BOTH targets are met, so no
    # subpool (especially 'both', which turned out to be huge) is ever taken unconditionally.
    combined = both + fire_only + smoke_only
    rng.shuffle(combined)
    logistics_pos, fire_acc, smoke_acc = [], 0, 0
    for item in combined:
        if fire_acc >= LOGISTICS_FIRE_TARGET and smoke_acc >= LOGISTICS_SMOKE_TARGET:
            break
        logistics_pos.append(item)
        fire_acc += item[2]
        smoke_acc += item[3]
    got_fire, got_smoke = fire_acc, smoke_acc

    logistics_pos_count = len(logistics_pos)
    total_pos = INHOUSE_POS + PUBLIC_TOTAL + logistics_pos_count

    target_total_neg = round(NEG_FRACTION / (1 - NEG_FRACTION) * total_pos)
    logistics_neg_needed = max(0, target_total_neg - INHOUSE_NEG)
    rng.shuffle(neg)
    pick_neg = neg[:logistics_neg_needed]

    total_neg = INHOUSE_NEG + len(pick_neg)
    grand_total = total_pos + total_neg

    print(f"Logistics both fire+smoke images available: {len(both)} (fire={both_fire}, smoke={both_smoke})")
    print(f"Logistics pool: both={len(both)} fire_only={len(fire_only)} smoke_only={len(smoke_only)}")
    print(f"Logistics positives selected: {logistics_pos_count} (fire inst={got_fire}, smoke inst={got_smoke})")
    print(f"Logistics negatives available: {len(neg)}, picked: {len(pick_neg)}")
    print(f"\nfinal fire instances (approx): {got_fire + 15}")
    print(f"final smoke instances (approx): {got_smoke + 51 + 80}")
    print(f"final sparks instances (fixed): {461 + 243}")
    print(f"total images: {grand_total}  (pos={total_pos}, neg={total_neg}, neg_frac={total_neg/grand_total:.1%})")
    print(f"scan elapsed: {time.perf_counter()-t0:.1f}s")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    # 2. write Logistics staging subset: filtered labels (fire->0, smoke->1), flat into 'train'
    stage_path = STAGE_ROOT / STAGE_NAME
    if stage_path.exists():
        shutil.rmtree(stage_path)
    (stage_path / "train" / "images").mkdir(parents=True)
    (stage_path / "train" / "labels").mkdir(parents=True)

    def write_stage_item(split, stem, is_neg=False):
        img_src = LOGISTICS / split / "images" / f"{stem}.jpg"
        img_dst = stage_path / "train" / "images" / f"{stem}.jpg"
        try:
            os.link(longpath(img_src), longpath(img_dst))
        except OSError:
            shutil.copy2(longpath(img_src), longpath(img_dst))
        lbl_dst = stage_path / "train" / "labels" / f"{stem}.txt"
        if is_neg:
            open(longpath(lbl_dst), "w", encoding="utf-8").close()
            return
        lbl_src = LOGISTICS / split / "labels" / f"{stem}.txt"
        out = []
        with open(longpath(lbl_src), "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                t = line.split()
                c = int(t[0])
                if c == FIRE_ID:
                    out.append(f"0 {' '.join(t[1:])}")
                elif c == SMOKE_ID:
                    out.append(f"1 {' '.join(t[1:])}")
        with open(longpath(lbl_dst), "w", encoding="utf-8") as f:
            f.write("\n".join(out) + ("\n" if out else ""))

    for split, stem, _, _ in logistics_pos:
        write_stage_item(split, stem)
    for split, stem in pick_neg:
        write_stage_item(split, stem, is_neg=True)

    save_data_yaml(stage_path / "data.yaml", {0: "fire", 1: "smoke"})
    print(f"\nstaged {len(logistics_pos) + len(pick_neg)} Logistics images at {stage_path}")

    # 3. merge all 3 sources into DEST via the app's own merge_dataset()
    r1 = merge_dataset("isv-inhouse-sparks-smoke", DEST, "ih", ["train", "valid", "test"],
                        class_filter={0: "sparks", 1: "smoke"})
    print(f"merged inhouse: {r1['images_copied']} images")

    r2 = merge_dataset("sparks", DEST, "pub", ["train", "valid", "test"],
                        class_filter={0: "fire", 1: "smoke", 2: "sparks"})
    print(f"merged public sparks: {r2['images_copied']} images")

    r3 = merge_dataset(STAGE_NAME, DEST, "log", ["train"],
                        class_filter={0: "fire", 1: "smoke"}, source_root=STAGE_ROOT)
    print(f"merged logistics subset: {r3['images_copied']} images, skipped: {r3['images_skipped']}")
    if r3["images_skipped"]:
        print(f"  skip reasons (first 5): {r3['errors'][:5]}")

    shutil.rmtree(longpath(stage_path))

    # 4. resplit 80/20/0 (app default) since sources arrived with mismatched splits
    resplit = dataset_service.resplit_dataset(DEST, 0.8, 0.2, 0.0)
    print(f"\nfinal splits: {resplit['splits']}  total={resplit['total_images']}")
    print(f"elapsed: {time.perf_counter()-t0:.1f}s")


if __name__ == "__main__":
    main()
