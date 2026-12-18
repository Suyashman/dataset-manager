#!/usr/bin/env python
"""Copy the two hand-drawn, stationary hardhat boxes from Welding image #1 onto the other frames.

    python backend/scripts/copy_static_helmet_labels.py

Two fixed helmets in a fixed-camera capture: the right-hand one is visible in all 1000 frames, the
left-hand one only in frames 1-279 (covered afterwards). Image 1's own label file holds both boxes
(class 1 = hardhat); the left/right one is told apart by x_center. Frame numbers follow the app's
own image order (list_images: train then valid, each sorted by name), i.e. what the Annotate page
shows as "# n". Existing labels are kept; a box is only appended if that frame doesn't already
have a hardhat within 0.01 of it, so re-running doesn't stack duplicates.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DATASETS_DIR, SPLITS
from app.services import metadata_service
from app.utils.file_ops import iter_image_files

NAME = "Welding"
HARDHAT = 1
LEFT_UNTIL = 279  # inclusive, 1-based


def near(a: list[float], b: list[float]) -> bool:
    return all(abs(x - y) < 0.01 for x, y in zip(a, b))


def main() -> None:
    root = DATASETS_DIR / NAME
    frames = [(sp, img) for sp in SPLITS for img in iter_image_files(root / sp / "images")]

    first_split, first_img = frames[0]
    template = [ln.strip() for ln in (root / first_split / "labels" / f"{first_img.stem}.txt")
                .read_text(encoding="utf-8").splitlines() if ln.split() and int(ln.split()[0]) == HARDHAT]
    assert len(template) == 2, f"expected 2 hardhat boxes on image 1, found {len(template)}"
    left, right = sorted(template, key=lambda ln: float(ln.split()[1]))
    print(f"image 1 = {first_img.name}\n  left  helmet: {left}\n  right helmet: {right}")

    added = {"left": 0, "right": 0}
    for n, (sp, img) in enumerate(frames, 1):
        wanted = [("right", right)] + ([("left", left)] if n <= LEFT_UNTIL else [])
        path = root / sp / "labels" / f"{img.stem}.txt"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines = [ln.strip() for ln in lines if ln.strip()]
        have = [[float(v) for v in ln.split()[1:5]] for ln in lines if int(float(ln.split()[0])) == HARDHAT]
        changed = False
        for side, box in wanted:
            if not any(near([float(v) for v in box.split()[1:5]], h) for h in have):
                lines.append(box)
                added[side] += 1
                changed = True
        if changed:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"frames: {len(frames)}; boxes added -> right: {added['right']}, left: {added['left']}")
    metadata_service.record_history_event(NAME, {
        "event": "copied_static_helmet_boxes",
        "source_image": first_img.name,
        "right_helmet_frames": "1-%d" % len(frames),
        "left_helmet_frames": "1-%d" % LEFT_UNTIL,
        "boxes_added": added,
        "note": "stationary hardhats on a fixed camera; boxes copied from the hand-annotated image 1",
    })


if __name__ == "__main__":
    main()
