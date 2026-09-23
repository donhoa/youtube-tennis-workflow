#!/usr/bin/env python3
"""
analyze_replays.py

Detects slow-motion replay segments in a downloaded tennis highlights video
by looking for the ABSENCE of the on-screen score bug (broadcasts typically
hide the score bug during a replay cutaway and bring it back once live play
resumes), cross-checked with motion analysis. Writes detected segments to a
JSON file for later import into DaVinci Resolve (via export_edl.py).

Detection strategy:
  1. Split the video into shots using content-aware scene detection.
  2. For each shot, sample several frames and template-match a fixed
     screen region (ROI) against a cropped image of your score bug.
     A shot where the score bug is absent in most sampled frames is a
     replay cutaway (slow-mo or full-speed alike - broadcasts sometimes
     cut to a different camera angle at normal speed too).
  3. By default, ALL replay cutaways are kept, since a full-speed
     alternate-angle shot is often useful footage too. Each detected
     segment is labeled "slow_motion" or "full_speed" based on how its
     motion compares to this video's own live-play motion baseline (an
     adaptive baseline computed from this video's normal rally shots,
     not a fixed number across videos). Pass --slow-mo-only to exclude
     full-speed replays and keep just the slow-motion ones.
  4. Merge adjacent/near-adjacent replay shots into single segments.

Usage:
    # First, calibrate: find the ROI + grab a template crop of the score bug
    python analyze_replays.py --calibrate video.mp4
    python select_roi.py calibrate_frame_0.png --out scorebug_template.png

    # Then run detection - keeps both slow-mo and full-speed replay cutaways
    python analyze_replays.py video.mp4 \
        --scorebug-template scorebug_template.png \
        --scorebug-roi 40,40,220,90 \
        --out replays.json

    # Or, to keep ONLY slow-motion replays
    python analyze_replays.py video.mp4 \
        --scorebug-template scorebug_template.png \
        --scorebug-roi 40,40,220,90 \
        --slow-mo-only \
        --out replays.json

If you don't have a template yet, you can run in motion-only mode
(less precise, but works with zero calibration):

    python analyze_replays.py video.mp4 --motion-only --out replays.json
"""

import argparse
import json
import sys
from dataclasses import dataclass, asdict
from typing import List, Optional, Tuple

import cv2
import numpy as np

from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector


@dataclass
class Shot:
    start_frame: int
    end_frame: int
    start_time: float
    end_time: float


@dataclass
class ReplaySegment:
    start_time: float
    end_time: float
    confidence: float
    method: str  # "scorebug_absence:slow_motion", "scorebug_absence:full_speed", "scorebug_absence:mixed", "motion"


def detect_shots(video_path: str, threshold: float = 27.0) -> List[Shot]:
    """Split video into shots using PySceneDetect's content-aware detector."""
    video = open_video(video_path)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector(threshold=threshold))
    scene_manager.detect_scenes(video, show_progress=False)
    scene_list = scene_manager.get_scene_list()

    shots = []
    for start, end in scene_list:
        shots.append(
            Shot(
                start_frame=start.get_frames(),
                end_frame=end.get_frames(),
                start_time=start.get_seconds(),
                end_time=end.get_seconds(),
            )
        )
    return shots


def sample_frame_indices(shot: Shot, max_samples: int = 8) -> List[int]:
    """Evenly sample up to max_samples frame indices within a shot."""
    n = shot.end_frame - shot.start_frame
    if n <= 0:
        return [shot.start_frame]
    step = max(1, n // max_samples)
    return list(range(shot.start_frame, shot.end_frame, step))[:max_samples]


def scorebug_match_ratio(
    cap: cv2.VideoCapture,
    shot: Shot,
    template: np.ndarray,
    roi: Tuple[int, int, int, int],
    match_threshold: float = 0.75,
) -> float:
    """
    Fraction of sampled frames in the shot where the score bug template
    matches within the given ROI (x, y, w, h) above match_threshold.
    A LOW ratio means the score bug was mostly absent (replay candidate).
    """
    x, y, w, h = roi
    indices = sample_frame_indices(shot)
    if not indices:
        return 0.0

    hits = 0
    checked = 0
    template_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY) if template.ndim == 3 else template

    for idx in indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok:
            continue
        checked += 1
        crop = frame[y:y + h, x:x + w]
        if crop.size == 0:
            continue
        if crop.shape[0] != template.shape[0] or crop.shape[1] != template.shape[1]:
            crop = cv2.resize(crop, (template.shape[1], template.shape[0]))
        crop_gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        result = cv2.matchTemplate(crop_gray, template_gray, cv2.TM_CCOEFF_NORMED)
        score = result.max()
        if score >= match_threshold:
            hits += 1

    return hits / checked if checked else 0.0


def average_motion_magnitude(
    cap: cv2.VideoCapture, shot: Shot, max_samples: int = 8
) -> Optional[float]:
    """
    Average optical flow magnitude between consecutive sampled frames in a
    shot, downscaled for speed. Lower values suggest slow-motion footage.
    Returns None if the shot is too short to measure.
    """
    indices = sample_frame_indices(shot, max_samples=max_samples)
    if len(indices) < 2:
        return None

    prev_gray = None
    mags = []
    for idx in indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok:
            continue
        small = cv2.resize(frame, (320, 180))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        if prev_gray is not None:
            flow = cv2.calcOpticalFlowFarneback(
                prev_gray, gray, None, 0.5, 3, 15, 3, 5, 1.2, 0
            )
            mag, _ = cv2.cartToPolar(flow[..., 0], flow[..., 1])
            mags.append(float(np.mean(mag)))
        prev_gray = gray

    return float(np.mean(mags)) if mags else None


def merge_segments(
    segments: List[ReplaySegment], max_gap: float = 1.0
) -> List[ReplaySegment]:
    """Merge replay segments that are within max_gap seconds of each other."""
    if not segments:
        return []
    segments = sorted(segments, key=lambda s: s.start_time)
    merged = [segments[0]]
    for seg in segments[1:]:
        last = merged[-1]
        if seg.start_time - last.end_time <= max_gap:
            merged[-1] = ReplaySegment(
                start_time=last.start_time,
                end_time=max(last.end_time, seg.end_time),
                confidence=max(last.confidence, seg.confidence),
                method=last.method if last.method == seg.method else "scorebug_absence:mixed",
            )
        else:
            merged.append(seg)
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", help="Path to the downloaded highlights video")
    parser.add_argument("--out", default="replays.json", help="Output JSON path")
    parser.add_argument("--scorebug-template", help="Path to a cropped image of the score bug")
    parser.add_argument(
        "--scorebug-roi",
        help="x,y,w,h of the region where the score bug normally sits, in source pixel coords "
             "(use --calibrate + select_roi.py to find this)",
    )
    parser.add_argument("--match-threshold", type=float, default=0.75,
                        help="Template match strictness - higher = stricter about counting as 'present'")
    parser.add_argument("--hit-ratio", type=float, default=0.5,
                        help="A shot is a replay candidate if the score bug is present in AT MOST this "
                             "fraction of sampled frames (i.e. mostly absent)")
    parser.add_argument("--motion-only", action="store_true",
                        help="Skip template matching; classify purely on motion magnitude")
    parser.add_argument("--relative-motion-ratio", type=float, default=0.5,
                        help="Used only for LABELING purposes (or filtering, if --slow-mo-only is set): "
                             "a scorebug-absent shot is labeled 'slow_motion' if its motion is at most this "
                             "fraction of the video's own live-play motion baseline (adaptive - computed "
                             "from this video's normal rally shots), otherwise labeled 'full_speed'.")
    parser.add_argument("--slow-mo-only", action="store_true",
                        help="By default, ALL scorebug-absent replay cutaways are kept (slow-mo and "
                             "full-speed alike, since full-speed replays are often a useful alternate "
                             "camera angle). Pass this flag to exclude full-speed replays and keep only "
                             "genuinely slow-motion segments.")
    parser.add_argument("--motion-threshold", type=float, default=2.0,
                        help="Absolute fallback motion threshold, used only if a live-play baseline "
                             "can't be computed from this video (e.g. --motion-only mode), or with --motion-only")
    parser.add_argument("--min-duration", type=float, default=1.0,
                        help="Ignore shots shorter than this many seconds")
    parser.add_argument("--max-duration", type=float, default=25.0,
                        help="Ignore shots longer than this many seconds (unlikely to be a replay)")
    parser.add_argument("--scene-threshold", type=float, default=27.0,
                        help="PySceneDetect ContentDetector threshold (lower = more sensitive cuts)")
    parser.add_argument(
        "--calibrate", action="store_true",
        help="Dump a handful of sample frames as PNGs so you can find the score bug ROI and crop a template",
    )
    parser.add_argument("--debug", action="store_true",
                        help="Print the score-bug match ratio and motion magnitude for EVERY shot, "
                             "not just ones classified as replays")
    args = parser.parse_args()

    if args.calibrate:
        cap = cv2.VideoCapture(args.video)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        for i, frac in enumerate([0.1, 0.3, 0.5, 0.7, 0.9]):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * frac))
            ok, frame = cap.read()
            if ok:
                fname = f"calibrate_frame_{i}.png"
                cv2.imwrite(fname, frame)
                print(f"Wrote {fname}")
        print("\nOpen these frames, find where the score bug normally sits, and:")
        print("  python select_roi.py calibrate_frame_N.png --out scorebug_template.png")
        print("(that prints the ROI coordinates and saves the template crop for you)")
        return

    if not args.motion_only and not (args.scorebug_template and args.scorebug_roi):
        print("Error: provide --scorebug-template and --scorebug-roi, or pass --motion-only.", file=sys.stderr)
        sys.exit(1)

    print(f"Detecting shots in {args.video} ...")
    shots = detect_shots(args.video, threshold=args.scene_threshold)
    print(f"Found {len(shots)} shots.")

    cap = cv2.VideoCapture(args.video)

    template = None
    roi = None
    if not args.motion_only:
        template = cv2.imread(args.scorebug_template)
        if template is None:
            print(f"Error: could not read template {args.scorebug_template}", file=sys.stderr)
            sys.exit(1)
        roi = tuple(int(v) for v in args.scorebug_roi.split(","))

    # --- Pass 1: gather metrics for every shot ---
    shot_metrics = []  # list of dicts: shot, match_ratio, motion
    for i, shot in enumerate(shots):
        duration = shot.end_time - shot.start_time
        if duration < args.min_duration or duration > args.max_duration:
            if args.debug:
                print(f"  Shot {i}: {shot.start_time:.2f}s-{shot.end_time:.2f}s "
                      f"skipped (duration {duration:.2f}s out of range)")
            continue

        match_ratio = None
        if template is not None:
            match_ratio = scorebug_match_ratio(
                cap, shot, template, roi, match_threshold=args.match_threshold
            )

        motion = average_motion_magnitude(cap, shot)
        shot_metrics.append({"index": i, "shot": shot, "match_ratio": match_ratio, "motion": motion})

    cap.release()

    # --- Compute an adaptive live-play motion baseline from THIS video ---
    # Uses shots where the scorebug is clearly present (i.e. confirmed normal
    # rally play) as the reference for "normal" motion, rather than a fixed
    # number that would vary across cameras/broadcasts.
    baseline_motion = None
    if not args.motion_only:
        live_play_motions = [
            m["motion"] for m in shot_metrics
            if m["match_ratio"] is not None and m["match_ratio"] >= 0.8 and m["motion"] is not None
        ]
        if live_play_motions:
            baseline_motion = float(np.median(live_play_motions))
    if baseline_motion is None:
        baseline_motion = args.motion_threshold
    if not args.motion_only:
        mode_note = "filtering out full-speed replays" if args.slow_mo_only else "labeling only, not filtering"
        print(f"Live-play motion baseline (this video): {baseline_motion:.2f} "
              f"(shots below {baseline_motion * args.relative_motion_ratio:.2f} -> labeled slow_motion; {mode_note})")

    # --- Pass 2: classify using the baseline ---
    segments: List[ReplaySegment] = []
    for m in shot_metrics:
        i, shot, match_ratio, motion = m["index"], m["shot"], m["match_ratio"], m["motion"]

        is_replay = False
        method = ""
        confidence = 0.0
        note = ""

        if args.motion_only:
            if motion is not None:
                is_replay = motion < args.motion_threshold
                method = "motion"
                confidence = max(0.0, 1.0 - motion / args.motion_threshold)
        else:
            if match_ratio is not None and match_ratio <= args.hit_ratio:
                # Scorebug absent -> a replay cutaway (slow-mo or full-speed).
                # Label which kind using this video's own motion baseline,
                # but only exclude full-speed ones if --slow-mo-only is set.
                is_slow_mo = motion is not None and motion <= baseline_motion * args.relative_motion_ratio
                speed_label = "slow_motion" if is_slow_mo else "full_speed"

                if args.slow_mo_only and not is_slow_mo:
                    note = "full-speed replay excluded (--slow-mo-only set)"
                else:
                    is_replay = True
                    method = f"scorebug_absence:{speed_label}"
                    confidence = 1.0 - match_ratio

        if args.debug:
            mr_str = f"{match_ratio:.2f}" if match_ratio is not None else "n/a"
            mo_str = f"{motion:.2f}" if motion is not None else "n/a"
            verdict = f"REPLAY ({method.split(':')[-1]})" if is_replay else ("skip: " + note if note else "-")
            print(f"  Shot {i}: {shot.start_time:7.2f}s-{shot.end_time:7.2f}s  "
                  f"scorebug_match={mr_str}  motion={mo_str}  -> {verdict}")

        if is_replay:
            segments.append(
                ReplaySegment(
                    start_time=shot.start_time,
                    end_time=shot.end_time,
                    confidence=round(confidence, 3),
                    method=method,
                )
            )
            if not args.debug:
                print(f"  Shot {i}: {shot.start_time:.2f}s - {shot.end_time:.2f}s "
                      f"-> replay ({method}, conf={confidence:.2f})")

    merged = merge_segments(segments)
    print(f"\n{len(merged)} replay segment(s) after merging.")

    with open(args.out, "w") as f:
        json.dump(
            {
                "source_video": args.video,
                "segments": [asdict(s) for s in merged],
            },
            f,
            indent=2,
        )
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
