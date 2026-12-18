#!/usr/bin/env python
"""Build "13 Welding Combined_aug": the annotated welding dataset plus augmented copies.

    python backend/scripts/augment_welding_dataset.py --dry-run
    python backend/scripts/augment_welding_dataset.py --preview out.png     # contact sheet, writes nothing else
    python backend/scripts/augment_welding_dataset.py
    python backend/scripts/augment_welding_dataset.py --undo                # deletes only the _aug dataset

The source dataset is never modified. Like the app's augment_dataset() (and the JohnD "_aug"
dataset), the destination holds every original image/label plus new variants, train only, so
valid/test stay honest. It differs in being composed and class-aware, which augment_dataset() is
not: that one applies a single technique per copy to every train image.

Two kinds of source, treated differently:
  * photos (W10/W11/W12: phone + CCTV, ~220 images): each is a different scene, so each gets 3
    variants, one per theme below.
  * video frames (WVID: 324 frames of one scene, consecutive ones nearly identical): 1 variant
    each, with the theme cycling frame to frame, so neighbours never get the same treatment and
    the near-copies don't multiply. Geometry is stronger for these (they have one fixed
    viewpoint). Net effect: video share of the dataset falls from 60% to ~42%.

Themes (each variant gets one): light (exposure/gamma, colour, CLAHE, arc glare), degrade (motion/
gaussian blur, sensor noise, JPEG artifacts, low-res downscale -- what offline copies add that the
trainer's own online pipeline doesn't), geometry (flip, zoom, translate, small rotation, shear).
No mosaic/mixup: the YOLO trainer does those fresh every epoch.

Label safety: geometry is drawn at random and rejected unless every key-class box (hardhat,
welding shield, goggles) stays >= 90% visible and every other box is either >= 40% visible or
entirely out of frame -- so no augmented image has a half-cut object left unlabeled. Border fill is
flat grey, never reflection (a mirrored border would copy a shield without a label). The arc glare
is placed away from every key box. Augmented copies are capped at 1600 px on the long side (12 MP
phone photos are pointless at that size for a detector trained at <= 1280).
"""
import argparse
import math
import os
import shutil
import sys
import time
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, PAD_WIDTH, SPLITS
from app.utils.file_ops import iter_image_files
from app.utils.numbering import zero_pad

SRC, DEST = "13 Welding Combined", "13 Welding Combined_aug"
VIDEO_PREFIX = "WVID"
PREFIX = {"video": "AUGV", "photo": "AUGP"}
VARIANTS = {"video": 1, "photo": 3}
MAX_SIDE = 1600
JPEG_OUT = 92
SEED = 0
KEY = {1, 2, 4}  # hardhat, welding shield, goggles
GRAY = (114, 114, 114)
NAMES = {0: "person", 1: "hardhat", 2: "welding shield", 3: "safety_vest", 4: "goggles"}
COLORS = {0: (60, 60, 230), 1: (80, 200, 80), 2: (220, 60, 220), 3: (40, 220, 230), 4: (230, 200, 40)}

THEME_ORDER = ["light", "degrade", "geometry"]
THEMES = {
    "light":    dict(affine=0.5, strength="mild",   expo=1.0, color=0.8, clahe=0.3, glare=0.4, blur=0.15, down=0.10, noise=0.2, jpeg=0.3),
    "degrade":  dict(affine=0.5, strength="mild",   expo=0.5, color=0.3, clahe=0.0, glare=0.0, blur=0.80, down=0.40, noise=0.7, jpeg=0.7),
    "geometry": dict(affine=1.0, strength="strong", expo=0.5, color=0.3, clahe=0.0, glare=0.0, blur=0.15, down=0.00, noise=0.2, jpeg=0.3),
}
# (scale range, translate as fraction of the image, max rotation deg, max shear deg)
GEO = {
    ("photo", "mild"): ((0.88, 1.15), 0.04, 4, 1.5),
    ("photo", "strong"): ((0.78, 1.30), 0.09, 6, 2.5),
    ("video", "mild"): ((0.80, 1.25), 0.08, 5, 2.0),
    ("video", "strong"): ((0.68, 1.50), 0.14, 7, 3.0),
}


# ---------- geometry ----------
def sample_matrix(w, h, flip, strength, g):
    (s0, s1), t, rot, shear = strength
    scale = math.exp(g.uniform(math.log(s0), math.log(s1)))
    shear_t = math.tan(math.radians(g.uniform(-shear, shear)))
    tx, ty = g.uniform(-t, t) * w, g.uniform(-t, t) * h
    cx, cy = w / 2, h / 2
    F = np.array([[-1, 0, w], [0, 1, 0], [0, 0, 1]], float) if flip else np.eye(3)
    Sh = np.array([[1, shear_t, -shear_t * cy], [0, 1, 0], [0, 0, 1]], float)
    A = np.vstack([cv2.getRotationMatrix2D((cx, cy), g.uniform(-rot, rot), scale), [0, 0, 1]])
    T = np.array([[1, 0, tx], [0, 1, ty], [0, 0, 1]], float)
    return T @ A @ Sh @ F


def transform_boxes(boxes, M, w, h):
    """New normalised boxes, or None if the transform leaves any object half-cut."""
    out = []
    for c, cx, cy, bw, bh in boxes:
        x1, y1, x2, y2 = (cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h
        q = (M @ np.array([[x1, x2, x2, x1], [y1, y1, y2, y2], [1, 1, 1, 1]], float))[:2]
        X1, Y1, X2, Y2 = q[0].min(), q[1].min(), q[0].max(), q[1].max()
        area = (X2 - X1) * (Y2 - Y1)
        if area <= 0:
            continue
        cX1, cY1, cX2, cY2 = max(X1, 0), max(Y1, 0), min(X2, w), min(Y2, h)
        vis = max(0, cX2 - cX1) * max(0, cY2 - cY1) / area
        if vis >= (0.9 if c in KEY else 0.4):
            if cX2 - cX1 < 2 or cY2 - cY1 < 2:
                return None
            out.append((c, (cX1 + cX2) / 2 / w, (cY1 + cY2) / 2 / h, (cX2 - cX1) / w, (cY2 - cY1) / h))
        elif c in KEY or vis > 0.05:
            return None
    return out


def geometry(img, boxes, group, theme, g):
    h, w = img.shape[:2]
    t = THEMES[theme]
    flip = g.random() < 0.5
    if g.random() < t["affine"]:
        for _ in range(12):
            M = sample_matrix(w, h, flip, GEO[(group, t["strength"])], g)
            nb = transform_boxes(boxes, M, w, h)
            if nb is not None:
                out = cv2.warpAffine(img, M[:2], (w, h), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=GRAY)
                return out, nb, (["flip"] if flip else []) + ["affine"]
    if flip:
        return cv2.flip(img, 1), [(c, 1 - cx, cy, bw, bh) for c, cx, cy, bw, bh in boxes], ["flip"]
    return img, boxes, []


# ---------- photometric / degradation ----------
def exposure(img, g):
    gamma = math.exp(g.uniform(math.log(0.55), math.log(1.8)))
    x = (np.arange(256) / 255.0) ** gamma * 255
    lut = np.clip((x - 127.5) * g.uniform(0.75, 1.3) + 127.5 + g.uniform(-25, 25), 0, 255).astype(np.uint8)
    return cv2.LUT(img, lut)


def color(img, g):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 0] = (hsv[..., 0] + g.uniform(-6, 6)) % 180
    hsv[..., 1] = np.clip(hsv[..., 1] * g.uniform(0.6, 1.4), 0, 255)
    hsv[..., 2] = np.clip(hsv[..., 2] * g.uniform(0.8, 1.2), 0, 255)
    out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR).astype(np.float32)
    return np.clip(out * g.uniform(0.9, 1.1, 3), 0, 255).astype(np.uint8)  # white-balance drift per channel


def clahe(img, g):
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(clipLimit=g.uniform(1.5, 3.5), tileGridSize=(8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def rect_dist(px, py, r):
    return math.hypot(max(r[0] - px, 0, px - r[2]), max(r[1] - py, 0, py - r[3]))


def glare(img, boxes, g):
    h, w = img.shape[:2]
    rad = g.uniform(0.08, 0.20) * max(w, h)
    keys = [((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h)
            for c, cx, cy, bw, bh in boxes if c in KEY]
    for _ in range(30):
        px, py = g.uniform(0, w), g.uniform(0, h)
        if all(rect_dist(px, py, r) >= rad for r in keys):  # one radius clear of every key box
            break
    else:
        return img, False
    yy, xx = np.mgrid[0:h, 0:w]
    glow = np.exp(-(((xx - px) ** 2 + (yy - py) ** 2) / (2 * (rad / 2) ** 2))).astype(np.float32)[..., None]
    out = img.astype(np.float32) + 255 * g.uniform(0.35, 0.8) * glow * np.array([1.0, 0.94, 0.80], np.float32)
    return np.clip(out, 0, 255).astype(np.uint8), True


def blur(img, g):
    w = img.shape[1]
    if g.random() < 0.5:
        n = int(max(3, round(w * g.uniform(0.004, 0.014)))) | 1
        k = np.zeros((n, n), np.float32)
        k[n // 2, :] = 1
        k = cv2.warpAffine(k, cv2.getRotationMatrix2D(((n - 1) / 2, (n - 1) / 2), g.uniform(0, 180), 1.0), (n, n))
        return cv2.filter2D(img, -1, k / max(k.sum(), 1e-6)), "motion_blur"
    return cv2.GaussianBlur(img, (0, 0), g.uniform(0.6, 1.8) * max(1.0, w / 900)), "gauss_blur"


def downscale(img, g):
    h, w = img.shape[:2]
    f = g.uniform(0.6, 0.85) if w < 800 else g.uniform(0.35, 0.7)
    small = cv2.resize(img, (max(2, int(w * f)), max(2, int(h * f))), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def noise(img, g):
    return np.clip(img.astype(np.float32) + g.normal(0, g.uniform(4, 16), img.shape), 0, 255).astype(np.uint8)


def jpeg(img, g):
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(g.integers(25, 71))])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def augment_one(img, boxes, group, theme, seed):
    g = np.random.default_rng(seed)
    img, boxes, ops = geometry(img, boxes, group, theme, g)
    t = THEMES[theme]
    if g.random() < t["expo"]:
        img = exposure(img, g); ops.append("exposure")
    if g.random() < t["color"]:
        img = color(img, g); ops.append("color")
    if g.random() < t["clahe"]:
        img = clahe(img, g); ops.append("clahe")
    if g.random() < t["glare"]:
        img, ok = glare(img, boxes, g)
        if ok:
            ops.append("glare")
    if g.random() < t["blur"]:
        img, name = blur(img, g); ops.append(name)
    if g.random() < t["down"]:
        img = downscale(img, g); ops.append("downscale")
    if g.random() < t["noise"]:
        img = noise(img, g); ops.append("noise")
    if g.random() < t["jpeg"]:
        img = jpeg(img, g); ops.append("jpeg")
    if not ops:
        img = exposure(img, g); ops.append("exposure")
    return img, boxes, ops


# ---------- io ----------
def read_boxes(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        t = line.split()
        if len(t) >= 5:
            out.append((int(float(t[0])), *map(float, t[1:5])))
    return out


def load_capped(path):
    img = cv2.imread(str(path))
    if img is None:
        raise OSError(f"cannot read {path}")
    s = MAX_SIDE / max(img.shape[:2])
    return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img


def _run(task):
    src_img, src_lbl, out_img, out_lbl, group, theme, seed = task
    cv2.setNumThreads(1)
    boxes = read_boxes(src_lbl)
    img, nb, ops = augment_one(load_capped(src_img), boxes, group, theme, seed)
    assert all(cx - bw / 2 >= -1e-6 and cx + bw / 2 <= 1 + 1e-6 and cy - bh / 2 >= -1e-6 and cy + bh / 2 <= 1 + 1e-6
               for _, cx, cy, bw, bh in nb), f"box outside the image in {out_img}"
    assert not any(b[0] in KEY for b in boxes) or any(b[0] in KEY for b in nb), f"key box lost in {out_img}"
    if not cv2.imwrite(out_img, img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_OUT]):
        raise OSError(f"failed to write {out_img} (disk full?)")
    Path(out_lbl).write_text("".join(f"{c} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}\n" for c, cx, cy, bw, bh in nb),
                             encoding="utf-8")
    return ops, len(boxes), dict(Counter(b[0] for b in nb)), dict(Counter(b[0] for b in boxes))


# ---------- planning ----------
def plan():
    train = DATASETS_DIR / SRC / "train"
    tasks, v_idx = [], 0
    for img in iter_image_files(train / "images"):
        group = "video" if img.stem.startswith(VIDEO_PREFIX) else "photo"
        for v in range(VARIANTS[group]):
            if group == "video":
                theme = THEME_ORDER[v_idx % 3]
            else:
                theme = THEME_ORDER[v % 3]
            seed = zlib.crc32(f"{img.stem}|{v}|{SEED}".encode())
            tasks.append((img, train / "labels" / f"{img.stem}.txt", group, theme, seed))
        v_idx += group == "video"
    return tasks


def draw(img, boxes):
    out = img.copy()
    h, w = out.shape[:2]
    for c, cx, cy, bw, bh in boxes:
        p1, p2 = (int((cx - bw / 2) * w), int((cy - bh / 2) * h)), (int((cx + bw / 2) * w), int((cy + bh / 2) * h))
        cv2.rectangle(out, p1, p2, COLORS.get(c, (255, 255, 255)), max(2, w // 300))
    return out


def fit(img, cw, ch):
    s = min(cw / img.shape[1], ch / img.shape[0])
    r = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    cell = np.full((ch, cw, 3), 30, np.uint8)
    cell[:r.shape[0], :r.shape[1]] = r
    return cell


def preview(out_path):
    tasks = plan()
    pick, per = [], {"W11": 2, "W10": 2, "W12": 2, "WVID": 4}
    for pre, n in per.items():
        pool = [t for t in tasks if t[0].stem.startswith(pre)]
        step = max(1, len(pool) // n)
        pick += pool[::step][:n]
    cells = []
    for img_path, lbl, group, theme, seed in pick:
        src = load_capped(img_path)
        boxes = read_boxes(lbl)
        aug, nb, ops = augment_one(src, boxes, group, theme, seed)
        left, right = fit(draw(src, boxes), 420, 300), fit(draw(aug, nb), 420, 300)
        cv2.putText(right, f"{theme}: {','.join(ops)}"[:62], (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(left, img_path.stem, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
        cells.append(np.hstack([left, right]))
    if len(cells) % 2:
        cells.append(np.zeros_like(cells[0]))
    rows = [np.hstack(cells[i:i + 2]) for i in range(0, len(cells), 2)]
    cv2.imwrite(out_path, np.vstack(rows))
    print(f"preview of {len(pick)} samples (original | augmented, boxes drawn) -> {out_path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--preview", metavar="PNG")
    ap.add_argument("--undo", action="store_true")
    args = ap.parse_args()
    from app.services import dataset_service, metadata_service

    if args.undo:
        dataset_service.delete_dataset(DEST)
        print(f"deleted {DEST} (the source dataset was not touched)")
        return
    if args.preview:
        return preview(args.preview)

    tasks = plan()
    by = Counter((t[2], t[3]) for t in tasks)
    n_src = Counter(t[2] for t in tasks)
    print(f"source: {SRC} train; variants planned: {len(tasks)}")
    for (grp, theme), n in sorted(by.items()):
        print(f"  {grp:<6} {theme:<9} {n}")
    n_orig = sum(len(os.listdir(DATASETS_DIR / SRC / sp / 'images')) for sp in SPLITS)
    print(f"images: {n_orig} originals + {len(tasks)} augmented = {n_orig + len(tasks)}")
    n_vid = n_src["video"]
    print(f"video-derived share: {(n_vid // VARIANTS['video'] + n_vid) / (n_orig + len(tasks)):.0%}")
    if args.dry_run:
        print("\n--dry-run: nothing written")
        return

    src, dest = DATASETS_DIR / SRC, DATASETS_DIR / DEST
    if dest.exists():
        sys.exit(f"{DEST} already exists -- run with --undo first")
    t0 = time.perf_counter()
    for sp in SPLITS:
        shutil.copytree(src / sp, dest / sp)
    shutil.copy2(src / "data.yaml", dest / "data.yaml")
    metadata_service.clone_metadata(SRC, DEST)
    print(f"copied originals ({time.perf_counter() - t0:.0f}s), reserving numbers...")

    jobs = []
    for img, lbl, group, theme, seed in tasks:
        pfx = PREFIX[group]
        stem = f"{pfx}{zero_pad(metadata_service.get_next_number(DEST, pfx, PAD_WIDTH))}"
        jobs.append((str(img), str(lbl), str(dest / "train" / "images" / f"{stem}.jpg"),
                     str(dest / "train" / "labels" / f"{stem}.txt"), group, theme, seed))
    print(f"augmenting {len(jobs)} images on {min(8, os.cpu_count() or 1)} processes ({time.perf_counter() - t0:.0f}s)")

    ops_seen, boxes_in, boxes_out, errors = Counter(), Counter(), Counter(), 0
    with ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        for k, (ops, _, out_c, in_c) in enumerate(pool.map(_run, jobs, chunksize=4), 1):
            ops_seen.update(ops)
            boxes_in.update(in_c)
            boxes_out.update(out_c)
            if k % 200 == 0:
                print(f"  {k}/{len(jobs)} ({time.perf_counter() - t0:.0f}s)")
    missing = [j[2] for j in jobs if not (Path(j[2]).exists() and Path(j[3]).exists())]
    assert not missing, f"{len(missing)} outputs missing, e.g. {missing[:2]}"

    metadata_service.update_split_counts(DEST, {"train": len(jobs)})
    metadata_service.record_history_event(DEST, {
        "event": "augmented_welding_dataset",
        "source": SRC, "images_added": len(jobs),
        "variants": {"photo": VARIANTS["photo"], "video": VARIANTS["video"]},
        "themes": {f"{g}/{t}": n for (g, t), n in by.items()},
        "techniques_applied": dict(ops_seen),
        "boxes_out": {NAMES[c]: n for c, n in sorted(boxes_out.items())},
        "note": "originals untouched in source; train only; geometry rejected unless key boxes stay >=90% visible",
    })
    dataset_service.refresh_cached_summary(DEST)
    print(f"\ndone in {time.perf_counter() - t0:.0f}s: {len(jobs)} augmented images added to {DEST}/train")
    print("techniques applied:", dict(ops_seen))
    print("boxes in the augmented copies:", {NAMES[c]: n for c, n in sorted(boxes_out.items())},
          "| in their sources:", {NAMES[c]: n for c, n in sorted(boxes_in.items())})


if __name__ == "__main__":
    main()
