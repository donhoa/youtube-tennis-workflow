#!/usr/bin/env python3
"""
check_match.py

Diagnostic tool: pulls a specific frame out of your video, crops the
given ROI out of it, compares that crop against your template image,
prints the match score, and saves a side-by-side image so you can see
exactly what's being compared.

Use this to sanity-check your --scorebug-roi / --scorebug-template (or
--logo- equivalents) BEFORE trusting analyze_replays.py's output.

Usage:
    # Check a frame you know shows the score bug clearly (e.g. at 5.0s)
    python check_match.py your_video.mp4 --time 5.0 \
        --template scorebug_template.png --roi 42,38,215,87

    # Check a frame you know is DURING a replay (score bug should be gone)
    python check_match.py your_video.mp4 --time 45.5 \
        --template scorebug_template.png --roi 42,38,215,87
"""

import argparse
import sys

import cv2


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", help="Path to the video file")
    parser.add_argument("--time", type=float, required=True, help="Timestamp in seconds to check")
    parser.add_argument("--template", required=True, help="Path to the template image")
    parser.add_argument("--roi", required=True, help="x,y,w,h of the region to check")
    parser.add_argument("--out", default="check_match_result.png",
                         help="Where to save the side-by-side comparison image")
    args = parser.parse_args()

    cap = cv2.VideoCapture(args.video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not fps or fps <= 0:
        print("Warning: couldn't read FPS from video, frame seek may be approximate.", file=sys.stderr)
        fps = 30.0

    frame_idx = round(args.time * fps)
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        print(f"Error: could not read a frame at {args.time}s (frame {frame_idx}).", file=sys.stderr)
        sys.exit(1)

    template = cv2.imread(args.template)
    if template is None:
        print(f"Error: could not read template {args.template}", file=sys.stderr)
        sys.exit(1)

    x, y, w, h = (int(v) for v in args.roi.split(","))
    crop = frame[y:y + h, x:x + w]

    if crop.size == 0:
        print(f"Error: ROI {args.roi} produced an empty crop - check your coordinates "
              f"against this frame's actual size {frame.shape[1]}x{frame.shape[0]}.", file=sys.stderr)
        sys.exit(1)

    crop_for_match = crop
    if crop.shape[:2] != template.shape[:2]:
        crop_for_match = cv2.resize(crop, (template.shape[1], template.shape[0]))

    crop_gray = cv2.cvtColor(crop_for_match, cv2.COLOR_BGR2GRAY)
    template_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    result = cv2.matchTemplate(crop_gray, template_gray, cv2.TM_CCOEFF_NORMED)
    score = float(result.max())

    print(f"Frame size: {frame.shape[1]}x{frame.shape[0]}")
    print(f"ROI: {args.roi}  ->  crop size: {crop.shape[1]}x{crop.shape[0]}")
    print(f"Template size: {template.shape[1]}x{template.shape[0]}")
    print(f"Match score at t={args.time}s: {score:.3f}")
    print("(Above ~0.75-0.85 = strong match / scorebug likely present. "
          "Well below that = scorebug likely absent, or ROI/template is off.)")

    # Build a side-by-side: full frame with ROI box drawn, then crop, then template
    annotated = frame.copy()
    cv2.rectangle(annotated, (x, y), (x + w, y + h), (0, 0, 255), 2)
    annotated_small = cv2.resize(annotated, (480, int(480 * frame.shape[0] / frame.shape[1])))

    template_resized = cv2.resize(template, (crop.shape[1], crop.shape[0]))
    pair_h = max(crop.shape[0], template_resized.shape[0])
    pair = cv2.hconcat([
        cv2.copyMakeBorder(crop, 0, pair_h - crop.shape[0], 0, 10, cv2.BORDER_CONSTANT, value=(0, 0, 0)),
        cv2.copyMakeBorder(template_resized, 0, pair_h - template_resized.shape[0], 0, 0, cv2.BORDER_CONSTANT, value=(0, 0, 0)),
    ])

    cv2.imwrite(args.out, pair)
    frame_out = args.out.rsplit(".", 1)[0] + "_full_frame.png"
    cv2.imwrite(frame_out, annotated_small)

    print(f"\nSaved crop-vs-template comparison to: {args.out}")
    print(f"Saved full frame with ROI box drawn to: {frame_out}")
    print("Open both - confirm the red box actually sits on the score bug, "
          "and that the crop (left) visually resembles the template (right).")


if __name__ == "__main__":
    main()
