import subprocess
from pathlib import Path


def render_short(
    image_paths: list[Path],
    durations: list[float],
    audio_path: Path,
    ass_path: Path,
    out_mp4: Path,
    fade_sec: float = 0.30,
    fps: int = 30,
) -> Path:
    if len(image_paths) != len(durations):
        raise ValueError("image_paths and durations must have the same length.")

    cmd = ["ffmpeg", "-y"]
    for img in image_paths:
        cmd.extend(["-i", str(img)])

    audio_idx = len(image_paths)
    cmd.extend(["-i", str(audio_path)])

    filters = []
    for idx, dur in enumerate(durations):
        clip_dur = dur + fade_sec if idx < len(image_paths) - 1 else dur + 0.25
        frames = max(15, int(round(clip_dur * fps)))
        if idx % 2 == 0:
            z_expr = f"1+0.07*(on/{frames})"
        else:
            z_expr = f"1.07-0.07*(on/{frames})"

        filters.append(
            f"[{idx}:v]scale=1620:2880:flags=lanczos,"
            f"zoompan=z='{z_expr}':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s=1080x1920:fps={fps},"
            f"format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{idx}]"
        )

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
