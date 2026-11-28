import subprocess
from pathlib import Path


def render_short(
    image_paths: list[Path],
    durations: list[float],
    audio_path: Path,
    ass_path: Path,
    out_mp4: Path,
    fade_sec: float = 0.35,
) -> Path:
    if len(image_paths) != len(durations):
        raise ValueError("image_paths and durations must have the same length.")

    cmd = ["ffmpeg", "-y"]
    for idx, (img, dur) in enumerate(zip(image_paths, durations)):
        # Extend each clip slightly except the last so xfade overlaps cleanly
        clip_dur = dur + fade_sec if idx < len(image_paths) - 1 else dur + 0.25
        cmd.extend(["-loop", "1", "-t", f"{clip_dur:.3f}", "-i", str(img)])

    audio_idx = len(image_paths)
    cmd.extend(["-i", str(audio_path)])

    filters = []
    for idx in range(len(image_paths)):
        filters.append(f"[{idx}:v]fps=30,format=yuv420p,setsar=1[v{idx}]")

    if len(image_paths) == 1:
        last_label = "v0"
    else:
        offset = durations[0]
        filters.append(
            f"[v0][v1]xfade=transition=fade:duration={fade_sec}:offset={offset:.3f}[x1]"
        )
        for idx in range(2, len(image_paths)):
            offset += durations[idx - 1]
            filters.append(
                f"[x{idx - 1}][v{idx}]xfade=transition=fade:duration={fade_sec}:offset={offset:.3f}[x{idx}]"
            )
        last_label = f"x{len(image_paths) - 1}"

    # Burn in ASS captions
    escaped_ass = str(ass_path).replace("\\", "/").replace(":", "\\:")
    filters.append(f"[{last_label}]ass='{escaped_ass}'[vout]")

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-map",
            f"{audio_idx}:a",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )

    subprocess.run(cmd, check=True)
    return out_mp4
