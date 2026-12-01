import argparse
import json
import os
import re
import shutil
import tempfile
import traceback
from pathlib import Path

from pipeline.captions import transcribe_and_align
from pipeline.drive_client import DrivePipelineClient, _natural_sort_key
from pipeline.images import fetch_scene_images
from pipeline.render import render_short
from pipeline.storyboard import build_storyboard, parse_manual_cuts
from pipeline.tts import generate_voiceover


def slugify(name: str) -> str:
    stem = Path(name).stem
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_") or "tennis_short"


def run_pipeline(script_text: str, slug: str, work_dir: Path, custom_images: list[Path] | None = None):
    clean_script, manual_scenes = parse_manual_cuts(script_text)
    if manual_scenes is not None:
        if not manual_scenes:
            raise ValueError("Manual cut script contains no non-empty scenes.")
        if custom_images is not None and len(custom_images) != len(manual_scenes):
            raise ValueError(
                f"Cut count mismatch: script has {len(manual_scenes)} "
                f"'//'-separated scenes, but {len(custom_images)} numbered images were provided."
            )
        scenes = manual_scenes
        print(f"[1/5] Using {len(scenes)} manual scenes for '{slug}'...")
    else:
        print(f"[1/5] Storyboarding '{slug}' (targeting ~3s cuts)...")
        scenes = build_storyboard(clean_script)

    print(f"[2/5] Generating Algenib voiceover ({len(scenes)} scenes)...")
    wav_path = generate_voiceover(clean_script, work_dir / "voiceover.wav", voice="Algenib")

    print("[3/5] Transcribing audio, aligning ground-truth script captions & scene cuts...")
    ass_path = work_dir / "captions.ass"
    durations, _ = transcribe_and_align(wav_path, clean_script, scenes, ass_path)

    print("[4/5] Fetching and subject-aware cropping images to 1080x1920...")
    image_paths, manifest = fetch_scene_images(scenes, work_dir / "images", custom_images)

    print("[5/5] Rendering final MP4 with Ken Burns zoom, crossfades & captions...")
    out_mp4 = work_dir / f"{slug}.mp4"
    render_short(image_paths, durations, wav_path, ass_path, out_mp4)

    manifest_path = work_dir / f"{slug}_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out_mp4, manifest_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", type=str, help="Path to a local .txt script for testing")
    args = parser.parse_args()

    if args.local:
        local_path = Path(args.local)
        if local_path.is_dir():
            scripts = sorted(
                (
                    path
                    for path in local_path.iterdir()
                    if path.is_file()
                    and not path.name.startswith(".")
                    and path.suffix.lower() == ".txt"
                ),
                key=lambda path: _natural_sort_key(path.name),
            )
            if len(scripts) != 1:
                raise ValueError(
                    f"Expected exactly one non-hidden .txt script in '{local_path}', found {len(scripts)}."
                )
            script_path = scripts[0]
            custom_images = sorted(
                (
                    path
                    for path in local_path.iterdir()
                    if path.is_file()
                    and not path.name.startswith(".")
                    and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                ),
                key=lambda path: _natural_sort_key(path.name),
            )
        else:
            script_path = local_path
            custom_images = None
            if script_path.suffix.lower() != ".txt":
                raise ValueError("--local must point to a .txt file or a folder containing one.")
        slug = slugify(local_path.name)
        out_dir = Path("local_output") / slug
        out_dir.mkdir(parents=True, exist_ok=True)
        mp4, manifest = run_pipeline(
            script_path.read_text(encoding="utf-8"),
            slug,
            out_dir,
            custom_images,
        )
        print(f"Done! Local MP4 saved to: {mp4} (manifest: {manifest})")
        return

    drive = DrivePipelineClient(os.environ["DRIVE_ROOT_FOLDER_ID"])
    item = drive.get_next_inbox_item()
    if not item:
        print("01_Inbox is empty. Exiting.")
        return

    slug = slugify(item["name"])
    artifacts_dir = Path("artifacts")
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        work_dir = Path(tmp)
        try:
            script_text, custom_images = drive.load_job_inputs(item, work_dir)
            out_mp4, manifest_path = run_pipeline(script_text, slug, work_dir, custom_images)
            shutil.copy2(out_mp4, artifacts_dir / out_mp4.name)
            shutil.copy2(manifest_path, artifacts_dir / manifest_path.name)
            drive.move_item(item["id"], "01_Inbox", "02_Done")
            print(f"Success: saved {out_mp4.name} to artifacts/ and moved job to 02_Done.")
        except Exception:
            err_file = artifacts_dir / f"{slug}_error.txt"
            err_file.write_text(traceback.format_exc(), encoding="utf-8")
            print(
                f"ERROR: job '{item['name']}' failed; leaving it in 01_Inbox.\n"
                f"{traceback.format_exc()}"
            )
            raise


if __name__ == "__main__":
    main()
