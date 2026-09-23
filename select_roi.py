#!/usr/bin/env python3
"""
select_roi.py

Interactive helper: opens an image in a window, lets you drag a box
around the score bug (or replay logo), and prints out the exact
x,y,w,h coordinates you need for --scorebug-roi / --logo-roi. It also
automatically saves the cropped region as a template image.

Usage:
    python select_roi.py calibrate_frame_0.png --out scorebug_template.png

Controls in the window that pops up:
    - Click and drag to draw a box around the score bug.
    - Press ENTER or SPACE to confirm the selection.
    - Press ESC or 'c' to cancel/redo.
"""

import argparse
import sys

import cv2


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", help="Path to a calibration frame (e.g. calibrate_frame_0.png)")
    parser.add_argument("--out", default="template.png", help="Where to save the cropped template image")
    args = parser.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print(f"Error: could not read image {args.image}", file=sys.stderr)
        sys.exit(1)

    print("A window will open. Drag a tight box around the score bug, "
          "then press ENTER or SPACE to confirm (ESC to cancel).")

    x, y, w, h = cv2.selectROI("Select the score bug, then press ENTER", img, showCrosshair=True)
    cv2.destroyAllWindows()

    if w == 0 or h == 0:
        print("No selection made - nothing saved.", file=sys.stderr)
        sys.exit(1)

    crop = img[y:y + h, x:x + w]
    cv2.imwrite(args.out, crop)

    print(f"\nSaved cropped template to: {args.out}")
    print(f"ROI coordinates to use with --scorebug-roi (or --logo-roi): {x},{y},{w},{h}")


if __name__ == "__main__":
    main()
